"""Веб-морда для automatic_mail: настройка автоматики + ручное управление + видео.

Один процесс = автоматика + веб (чтобы "применить" реально меняло живые
AutomaticDrinkerUpdater / AutomaticFeederUpdater). Запускать ВМЕСТО
  python -m src.automatic.automatic_mail
командой:
  python src/birbs_app.py            (порт из .env BIRBS_WEB_PORT, дефолт 9002)

При старте процесса: сброс поилок — все краны закрываются (безопасное
состояние после сброса питания, если наполнение/слив оборвалось).

Страницы:
  * логин (логин/пароль из .env), автобан IP при провалах/странных запросах;
    неавторизованным страницы редиректят на страницу логина;
  * Ручное управление: выбор из 4 устройств, кнопки
    «запустить/остановить стрим» (камера + опрос уровня воды живут только
    пока стрим запущен — OrangePi не нагружается зря) и
    «слушать/не слушать» (микрофон OrangePi -> браузер, живой аудио-стрим:
    arecord работает только пока слушаем),
    кнопки (кормушка: покормить/очистить, поилка: налить/слить);
  * Автоматика: редактирование параметров 4 апдейтеров + применить;
  * Камеры: маппинг устройство -> /dev/videoN;
  * Почта (/mail): очередь (изображения + сообщения) + "отправить сейчас";
  * История (/history): снимки (папка history/images) + лог событий;
  * Дополнительная камера (/extra-camera): reverse-прокси на
    BIRBS_PROXY_TARGET (по умолчанию http://192.168.0.140).

Почта (src/mail/queue.py): сообщения копятся в очереди (в памяти — только
ссылки на файлы в папке истории, байты подгружаются при отправке) и уходят
ОДНИМ письмом: в теле — строки лога, во вложениях — изображения.
Ошибки поилок/кормушек логируются ВСЕГДА (история + почта),
уровень воды фиксируется до и после наполнения/слива.

Параметры автоматики и маппинг камер сохраняются в файл (config.json,
BIRBS_CONFIG_FILE) и восстанавливаются при старте.
"""
import sys
sys.path.append('.')

import asyncio
import datetime
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from src.utils import settings
from src.hardware.birbs import Birbs
from src.camera.container import CameraStreamsContianer
from src.automatic.busy import try_acquire, release, is_busy
from src.automatic.automatic_mail import (
    AutomaticRunner,
    AutomaticDrinker,
    AutomaticFeeder,
    camera_mail_logging,
    history,
)
from src.automatic.config_store import save_config, load_config
from src.mail.queue import mail_queue
from src.web.auth import AuthState
from src.audio.microphone import AudioCapture, AudioCaptureError

logger = logging.getLogger(name=__name__)

# ---------------------------------------------------------------------------
# Железо и автоматика (в процессе уже есть)
# ---------------------------------------------------------------------------
birbs = Birbs()
container = CameraStreamsContianer()
runner = AutomaticRunner()

auth = AuthState(
    max_attempts=settings.web["autoban_max_attempts"],
    window=settings.web["autoban_window"],
    ban_duration=settings.web["autoban_duration"],
    session_ttl=settings.web["session_ttl"],
)

DRINKERS = {"pek": birbs.pek_drinker, "pop": birbs.pop_drinker}
FEEDERS = {"pek": birbs.pek_feeder, "pop": birbs.pop_feeder}
RAW_IDX = {"pop": 2, "pek": 3}  # raw-регистры: 0x08 pop, 0x09 pek

# 4 устройства и их камеры (device_mapping из automatic_mail)
DEVICES = {
    "pek_feeder":  {"birb": "pek", "type": "feeder", "camera": 4, "label": "pek — кормушка"},
    "pek_drinker": {"birb": "pek", "type": "drinker", "camera": 6, "label": "pek — поилка"},
    "pop_feeder":  {"birb": "pop", "type": "feeder", "camera": 2, "label": "pop — кормушка"},
    "pop_drinker": {"birb": "pop", "type": "drinker", "camera": 8, "label": "pop — поилка"},
}
ACTIONS_BY_TYPE = {
    "feeder":  ["feed", "empty_box"],
    "drinker": ["fill", "empty"],
}

MAX_BODY = 1024 * 1024  # 1 МБ — защита от мусорных/огромных тел

# Хоп-по-хоп заголовки + то, что цели не передаём (наша сессия, хост и т.п.)
PROXY_HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host",
    "content-length", "accept-encoding", "cookie",
}


# ---------------------------------------------------------------------------
# Автоматика: крутим runner.run() в отдельном потоке со своим event loop
# ---------------------------------------------------------------------------
def start_automation() -> None:
    def _run():
        try:
            asyncio.run(runner.run())
        except Exception as e:
            logger.error(f"automation loop error: {e}")

    threading.Thread(target=_run, name="automation", daemon=True).start()


# ---------------------------------------------------------------------------
# Состояние автоматики -> JSON
# ---------------------------------------------------------------------------
def _fmt_time(t):
    return t.strftime("%H:%M") if isinstance(t, datetime.time) else None


def auto_payload() -> dict:
    out = {}
    for u in runner.drinkers:
        s = u.state
        out[f"{u.birb_id}_drinker"] = {
            "autofill_status": s.autofill_status,
            "logging_status": s.logging_status,
            "day_start_time": _fmt_time(s.day_start_time),
            "day_end_time": _fmt_time(s.day_end_time),
            "cooldown_period": int(s.cooldown_period.total_seconds()) if s.cooldown_period else None,
            "daily_drink_amount": s.daily_drink_amount,
        }
    for u in runner.feeders:
        s = u.state
        out[f"{u.birb_id}_feeder"] = {
            "autofeed_status": s.autofeed_status,
            "logging_status": s.logging_status,
            "day_start_time": _fmt_time(s.day_start_time),
            "day_end_time": _fmt_time(s.day_end_time),
            "daily_feed_amount": s.daily_feed_amount,
            "feed_amount": s.feed_amount,
        }
    return out


def _find(kind, birb):
    pool = runner.drinkers if kind == "drinker" else runner.feeders
    for u in pool:
        if u.birb_id == birb:
            return u
    return None


def _parse_hhmm(v):
    if v in (None, ""):
        return None
    try:
        h, m = str(v).split(":")
        return datetime.time(int(h), int(m))
    except Exception:
        return None


def apply_auto(payload: dict) -> dict:
    """Применить параметры к живым апдейтерам. Возвращает {key: 'ok'|'error'}."""
    result = {}
    for key, val in (payload or {}).items():
        if not isinstance(val, dict):
            result[key] = "skipped"
            continue
        if key.endswith("_drinker"):
            u = _find("drinker", key[: -len("_drinker")])
            if u is None:
                result[key] = "no-updater"
                continue
            new_state = AutomaticDrinker(
                autofill_status=val.get("autofill_status"),
                logging_status=val.get("logging_status"),
                day_start_time=_parse_hhmm(val.get("day_start_time")),
                day_end_time=_parse_hhmm(val.get("day_end_time")),
                cooldown_period=(
                    datetime.timedelta(seconds=int(val["cooldown_period"]))
                    if val.get("cooldown_period") is not None else None
                ),
                daily_drink_amount=val.get("daily_drink_amount"),
            )
            asyncio.run(u.update_state(new_state))
            result[key] = "ok"
        elif key.endswith("_feeder"):
            u = _find("feeder", key[: -len("_feeder")])
            if u is None:
                result[key] = "no-updater"
                continue
            new_state = AutomaticFeeder(
                autofeed_status=val.get("autofeed_status"),
                logging_status=val.get("logging_status"),
                day_start_time=_parse_hhmm(val.get("day_start_time")),
                day_end_time=_parse_hhmm(val.get("day_end_time")),
                daily_feed_amount=val.get("daily_feed_amount"),
                feed_amount=val.get("feed_amount"),
            )
            asyncio.run(u.update_state(new_state))
            result[key] = "ok"
        else:
            result[key] = "skipped"
    ok_keys = [k for k, v in result.items() if v == "ok"]
    if ok_keys:
        history.log(f"automation settings applied: {', '.join(sorted(ok_keys))}")
    return result


# ---------------------------------------------------------------------------
# Конфиг в файле: автоматика + камеры (восстановление после перезагрузки)
# ---------------------------------------------------------------------------
def cameras_payload() -> dict:
    return {key: dev["camera"] for key, dev in DEVICES.items()}


def apply_cameras(mapping: dict) -> dict:
    """Применить маппинг устройство -> камера. Возвращает {device: 'ok'|'...'}."""
    result = {}
    avail = set(container.device_ids())
    # предложенный полный маппинг: текущий + поданные значения (поданные поверх)
    proposed = {key: dev["camera"] for key, dev in DEVICES.items()}
    for key, cam in (mapping or {}).items():
        if key not in DEVICES:
            result[key] = "unknown-device"
            continue
        try:
            cam = int(cam)
        except (TypeError, ValueError):
            result[key] = "bad-value"
            continue
        if cam not in avail:
            result[key] = "no-such-camera"
            continue
        proposed[key] = cam
        result[key] = "ok"
    # одна камера — максимум одному устройству (иначе V4L2-конфликт при стриме)
    for key, v in result.items():
        if v != "ok":
            continue
        cam = proposed[key]
        conflict = [k for k, dev_cam in proposed.items() if k != key and dev_cam == cam]
        if conflict:
            result[key] = f"duplicate-camera (занята: {', '.join(conflict)})"
    for key, v in result.items():
        if v != "ok":
            continue
        birb, dev_type = key.split("_")
        DEVICES[key]["camera"] = proposed[key]
        # логирование автоматики (камера для фото) берёт тот же маппинг
        camera_mail_logging.device_mapping.setdefault(birb, {})[dev_type] = proposed[key]
    return result


def save_all() -> None:
    """Сохранить текущее состояние (автоматика + камеры) в файл конфига."""
    save_config(settings.config["file"], auto=auto_payload(), cameras=cameras_payload())


def load_and_apply() -> dict:
    """Восстановить конфиг из файла при старте. Нет файла/битый — дефолты."""
    data = load_config(settings.config["file"])
    if data is None:
        logger.info("config: file not found or unreadable — using defaults")
        return {"loaded": False}
    result = {"loaded": True, "auto": {}, "cameras": {}}
    if isinstance(data.get("auto"), dict):
        result["auto"] = apply_auto(data["auto"])
    if isinstance(data.get("cameras"), dict):
        result["cameras"] = apply_cameras(data["cameras"])
    history.log(f"config loaded: auto={result['auto']} cameras={result['cameras']}")
    return result


# ---------------------------------------------------------------------------
# HTML (инлайн, без внешних зависимостей)
# ---------------------------------------------------------------------------
CSS = """
:root { --bg:#12151b; --card:#1b2029; --fg:#e6e8ee; --mut:#8b93a7;
        --acc:#3b82f6; --ok:#22c55e; --err:#ef4444; }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg);
       font-family: system-ui, -apple-system, "Segoe UI", monospace; }
header { display:flex; align-items:center; justify-content:space-between;
         padding: .7rem 1rem; background:var(--card); position:sticky; top:0; }
header h1 { font-size:1.1rem; margin:0; }
.hdr-right { display:flex; align-items:center; gap:.6rem; }
main { display:flex; flex-wrap:wrap; gap:1rem; padding:1rem; }
.panel { background:var(--card); border-radius:12px; padding:1rem; flex:1 1 340px; }
.panel h2 { margin:.2rem 0 .8rem; font-size:1rem; display:flex; justify-content:space-between; align-items:center; }
.devices { display:flex; flex-wrap:wrap; gap:.5rem; margin-bottom:.8rem; }
.dev { background:#232a36; color:var(--fg); border:1px solid #2f3846; border-radius:8px;
       padding:.5rem .8rem; cursor:pointer; }
.dev.sel { background:var(--acc); border-color:var(--acc); color:#fff; }
.video-wrap { position:relative; background:#000; border-radius:10px; overflow:hidden; }
#video { width:100%; display:block; min-height:120px; }
.note { color:var(--mut); font-size:.9rem; }
.video-wrap .note { position:absolute; inset:0; display:flex; align-items:center; justify-content:center; }
.hidden { display:none !important; }
.actions { display:flex; flex-wrap:wrap; gap:.6rem; margin-top:.8rem; }
.btn { background:var(--acc); color:#fff; border:none; border-radius:8px;
       padding:.6rem 1rem; cursor:pointer; font-size:.95rem; }
.btn.big { flex:1 1 140px; padding:.9rem; font-size:1.05rem; }
.btn:disabled { opacity:.6; }
.water { margin-top:.8rem; font-size:1rem; }
.busy { color:#f59e0b; }
.result { margin-top:.7rem; min-height:1.2rem; font-size:.9rem; }
.result.ok { color:var(--ok); } .result.bad { color:var(--err); }
.auto-card { border:1px solid #2f3846; border-radius:10px; padding:.7rem; margin-bottom:.8rem; }
.auto-card h3 { margin:.1rem 0 .5rem; font-size:.92rem; }
.auto-card label { display:flex; justify-content:space-between; align-items:center;
                   gap:.6rem; padding:.25rem 0; }
.auto-card input { background:#11151c; color:var(--fg); border:1px solid #2f3846;
                   border-radius:6px; padding:.35rem .5rem; width:130px; }
.card { max-width:340px; margin:14vh auto; background:var(--card); border-radius:12px; padding:1.4rem; }
.card h1 { margin:0 0 1rem; font-size:1.3rem; }
.card input { display:block; width:100%; margin-bottom:.8rem; padding:.7rem;
              border-radius:8px; border:1px solid #2f3846; background:#11151c; color:var(--fg); }
.card button { width:100%; }
.err { color:var(--err); margin-top:.8rem; min-height:1.1rem; font-size:.9rem; }
a { color:var(--acc); }
.thumbs { display:flex; flex-wrap:wrap; gap:.8rem; }
.thumb { width:170px; }
.thumb a { display:block; }
.thumb img { width:100%; border-radius:8px; border:1px solid #2f3846; display:block; }
.thumb .cap { font-size:.78rem; color:var(--mut); margin-top:.3rem; line-height:1.35; word-break:break-all; }
.thumb .cap b { color:var(--fg); font-weight:600; }
.logbox { background:#0d1015; border:1px solid #2f3846; border-radius:10px; padding:.8rem;
          font-size:.8rem; line-height:1.5; max-height:520px; overflow:auto;
          white-space:pre-wrap; word-break:break-word; }
.hist-head { display:flex; justify-content:space-between; align-items:center; margin-bottom:.8rem; }
.hist-head h2 { margin:0; }
.qitem { border:1px solid #2f3846; border-radius:10px; padding:.6rem .8rem; margin-bottom:.6rem;
         display:flex; gap:.8rem; align-items:flex-start; }
.qitem .qmain { flex:1; min-width:0; }
.qmeta { color:var(--mut); font-size:.78rem; margin-bottom:.25rem; }
.qmeta b { color:var(--fg); font-weight:600; }
.qtext { font-size:.9rem; line-height:1.4; word-break:break-word; }
.qimg img { width:120px; border-radius:8px; border:1px solid #2f3846; display:block; }
"""

LOGIN_PAGE = """<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>birbs — вход</title><style>__CSS__</style></head><body>
<div class="card"><h1>birbs</h1>
<form id="f">
<input name="username" placeholder="логин" autocomplete="username" required>
<input name="password" type="password" placeholder="пароль" autocomplete="current-password" required>
<button class="btn" type="submit">войти</button>
</form><div id="err" class="err"></div></div>
<script>
document.getElementById("f").onsubmit = async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const r = await fetch("/login", { method:"POST",
    headers:{"Content-Type":"application/json"},
    body: JSON.stringify({ username: fd.get("username"), password: fd.get("password") }) });
  if (r.status === 200) { location.href = "/"; return; }
  let m = "неверный логин/пароль";
  try { m = (await r.json()).error || m; } catch (_) {}
  document.getElementById("err").textContent = m;
};
</script></body></html>"""


def _app_page() -> str:
    # JS-словарь устройств — тот же, что DEVICES (без железа)
    devices_js = json.dumps(
        {k: {"label": v["label"], "type": v["type"]} for k, v in DEVICES.items()},
        ensure_ascii=False,
    )
    js = """
const DEVICES = __DEVICES__;
const ACTIONS = {
  feeder:  [["feed","покормить"],["empty_box","очистить кормушку"]],
  drinker: [["fill","налить воду"],["empty","слить воду"]],
};
let cur = null, lvlTimer = null, streaming = false;

async function api(path, opts) {
  const r = await fetch(path, opts);
  let data = {}; try { data = await r.json(); } catch (_) {}
  return { status: r.status, data };
}

function pick(key) {
  cur = key;
  stopStream();  // смена устройства сбрасывает стрим и опрос уровня
  const d = DEVICES[key];
  document.querySelectorAll(".dev").forEach(b => b.classList.toggle("sel", b.dataset.key === key));
  const act = document.getElementById("actions");
  act.innerHTML = "";
  for (const [a, label] of ACTIONS[d.type]) {
    const b = document.createElement("button");
    b.className = "btn big"; b.textContent = label;
    b.onclick = () => doAction(key, a);
    act.appendChild(b);
  }
  // уровень воды показываем только во время стрима (опрос не нагружает зря)
  const w = document.getElementById("water");
  w.classList.add("hidden");
  if (d.type === "drinker") w.dataset.birb = (key === "pek_drinker" ? "pek" : "pop");
}

function startStream() {
  if (!cur || streaming) return;
  streaming = true;
  document.getElementById("stream-btn").textContent = "остановить стрим";
  document.getElementById("video-note").classList.add("hidden");
  const img = document.getElementById("video");
  img.style.display = "block";
  img.src = "/api/video/" + cur;   // MJPEG
  img.onerror = () => { if (streaming) stopStream(); };  // камера не дала ни кадра
  if (DEVICES[cur].type === "drinker") {
    document.getElementById("water").classList.remove("hidden");
    startLevels();
  }
}

function stopStream() {
  if (!streaming) return;
  streaming = false;
  document.getElementById("stream-btn").textContent = "запустить стрим";
  const img = document.getElementById("video");
  img.removeAttribute("src");      // браузер закроет соединение
  img.style.display = "none";
  document.getElementById("video-note").classList.remove("hidden");
  document.getElementById("water").classList.add("hidden");
  if (lvlTimer) { clearInterval(lvlTimer); lvlTimer = null; }
  if (cur) fetch("/api/video/" + cur + "/stop", { method: "POST" }).catch(() => {});
}

function toggleStream() {
  if (streaming) stopStream(); else startStream();
}

// --- прослушивание микрофона (живой аудио-стрим с OrangePi) ---
// Сервер шлёт сырой PCM S16_LE mono (rate = AUDIO_RATE). Чанки складываем
// в AudioBuffer и запускаем бэктубэк в Web Audio API — браузер играет «на лету».
const AUDIO_RATE = __AUDIO_RATE__;
let listening = false, audioCtx = null, audioReader = null, audioNext = 0, audioPumping = false;

function setListenBtn() {
  document.getElementById("listen-btn").textContent = listening ? "не слушать" : "слушать";
}

function setListenNote(text, cls) {
  const n = document.getElementById("listen-note");
  n.className = "result" + (cls ? " " + cls : "");
  n.textContent = text;
}

async function startListen() {
  if (listening) return;
  setListenNote("подключаюсь к микрофону…");
  let resp;
  try { resp = await fetch("/api/audio/listen"); }
  catch (e) { setListenNote("нет соединения с сервером", "bad"); return; }
  if (resp.status === 401 || resp.status === 403) { location.href = "/"; return; }
  if (!resp.ok || !resp.body) {
    let msg = "HTTP " + resp.status;
    try { msg = (await resp.json()).error || msg; } catch (_) {}
    setListenNote("не удалось начать: " + msg, "bad");
    return;
  }
  const AC = window.AudioContext || window.webkitAudioContext;
  audioCtx = new AC({ sampleRate: AUDIO_RATE });
  await audioCtx.resume();
  audioNext = audioCtx.currentTime + 0.1;
  audioReader = resp.body.getReader();
  listening = true;
  setListenBtn();
  setListenNote("слушаю… остановка — «не слушать»");
  pumpAudio();
}

async function pumpAudio() {
  if (audioPumping) return;
  audioPumping = true;
  try {
    while (listening && audioReader) {
      let res;
      try { res = await audioReader.read(); }
      catch (e) { break; }
      if (res.done || !res.value) break;
      feedAudio(res.value);
    }
  } finally {
    audioPumping = false;
    if (listening) stopListen("стрим прерван");
  }
}

function feedAudio(u8) {
  if (!audioCtx) return;
  const n = Math.floor(u8.byteLength / 2);
  if (!n) return;
  const clean = new Uint8Array(n * 2);   // копия: выравнивание гарантированно чётное
  clean.set(u8.subarray(0, n * 2));
  const i16 = new Int16Array(clean.buffer);
  const f32 = new Float32Array(n);
  for (let i = 0; i < n; i++) f32[i] = i16[i] / 32768;
  const buf = audioCtx.createBuffer(1, n, audioCtx.sampleRate);
  buf.copyToChannel(f32, 0);
  const src = audioCtx.createBufferSource();
  src.buffer = buf;
  src.connect(audioCtx.destination);
  if (audioNext < audioCtx.currentTime) audioNext = audioCtx.currentTime;
  src.start(audioNext);
  audioNext += buf.duration;
}

function stopListen(msg) {
  listening = false;
  if (audioReader) { try { audioReader.cancel().catch(() => {}); } catch (_) {} audioReader = null; }
  if (audioCtx) { try { audioCtx.close(); } catch (_) {} audioCtx = null; }
  setListenBtn();
  setListenNote(msg || "прослушивание остановлено");
}

function toggleListen() {
  if (listening) stopListen(); else startListen();
}

async function doAction(key, action) {
  const res = document.getElementById("action-result");
  res.className = "result"; res.textContent = "выполняется…";
  const r = await api("/api/manual/" + key + "/" + action, { method: "POST" });
  if (r.status === 200) {
    res.className = "result " + (r.data.error ? "bad" : "ok");
    res.textContent = r.data.error ? "ошибка: " + r.data.error : ("ок: " + (r.data.msg || "выполнено"));
  } else {
    res.className = "result bad";
    res.textContent = "ошибка: " + (r.data.error || ("HTTP " + r.status));
  }
}

function startLevels() {
  if (lvlTimer) clearInterval(lvlTimer);
  lvlTimer = setInterval(tickLevels, 1000);
  tickLevels();
}
async function tickLevels() {
  const w = document.getElementById("water");
  if (w.classList.contains("hidden") || !w.dataset.birb) return;
  const r = await api("/api/levels");
  const d = r.data && r.data[w.dataset.birb];
  if (d) w.innerHTML = "уровень: <b>" + d.level + "</b> мм &nbsp; (raw " + d.raw + ")" +
                       (d.busy ? " &nbsp;<span class='busy'>занято…</span>" : "");
}

async function loadAuto() {
  const r = await api("/api/auto");
  const wrap = document.getElementById("auto-forms");
  wrap.innerHTML = "";
  for (const [key, s] of Object.entries(r.data)) {
    const isDr = key.endsWith("_drinker");
    const birb = key.replace(/_(drinker|feeder)$/, "");
    const onKey = isDr ? "autofill_status" : "autofeed_status";
    const rows = [
      `<label>авто-включено <input type="checkbox" data-k="${key}" data-f="${onKey}" ${s[onKey] ? "checked" : ""}></label>`,
      `<label>логирование <input type="checkbox" data-k="${key}" data-f="logging_status" ${s.logging_status ? "checked" : ""}></label>`,
      `<label>начало <input type="time" data-k="${key}" data-f="day_start_time" value="${s.day_start_time || ""}"></label>`,
      `<label>конец <input type="time" data-k="${key}" data-f="day_end_time" value="${s.day_end_time || ""}"></label>`,
    ];
    if (isDr) {
      rows.push(`<label>количество <input type="number" min="1" data-k="${key}" data-f="daily_drink_amount" value="${s.daily_drink_amount != null ? s.daily_drink_amount : ""}"></label>`);
      rows.push(`<label>кулдаун (сек) <input type="number" min="0" data-k="${key}" data-f="cooldown_period" value="${s.cooldown_period != null ? s.cooldown_period : ""}"></label>`);
    } else {
      rows.push(`<label>раз в день <input type="number" min="1" data-k="${key}" data-f="daily_feed_amount" value="${s.daily_feed_amount != null ? s.daily_feed_amount : ""}"></label>`);
      rows.push(`<label>кормов за раз <input type="number" min="1" data-k="${key}" data-f="feed_amount" value="${s.feed_amount != null ? s.feed_amount : ""}"></label>`);
    }
    const div = document.createElement("div");
    div.className = "auto-card";
    div.innerHTML = `<h3>${birb} — ${isDr ? "поилка" : "кормушка"}</h3>` + rows.map(x => `<div>${x}</div>`).join("");
    wrap.appendChild(div);
  }
}

async function saveAuto() {
  const out = {};
  document.querySelectorAll("[data-k]").forEach(inp => {
    const k = inp.dataset.k, f = inp.dataset.f;
    out[k] = out[k] || {};
    if (inp.type === "checkbox") out[k][f] = inp.checked;
    else if (inp.type === "number") out[k][f] = inp.value === "" ? null : Number(inp.value);
    else out[k][f] = inp.value;
  });
  const res = document.getElementById("auto-result");
  const r = await api("/api/auto", { method: "POST",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(out) });
  if (r.status === 200) { res.className = "result ok"; res.textContent = "применено и сохранено в файл"; }
  else { res.className = "result bad"; res.textContent = "ошибка: " + (r.data.error || ("HTTP " + r.status)); }
}

async function loadCameras() {
  const r = await api("/api/cameras");
  const wrap = document.getElementById("camera-forms");
  const avail = (r.data && r.data.available) || [];
  const mapping = (r.data && r.data.mapping) || {};
  wrap.innerHTML = "";
  for (const [key, cam] of Object.entries(mapping)) {
    const opts = avail.map(c =>
      `<option value="${c}" ${Number(c) === Number(cam) ? "selected" : ""}>/dev/video${c}</option>`
    ).join("");
    const row = document.createElement("div");
    row.className = "auto-card";
    row.innerHTML = `<h3>${DEVICES[key].label}</h3>
      <label>камера <select data-cam="${key}" style="width:160px">${opts}</select></label>`;
    wrap.appendChild(row);
  }
}

async function saveCameras() {
  const out = {};
  document.querySelectorAll("[data-cam]").forEach(s => { out[s.dataset.cam] = Number(s.value); });
  const res = document.getElementById("cameras-result");
  const r = await api("/api/cameras", { method: "POST",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(out) });
  if (r.status === 200 && r.data.ok) { res.className = "result ok"; res.textContent = "сохранено в файл"; }
  else {
    res.className = "result bad";
    const bad = r.data && r.data.result ? Object.entries(r.data.result).filter(([k, v]) => v !== "ok").map(([k, v]) => `${k}=${v}`).join(", ") : "";
    res.textContent = "ошибка: " + (r.data && r.data.error ? r.data.error : (bad || ("HTTP " + r.status)));
  }
}

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("logout").onclick = async () => { await api("/logout", { method: "POST" }); location.href = "/"; };
  document.getElementById("save-auto").onclick = saveAuto;
  document.getElementById("save-cameras").onclick = saveCameras;
  document.getElementById("stream-btn").onclick = toggleStream;
  document.getElementById("listen-btn").onclick = toggleListen;
  const devWrap = document.getElementById("devices");
  for (const [key, d] of Object.entries(DEVICES)) {
    const b = document.createElement("button");
    b.className = "dev"; b.dataset.key = key; b.textContent = d.label;
    b.onclick = () => pick(key);
    devWrap.appendChild(b);
  }
  loadAuto();
  loadCameras();
  pick("pek_drinker");
});
"""
    body = """<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>birbs — контроль</title><style>__CSS__</style></head><body>
<header><h1>birbs — контроль</h1>
<div class="hdr-right"><a href="/">сменить аккаунт</a><a href="/mail">почта</a><a href="/history">история</a><a href="/extra-camera" target="_blank">дополнительная камера</a><button id="logout" class="btn">выйти</button></div>
</header>
<main>
  <section class="panel">
    <h2>Ручное управление <button id="stream-btn" class="btn">запустить стрим</button> <button id="listen-btn" class="btn">слушать</button></h2>
    <div class="devices" id="devices"></div>
    <div class="video-wrap">
      <img id="video" alt="видео" style="display:none">
      <div id="video-note" class="note">выбери устройство и нажми «запустить стрим» — так камера и датчики не нагружаются зря</div>
    </div>
    <div id="actions" class="actions"></div>
    <div id="water" class="water hidden"></div>
    <div id="action-result" class="result"></div>
    <div id="listen-note" class="result"></div>
  </section>
  <section class="panel">
    <h2>Автоматика <button id="save-auto" class="btn">применить</button></h2>
    <div id="auto-forms"></div>
    <div id="auto-result" class="result"></div>
  </section>
  <section class="panel">
    <h2>Камеры <button id="save-cameras" class="btn">сохранить</button></h2>
    <div id="camera-forms"></div>
    <div id="cameras-result" class="result"></div>
  </section>
</main>
<script>__JS__</script>
</body></html>"""
    body = body.replace("__CSS__", CSS).replace(
        "__JS__", js.replace("__DEVICES__", devices_js).replace("__AUDIO_RATE__", str(settings.audio["rate"]))
    )
    return body


def _history_page() -> str:
    import html as _html
    images = history.list_images(limit=200)
    log_lines = history.tail_log(500)
    if images:
        thumbs = "".join(
            f'<div class="thumb">'
            f'<a href="/history/image/{_html.escape(img["name"])}" target="_blank">'
            f'<img src="/history/image/{_html.escape(img["name"])}" loading="lazy" '
            f'alt="{_html.escape(img["label"] or "")}"></a>'
            f'<div class="cap"><b>{_html.escape(img["ts"])}</b><br>'
            f'{_html.escape(img["label"] or "")}</div>'
            f'</div>'
            for img in images
        )
    else:
        thumbs = '<div class="note" style="padding:1rem">пока пусто — снимки появятся после событий автоматики</div>'
    log_html = _html.escape("\n".join(log_lines)) or "— пусто —"
    return f"""<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="30">
<title>birbs — история</title><style>{CSS}</style></head><body>
<header><h1>birbs — история</h1>
<div class="hdr-right">
  <a href="/">← управление</a>
  <a href="/mail">почта</a>
  <a href="/extra-camera" target="_blank">дополнительная камера</a>
  <button onclick="location.reload()" class="btn">обновить</button>
  <button id="logout" class="btn">выйти</button>
</div>
</header>
<main>
  <section class="panel">
    <h2>Изображения <span style="font-weight:400;color:var(--mut)">(свежие сверху, ретеншн {history.max_images})</span></h2>
    <div class="thumbs">{thumbs}</div>
  </section>
  <section class="panel">
    <h2>Лог событий <span style="font-weight:400;color:var(--mut)">(последние {len(log_lines)} из {history.max_log_lines})</span></h2>
    <pre class="logbox">{log_html}</pre>
  </section>
</main>
<script>
document.getElementById("logout").onclick = async () => {{
  await fetch("/logout", {{ method: "POST" }});
  location.href = "/";
}};
</script>
</body></html>"""


def _mail_page() -> str:
    """Страница "почта": очередь сообщений (текст + снимки) + отправка сейчас."""
    import html as _html
    items = list(reversed(mail_queue.snapshot()))  # новые сверху
    if items:
        rows = ""
        for it in items:
            thumb = ""
            if it["image_name"]:
                name = _html.escape(it["image_name"])
                thumb = (f'<a class="qimg" href="/history/image/{name}" target="_blank">'
                         f'<img src="/history/image/{name}" loading="lazy" alt=""></a>')
            rows += (
                f'<div class="qitem">'
                f'<div class="qmain"><div class="qmeta"><b>{_html.escape(it["created"])}</b></div>'
                f'<div class="qtext">{_html.escape(it["text"] or "—")}</div></div>'
                f"{thumb}"
                f"</div>"
            )
    else:
        rows = '<div class="note" style="padding:1rem">очередь пуста — сообщения появятся при событиях автоматики</div>'
    max_age = int(mail_queue.max_age.total_seconds())
    return f"""<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>birbs — почта</title><style>{CSS}</style></head><body>
<header><h1>birbs — почта</h1>
<div class="hdr-right">
  <a href="/">← управление</a>
  <a href="/history">история</a>
  <a href="/extra-camera" target="_blank">дополнительная камера</a>
  <button id="logout" class="btn">выйти</button>
</div>
</header>
<main>
  <section class="panel">
    <h2>Очередь <button id="mail-flush" class="btn">отправить сейчас</button></h2>
    <div id="mail-status" class="note">в очереди: {len(items)} — пачка уходит при {mail_queue.max_messages}
      сообщениях или через {max_age} сек после первого</div>
    <div id="mail-result" class="result"></div>
    <div id="queue" style="margin-top:.8rem">{rows}</div>
  </section>
</main>
<script>
async function api(path, opts) {{
  const r = await fetch(path, opts);
  let data = {{}}; try {{ data = await r.json(); }} catch (_) {{}}
  return {{ status: r.status, data }};
}}
function esc(s) {{
  return String(s).replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));
}}
let mailTimer = null;
async function loadMail() {{
  const r = await api("/api/mail");
  if (r.status === 401 || r.status === 403) {{
    // сессия сгорела (рестарт/выход) — не долбить API по кругу, а на логин
    if (mailTimer) {{ clearInterval(mailTimer); mailTimer = null; }}
    location.href = "/";
    return;
  }}
  const d = r.data || {{}};
  document.getElementById("mail-status").textContent =
    "в очереди: " + d.pending + " — пачка уходит при " + d.max_messages +
    " сообщениях или через " + Math.round(d.max_age_seconds) + " сек после первого";
  const wrap = document.getElementById("queue");
  const items = d.items || [];
  if (!items.length) {{ wrap.innerHTML = '<div class="note" style="padding:1rem">очередь пуста</div>'; return; }}
  wrap.innerHTML = items.slice().reverse().map(it =>
    '<div class="qitem"><div class="qmain">' +
    '<div class="qmeta"><b>' + esc(it.created) + '</b></div>' +
    '<div class="qtext">' + esc(it.text || "—") + '</div></div>' +
    (it.image_name ? '<a class="qimg" href="/history/image/' + encodeURIComponent(it.image_name) + '" target="_blank">' +
    '<img src="/history/image/' + encodeURIComponent(it.image_name) + '" loading="lazy" alt=""></a>' : "") +
    '</div>').join("");
}}
document.getElementById("logout").onclick = async () => {{
  await fetch("/logout", {{ method: "POST" }});
  location.href = "/";
}};
document.getElementById("mail-flush").onclick = async () => {{
  const res = document.getElementById("mail-result");
  const r = await api("/api/mail/flush", {{ method: "POST" }});
  if (r.status === 200) {{ res.className = "result ok"; res.textContent = "отправлено сообщений: " + r.data.sent; }}
  else {{ res.className = "result bad"; res.textContent = "ошибка: " + (r.data.error || ("HTTP " + r.status)); }}
  loadMail();
}};
loadMail();
mailTimer = setInterval(loadMail, 10000);
</script>
</body></html>"""


# ---------------------------------------------------------------------------
# HTTP-обработчик
# ---------------------------------------------------------------------------
def _make_server_class(handler):
    try:
        from socketserver import ThreadingMixIn

        class _Srv(ThreadingMixIn, HTTPServer):
            daemon_threads = True
        return _Srv
    except Exception:
        return HTTPServer


class Handler(BaseHTTPRequestHandler):

    server_version = "birbs/1.0"

    # --- утилиты ---
    def _ip(self) -> str:
        return self.client_address[0]

    def _note_bad(self) -> None:
        try:
            auth.record_failure(self._ip())
        except Exception:
            pass

    def _send(self, code: int, body, ctype: str = "application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        elif not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        if n <= 0:
            return {}
        raw = self.rfile.read(min(n, MAX_BODY))
        try:
            d = json.loads(raw.decode("utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return None

    def _session(self):
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            kv = part.strip()
            if kv.startswith("session="):
                return kv[len("session="):]
        return None

    def _authed(self) -> bool:
        return auth.valid_session(self._session())

    def _reject_auth(self):
        # API без валидной сессии -> 401.
        # ВАЖНО: НЕ засчитываем в автобан. Страницы шлют пачки API-запросов при
        # загрузке (/api/auto + /api/cameras), а /mail — каждый 10с. После
        # рестарта сервиса сессия сгорает, но открытые вкладки сразу начинают
        # долбить API старым cookie -> бан без причины. В счётчик автобана
        # идут только неудачные попытки логина (_login) — реальный вектор перебора.
        self._send(401, {"error": "unauthorized"},
                   extra={"Set-Cookie": "session=; Path=/; Max-Age=0"})

    def _redirect_login(self):
        # страница (не API) без сессии -> спокойно на страницу логина
        self.send_response(303)
        self.send_header("Location", "/")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _banned(self) -> bool:
        if auth.is_banned(self._ip()):
            self._send(403, {"error": "too many failed attempts, IP temporarily banned"})
            return True
        return False

    # --- маршруты ---
    def do_GET(self):
        if self._banned():
            return
        path = self.path.split("?")[0]

        if path in ("/favicon.ico", "/manifest.json"):
            self.send_response(204)
            self.end_headers()
            return

        if path == "/":
            if self._authed():
                self._send(200, _app_page(), ctype="text/html; charset=utf-8")
            else:
                self._send(200, LOGIN_PAGE.replace("__CSS__", CSS), ctype="text/html; charset=utf-8")
            return

        # далее — только авторизованные:
        # страницы без сессии редиректят на логин, API — 401;
        # в автобан попадают только неудачные попытки логина (401 на API —
        # нет: открытые вкладки шлют пачки API-запросов, а после рестарта
        # сервиса сессия сгорает и вкладки давали ложный бан)
        if not self._authed():
            if path.startswith("/api/"):
                self._reject_auth()
            else:
                self._redirect_login()
            return

        if path == "/history":
            self._send(200, _history_page(), ctype="text/html; charset=utf-8")
        elif path == "/mail":
            self._send(200, _mail_page(), ctype="text/html; charset=utf-8")
        elif path == "/api/history":
            self._send(200, {
                "dir": str(history.base_dir),
                "max_images": history.max_images,
                "max_log_lines": history.max_log_lines,
                "images": history.list_images(limit=200),
                "log": history.tail_log(500),
            })
        elif path.startswith("/history/image/"):
            self._history_image(path[len("/history/image/"):])
        elif path == "/api/cameras":
            self._send(200, {
                "mapping": cameras_payload(),
                "available": sorted(container.device_ids()),
            })
        elif path == "/api/auto":
            self._send(200, auto_payload())
        elif path == "/api/mail":
            self._send(200, {
                "pending": mail_queue.pending(),
                "max_messages": mail_queue.max_messages,
                "max_age_seconds": mail_queue.max_age.total_seconds(),
                "items": mail_queue.snapshot(),
            })
        elif path.startswith("/extra-camera"):
            self._proxy()
        elif path == "/api/devices":
            self._send(200, {"devices": {k: v for k, v in DEVICES.items()}})
        elif path == "/api/levels":
            self._levels()
        elif path.startswith("/api/video/"):
            self._video(path[len("/api/video/"):])
        elif path == "/api/audio/listen":
            self._audio_listen()
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if self._banned():
            return
        path = self.path.split("?")[0]

        if path == "/login":
            self._login()
            return

        if not self._authed():
            if path == "/logout":
                self._logout()
            else:
                self._reject_auth()
            return

        if path == "/logout":
            self._logout()
        elif path.startswith("/api/video/") and path.endswith("/stop"):
            # явная остановка камеры (кнопка «остановить стрим»)
            self._video_stop(path[len("/api/video/"):-len("/stop")])
        elif path.startswith("/extra-camera"):
            # прокси: страница по другой стороне может и POST шлать
            self._proxy()
        elif path == "/api/auto":
            body = self._json()
            if body is None:
                self._send(400, {"error": "bad json"})
                return
            try:
                result = apply_auto(body)
            except Exception as e:
                self._send(500, {"error": f"apply failed: {e}"})
                return
            # сохранили (автоматика + камеры) — переживёт перезагрузку
            try:
                save_all()
            except Exception as e:
                logger.error(f"config save failed: {e}")
            self._send(200, {"ok": True, "result": result, "state": auto_payload()})
        elif path == "/api/cameras":
            body = self._json()
            if body is None:
                self._send(400, {"error": "bad json"})
                return
            if not isinstance(body, dict) or not body:
                self._send(400, {"error": "expected {device: camera_id}"})
                return
            result = apply_cameras(body)
            if any(v == "ok" for v in result.values()):
                try:
                    save_all()
                except Exception as e:
                    logger.error(f"config save failed: {e}")
                    history.log(f"cameras: {result} — ОШИБКА сохранения: {e}")
                else:
                    history.log(f"cameras mapping applied: {result}")
            else:
                history.log(f"cameras mapping rejected: {result}")
            self._send(200, {"ok": any(v == "ok" for v in result.values()), "result": result, "mapping": cameras_payload()})
        elif path == "/api/mail/flush":
            # отправить накопленное прямо сейчас (не дожидаясь лимитов очереди)
            try:
                sent = mail_queue.flush()
            except Exception as e:
                self._send(500, {"ok": False, "error": str(e)})
                return
            self._send(200, {"ok": True, "sent": sent})
        elif path.startswith("/api/manual/"):
            self._manual(path[len("/api/manual/"):])
        else:
            self._send(405, {"error": "method not allowed"})

    # --- действия ---
    def _login(self):
        body = self._json()
        if body is None:
            self._note_bad()
            self._send(400, {"error": "bad json"})
            return
        username = str(body.get("username", ""))
        password = str(body.get("password", ""))
        if username == settings.web["username"] and password == settings.web["password"]:
            auth.clear_failures(self._ip())
            token = auth.create_session()
            self._send(200, {"ok": True},
                       extra={"Set-Cookie": f"session={token}; Path=/; HttpOnly; SameSite=Lax"})
        else:
            banned = auth.record_failure(self._ip())
            code = 403 if banned else 401
            msg = "too many failed attempts, IP temporarily banned" if banned else "неверный логин/пароль"
            self._send(code, {"error": msg})

    def _logout(self):
        tok = self._session()
        if tok:
            auth.delete_session(tok)
        self._send(200, {"ok": True}, extra={"Set-Cookie": "session=; Path=/; Max-Age=0"})

    def _proxy(self):
        """Reverse-прокси: /extra-camera[/...] -> settings.proxy['target'][/...].

        Ответ цели стримится в клиент по кускам БЕЗ буферинга (аналог nginx
        proxy_buffering off): read1() отдаёт данные как только они пришли.
        Важно: read(n) на потоке без Content-Length (MJPEG) блокируется,
        пока не накопит n байт — видео бы шло кусками и тормозило.
        Только для залогиненных (маршрут выше уже проверяет сессию).
        """
        import urllib.error
        import urllib.request

        root = settings.proxy["target"].rstrip("/")
        path_part, _, query = self.path.partition("?")
        prefix = "/extra-camera"
        if path_part in (prefix, prefix + "/"):
            target_path = "/"
        elif path_part.startswith(prefix + "/"):
            target_path = path_part[len(prefix):]
        else:
            self._send(404, {"error": "not found"})
            return
        url = root + target_path
        if query:
            url += "?" + query

        headers = {
            k: v for k, v in self.headers.items()
            if k.lower() not in PROXY_HOP_HEADERS
        }
        body = None
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        if n > 0:
            body = self.rfile.read(min(n, MAX_BODY))

        try:
            req = urllib.request.Request(url, data=body, method=self.command, headers=headers)
            resp = urllib.request.urlopen(req, timeout=settings.proxy["timeout"])
        except urllib.error.HTTPError as e:
            # цель ответила ошибкой — показываем её как есть
            data = e.read()
            ctype = e.headers.get("Content-Type", "text/plain; charset=utf-8")
            self._send(e.code, data, ctype=ctype)
            return
        except Exception as e:
            self._send(502, {"error": f"прокси: {root} недоступен ({type(e).__name__}: {e})"})
            return

        try:
            self.send_response(resp.status)
            for k, v in resp.headers.items():
                if k.lower() in PROXY_HOP_HEADERS:
                    continue
                self.send_header(k, v)
            # анти-буферинг (аналог nginx proxy_buffering off):
            # read1() отдаёт данные как только они пришли, а read(n) на потоке
            # без Content-Length (MJPEG) блокируется, пока не накопит n байт
            # — видео тогда шло "кусками по 64 КБ" и тормозило.
            self.send_header("X-Accel-Buffering", "no")  # если встанет nginx
            self.end_headers()
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except Exception:
            # клиент ушёл / цель оборвала поток — просто рвём соединение
            self.close_connection = True
        finally:
            try:
                resp.close()
            except Exception:
                pass

    def _history_image(self, name):
        import posixpath
        # защита от ../: имя должно быть простым файлом в папке images
        name = posixpath.basename(str(name))
        if not name or name in (".", ".."):
            self._send(404, {"error": "not found"})
            return
        p = history.images_dir / name
        if not p.is_file():
            self._send(404, {"error": "image not found"})
            return
        try:
            data = p.read_bytes()
        except OSError as e:
            self._send(500, {"error": f"read failed: {e}"})
            return
        self._send(200, data, ctype="image/jpeg")

    def _levels(self):
        wl = birbs.water_level
        data = {
            b: {
                "level": DRINKERS[b].water_sensor.level,
                "raw": wl.level(RAW_IDX[b])[0],
                "busy": is_busy(b),
            }
            for b in ("pop", "pek")
        }
        self._send(200, data)

    def _video(self, key):
        dev = DEVICES.get(key)
        if dev is None:
            self._send(404, {"error": "no such device"})
            return
        cam = dev["camera"]
        available = sorted(container.device_ids())
        if cam not in available:
            # маппинг указывает на камеру, которая не найдена при старте.
            # Чинится во вкладке «Камеры» (указать реальную /dev/videoN и сохранить)
            logger.error(f"video: {key} -> камера {cam} не найдена; доступны: {available}")
            self._send(503, {"error": f"камера {cam} (маппинг {key}) не найдена; "
                                      f"доступны: {available} — поправь вкладку «Камеры»"})
            return
        if not container.select_stream(cam):
            logger.error(f"video: не удалось запустить камеру {cam} для {key}")
            self._send(503, {"error": f"не удалось запустить камеру {cam}"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            for chunk in container.stream_frame(encode=True):
                self.wfile.write(chunk)
                self.wfile.flush()
        except Exception:
            # клиент отключился / камера умерла. Останавливаем ТОЛЬКО этот стрим:
            # stop_streams() (все) мог бы убить только что запущенный при переключении
            # новый стрим. stop_stream() идемпотентен — повторный вызов безопасен.
            try:
                container.stop_stream(cam)
            except Exception:
                pass

    def _video_stop(self, key):
        dev = DEVICES.get(key)
        if dev is None:
            self._send(404, {"error": "no such device"})
            return
        cam = dev["camera"]
        try:
            container.stop_stream(cam)  # идемпотентно: остановили — ок, не было — тоже ок
        except Exception as e:
            self._send(500, {"ok": False, "error": f"stop failed: {e}"})
            return
        self._send(200, {"ok": True})

    def _audio_listen(self):
        """Микрофон OrangePi -> браузер: живой поток PCM S16_LE без сжатия.

        JS на странице управления читает поток (fetch + ReadableStream) и
        кидает чанки в Web Audio API, браузер воспроизводит «на лету».
        Клиент закрыл соединение («не слушать») -> arecord убивается,
        OrangePi не жует CPU. Запуск/остановка симметричные, как у стрима.
        """
        cap = AudioCapture(
            settings.audio["device"],
            settings.audio["rate"],
            settings.audio["channels"],
        )
        try:
            cap.start()
        except AudioCaptureError as e:
            logger.error(f"audio listen: {e}")
            self._send(503, {"error": str(e)})
            return
        try:
            self.send_response(200)
            self.send_header(
                "Content-Type",
                f"audio/L16; rate={settings.audio['rate']}; channels={settings.audio['channels']}",
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")  # если появится nginx
            self.end_headers()
            logger.info(f"audio listen: started (device={settings.audio['device']}, from {self._ip()})")
            for chunk in cap.chunks():
                self.wfile.write(chunk)
        except OSError:
            # клиент ушёл (BrokenPipe/ConnectionReset) — это норма
            logger.info(f"audio listen: client disconnected ({self._ip()})")
        except Exception as e:
            logger.error(f"audio listen: stream error: {e}")
        finally:
            cap.stop()

    def _manual(self, rest):
        parts = rest.split("/")
        if len(parts) != 2:
            self._send(400, {"error": "bad request"})
            return
        key, action = parts
        dev = DEVICES.get(key)
        if dev is None:
            self._send(404, {"error": "no such device"})
            return
        birb, btype = dev["birb"], dev["type"]
        if action not in ACTIONS_BY_TYPE[btype]:
            self._send(400, {"error": f"bad action '{action}' for {btype}"})
            return

        if not try_acquire(birb):
            history.log(f"manual: {key} {action} — устройство занято (409)")
            self._send(409, {"ok": False, "error": "устройство занято (идёт другое действие)"})
            return

        try:
            if action == "fill":
                DRINKERS[birb].fill()
                msg = "налито"
            elif action == "empty":
                DRINKERS[birb].empty()
                msg = "слито"
            elif action == "feed":
                FEEDERS[birb].feed()
                msg = "покормили"
            elif action == "empty_box":
                FEEDERS[birb].empty()
                msg = "кормушка очищена"
            else:
                self._send(400, {"ok": False, "error": "unknown action"})
                return

            payload = {"ok": True, "msg": msg}
            if btype == "drinker":
                level = DRINKERS[birb].water_sensor.level
                raw = birbs.water_level.level(RAW_IDX[birb])[0]
                payload["level"] = {"level": level, "raw": raw}
                history.log(f"manual: {key} {action} — {msg} (уровень {level} мм, raw {raw})")
            else:
                history.log(f"manual: {key} {action} — {msg}")
            self._send(200, payload)
        except Exception as e:
            err = f"manual: {key} {action} — ОШИБКА: {type(e).__name__}: {e}"
            history.log(err)
            # ошибки — и в очередь почты (видно и в /mail, и в письме)
            try:
                mail_queue.enqueue(text=err)
            except Exception:
                pass
            self._send(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})
        finally:
            release(birb)

    def log_message(self, fmt, *args):
        logger.info("%s %s", self._ip(), fmt % args if args else fmt)


def reset_drinker_valves() -> None:
    """Сброс поилок: закрыть ВСЕ краны (безопасное состояние).

    После сброса питания/падения процесса кран мог остаться открытым
    (наполнение/слив не завершилось) — при старте закрываем оба на каждой
    поилке. close() идемпотентен. Сбой одной поилки не останавливает сброс
    другой.
    """
    for birb, drinker in DRINKERS.items():
        try:
            drinker.in_valve.close()
            drinker.out_valve.close()
        except Exception as e:
            logger.error(f"reset drinker {birb} valves failed: {e}")
            continue
        logger.info(f"reset drinker {birb}: все краны закрыты")


# ---------------------------------------------------------------------------
def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")

    # сброс поилок ПЕРВЫМ делом: краны закрыты, вода не течёт,
    # потом уже конфиг/автоматика (иначе автоматика может начать наполнять
    # с открытым краном)
    reset_drinker_valves()

    if settings.web["using_default_password"]:
        logger.warning(
            "BIRBS_WEB_PASS / BIRBS_WEB_USER не заданы — используем значения по умолчанию. "
            "Для внешней сети ОБЯЗАТЕЛЬНО задай их в .env!"
        )

    # восстановить конфиг (автоматика + камеры) из файла ДО старта автоматики
    try:
        loaded = load_and_apply()
        logger.info(f"config: loaded={loaded['loaded']}")
    except Exception as e:
        logger.error(f"config load error (continuing with defaults): {e}")

    start_automation()
    server_cls = _make_server_class(Handler)
    port = settings.web["port"]
    server = server_cls(("0.0.0.0", port), Handler)
    logger.info(f"birbs web: http://0.0.0.0:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("shutdown")
    finally:
        try:
            container.stop_streams()
        except Exception:
            pass


if __name__ == "__main__":
    main()
