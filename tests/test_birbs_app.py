"""Smoke-тест src/birbs_app.py на фейковом железе.

Проверяет: импорт, авторизацию/автобан, auto_payload/apply_auto (round-trip),
ручные действия, уровни воды и MJPEG-эндпоинт — всё через HTTP на 127.0.0.1.
Фейкаются ТОЛЬКО CircuitPython-модули (board/adafruit) и камеры.
"""
import os
import sys
import shutil

# Корень проекта — относительно этого файла (tests/ лежит в проектной папке),
# работает и на ноутбуке, и на OrangePi без хардкода пути.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Рабочая директория тестов — в проекте, не в /tmp.
WORK = os.path.join(ROOT, "tests", "_work")

# Состояние прошлых прогонов не должно влиять на текущий (репро).
shutil.rmtree(os.path.join(WORK, "history_test"), ignore_errors=True)
try:
    os.unlink(os.path.join(WORK, "config_test.json"))
except FileNotFoundError:
    pass

os.environ["BIRBS_WEB_USER"] = "testuser"
os.environ["BIRBS_WEB_PASS"] = "testpass"
os.environ["BIRBS_WEB_MAX_ATTEMPTS"] = "3"
os.environ["BIRBS_WEB_WINDOW"] = "300"
os.environ["BIRBS_WEB_BAN_DURATION"] = "60"
os.environ["BIRBS_HISTORY_DIR"] = os.path.join(WORK, "history_test")
os.environ["BIRBS_HISTORY_MAX_IMAGES"] = "5"
os.environ["BIRBS_HISTORY_MAX_LOG_LINES"] = "50"
os.environ["BIRBS_CONFIG_FILE"] = os.path.join(WORK, "config_test.json")

import json
import types
import threading
import urllib.request
import urllib.error

# ---------------------------------------------------------------------------
# Фейки
# ---------------------------------------------------------------------------
class FakeWaterLevel:
    def level(self, i):
        # 0/1 -> normalized, 2/3 -> raw; Struct.__get__ возвращает кортез -> [0]
        return (60 if i in (0, 1) else 70,)


class FakeWaterSensor:
    def __init__(self, wl, sensor_id):
        self._wl = wl
        self.sensor_id = sensor_id
    @property
    def level(self):
        return 60
    def is_full(self):
        return False
    def is_empty(self):
        return False


class FakeValve:
    def __init__(self):
        self.calls = []
    def open(self): self.calls.append("open")
    def close(self): self.calls.append("close")


class FakeDrinker:
    def __init__(self, wl, sensor_id):
        self.water_sensor = FakeWaterSensor(wl, sensor_id)
        self.in_valve = FakeValve()
        self.out_valve = FakeValve()
        self.calls = []
    def fill(self):
        self.calls.append("fill")
    def empty(self):
        self.calls.append("empty")
    def is_full(self):
        return False


class FakeFeeder:
    def __init__(self):
        self.calls = []
    def feed(self):
        self.calls.append("feed")
    def empty(self):
        self.calls.append("empty")


class Birbs:
    _inst = None
    def __new__(cls):
        if cls._inst is None:
            inst = super().__new__(cls)
            wl = FakeWaterLevel()
            inst.water_level = wl
            inst.pek_drinker = FakeDrinker(wl, 1)
            inst.pop_drinker = FakeDrinker(wl, 0)
            inst.pek_feeder = FakeFeeder()
            inst.pop_feeder = FakeFeeder()
            cls._inst = inst
        return cls._inst
    def __del__(self):
        pass


def _mod(name):
    m = types.ModuleType(name)
    sys.modules[name] = m
    return m


birbs_mod = _mod("src.hardware.birbs")
birbs_mod.Birbs = Birbs


class CameraStreamsContianer:
    _inst = None
    def __new__(cls):
        if cls._inst is None:
            cls._inst = super().__new__(cls)
            cls._inst._ids = [2, 4, 6, 8]
            cls._inst.started = []
            cls._inst.stopped = []
        return cls._inst
    def device_ids(self):
        return list(self._ids)
    def select_stream(self, device_id):
        self.started.append(device_id)
        return device_id in self._ids
    def stop_stream(self, device_id):
        self.stopped.append(device_id)
    def stop_streams(self):
        self.stopped.extend(list(self._ids))
    def stream_frame(self, encode=True):
        def gen():
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\nfakeframe\r\n"
        return gen()
    def stop_streams(self):
        pass


cont_mod = _mod("src.camera.container")
cont_mod.CameraStreamsContianer = CameraStreamsContianer


CML_CALLS = []  # вызовы фейкового логгирования: ("frame", kw) / ("msg", text)


class CameraMailLogging:
    def __init__(self, camera_container, device_mapping, history=None):
        self.camera_container = camera_container
        self.device_mapping = device_mapping
        self.history = history
    async def log_stream_frame(self, **kw):
        CML_CALLS.append(("frame", kw))
    async def log_message(self, message):
        CML_CALLS.append(("msg", message))


cml_mod = _mod("src.automatic.camera_mail_logging")
cml_mod.CameraMailLogging = CameraMailLogging

# ---------------------------------------------------------------------------
# Импорт приложения (после фейков)
# ---------------------------------------------------------------------------
import src.birbs_app as app  # noqa: E402

passed = []
failed = []


def check(name, cond, extra=""):
    if cond:
        passed.append(name)
        print(f"  ok  {name}")
    else:
        failed.append(name)
        print(f" FAIL {name} {extra}")


# --- auth ---
print("== auth ==")
auth = app.AuthState(max_attempts=3, window=300, ban_duration=60)
tok = auth.create_session()
check("session valid", auth.valid_session(tok))
check("session invalid empty", not auth.valid_session(""))
auth.clear_failures("1.2.3.4")
check("not banned initially", not auth.is_banned("1.2.3.4"))
b1 = auth.record_failure("1.2.3.4")
b2 = auth.record_failure("1.2.3.4")
b3 = auth.record_failure("1.2.3.4")
check("ban after 3 fails", (not b1) and (not b2) and b3)
check("is banned now", auth.is_banned("1.2.3.4"))

# --- auto_payload / apply_auto round-trip ---
print("== auto round-trip ==")
payload = app.auto_payload()
check("4 keys", set(payload.keys()) == {"pek_drinker", "pop_drinker", "pek_feeder", "pop_feeder"}, str(payload.keys()))
check("drinker fields", set(payload["pek_drinker"].keys()) ==
      {"autofill_status", "logging_status", "day_start_time", "day_end_time", "cooldown_period", "daily_drink_amount"})
check("feeder fields", set(payload["pop_feeder"].keys()) ==
      {"autofeed_status", "logging_status", "day_start_time", "day_end_time", "daily_feed_amount", "feed_amount"})

# смена параметров
new = {k: dict(v) for k, v in payload.items()}
new["pek_drinker"]["day_start_time"] = "08:30"
new["pek_drinker"]["cooldown_period"] = 90
new["pek_drinker"]["daily_drink_amount"] = 2
new["pop_feeder"]["feed_amount"] = 5
new["pop_feeder"]["autofeed_status"] = False

res = app.apply_auto(new)
check("apply all ok", all(v == "ok" for v in res.values()), str(res))

# проверить, что реально применилось
pek_up = app._find("drinker", "pek")
import datetime
check("day_start applied", pek_up.state.day_start_time == datetime.time(8, 30), str(pek_up.state.day_start_time))
check("cooldown applied", int(pek_up.state.cooldown_period.total_seconds()) == 90, str(pek_up.state.cooldown_period))
check("daily applied", pek_up.state.daily_drink_amount == 2)
popf_up = app._find("feeder", "pop")
check("feed_amount applied", popf_up.state.feed_amount == 5)
check("autofeed applied", popf_up.state.autofeed_status is False)

# _parse_hhmm
check("parse hhmm", app._parse_hhmm("09:15") == datetime.time(9, 15))
check("parse hhmm empty", app._parse_hhmm("") is None)

# --- HTML renders ---
print("== html ==")
page = app._app_page()
check("app page has devices", "Ручное управление" in page and "Автоматика" in page)
check("app page js injected", "pek_drinker" in page)
login = app.LOGIN_PAGE.replace("__CSS__", app.CSS)
check("login page renders", "логин" in login and "password" in login)

# --- HTTP end-to-end ---
print("== http ==")
from http.server import HTTPServer
from socketserver import ThreadingMixIn


class Srv(ThreadingMixIn, HTTPServer):
    daemon_threads = True


srv = Srv(("127.0.0.1", 0), app.Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

BASE = f"http://127.0.0.1:{port}"


def txt(x):
    if isinstance(x, (bytes, bytearray)):
        return bytes(x).decode("utf-8", "replace")
    return x if isinstance(x, str) else str(x)


def req(path, method="GET", body=None, cookie=None, ctype="application/json"):
    url = BASE + path
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = ctype
    if cookie:
        headers["Cookie"] = cookie
    r = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            raw = resp.read()
            sc = resp.status
            sc_cookie = resp.headers.get("Set-Cookie")
            sc_ct = resp.headers.get("Content-Type")
    except urllib.error.HTTPError as e:
        raw = e.read()
        sc = e.code
        sc_cookie = e.headers.get("Set-Cookie")
        sc_ct = e.headers.get("Content-Type")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception:
        parsed = raw
    return sc, parsed, sc_cookie, sc_ct


# GET / -> login page (no cookie)
sc, body, _, ct = req("/")
check("root -> login page", sc == 200 and "логин" in txt(body), f"sc={sc} ct={ct}")

# wrong login -> 401
sc, body, _, _ = req("/login", "POST", {"username": "x", "password": "y"})
check("wrong login 401", sc == 401, f"sc={sc} body={body}")

# correct login -> cookie
sc, body, cookie, _ = req("/login", "POST", {"username": "testuser", "password": "testpass"})
check("login ok", sc == 200 and cookie and "session=" in cookie, f"sc={sc} cookie={cookie}")
cookie_val = cookie.split("session=")[1].split(";")[0] if cookie else ""

# protected without cookie -> 401
sc, body, _, _ = req("/api/auto")
check("protected 401", sc == 401, f"sc={sc}")

# with cookie -> app page
sc, body, _, ct = req("/", cookie=f"session={cookie_val}")
check("root -> app page", sc == 200 and "Ручное управление" in txt(body), f"sc={sc}")

# /api/auto with cookie
sc, body, _, _ = req("/api/auto", cookie=f"session={cookie_val}")
check("api/auto 200", sc == 200 and "pek_drinker" in body, f"sc={sc}")

# /api/levels
sc, body, _, _ = req("/api/levels", cookie=f"session={cookie_val}")
check("levels 200", sc == 200 and "pek" in body and "pop" in body and "level" in body["pek"], f"sc={sc} body={body}")

# manual: pop_drinker fill (fake, returns ok)
sc, body, _, _ = req("/api/manual/pop_drinker/fill", "POST", cookie=f"session={cookie_val}")
check("manual fill 200", sc == 200 and body.get("ok") is True, f"sc={sc} body={body}")
check("manual fill msg", "налито" in str(body.get("msg")), str(body))

# manual: bad action -> 400
sc, body, _, _ = req("/api/manual/pop_feeder/fill", "POST", cookie=f"session={cookie_val}")
check("manual bad action 400", sc == 400, f"sc={sc}")

# manual: unknown device -> 404
sc, body, _, _ = req("/api/manual/xxx_drinker/fill", "POST", cookie=f"session={cookie_val}")
check("manual unknown device 404", sc == 404, f"sc={sc}")

# manual: feeder feed
sc, body, _, _ = req("/api/manual/pek_feeder/feed", "POST", cookie=f"session={cookie_val}")
check("manual feed 200", sc == 200 and body.get("ok") is True, f"sc={sc} body={body}")

# apply auto via HTTP
payload = app.auto_payload()
payload["pek_feeder"]["feed_amount"] = 7
sc, body, _, _ = req("/api/auto", "POST", payload, cookie=f"session={cookie_val}")
check("apply via http 200", sc == 200 and body.get("ok") is True, f"sc={sc} body={body}")
check("apply via http applied", app._find("feeder", "pek").state.feed_amount == 7)

# video MJPEG
sc, body, _, ct = req("/api/video/pop_drinker", cookie=f"session={cookie_val}")
check("video 200 multipart", sc == 200 and "multipart/x-mixed-replace" in (ct or ""), f"sc={sc} ct={ct}")
check("video has frame", b"fakeframe" in (body if isinstance(body, (bytes, bytearray)) else b""), f"type={type(body)}")

# video: unknown device -> 404
sc, body, _, _ = req("/api/video/xxx", cookie=f"session={cookie_val}")
check("video unknown 404", sc == 404, f"sc={sc}")

# logout
sc, body, _, _ = req("/logout", "POST", cookie=f"session={cookie_val}")
check("logout 200", sc == 200, f"sc={sc}")

# after logout, session invalid -> root -> login page
sc, body, _, _ = req("/", cookie=f"session={cookie_val}")
check("after logout -> login", "логин" in txt(body), f"sc={sc}")

def reset_ip(ip="127.0.0.1"):
    app.auth.clear_failures(ip)
    app.auth._bans.clear()


# autoban via HTTP: 3 wrong logins from same ip -> ban
reset_ip()
for _ in range(3):
    req("/login", "POST", {"username": "nope", "password": "nope"})
sc, body, _, _ = req("/login", "POST", {"username": "testuser", "password": "testpass"})
check("banned after spam", sc == 403, f"sc={sc} body={body}")

# API-запросы без сессии (401) НЕ банят: страницы шлют пачки таких запросов,
# а после рестарта открытые вкладки долбили бы API старым cookie -> ложный бан.
# В счётчик автобана идут только неудачные попытки логина.
reset_ip()
for _ in range(3):
    req("/api/manual/pop_drinker/fill", "POST")  # без cookie -> 401
sc, body, _, _ = req("/login", "POST", {"username": "testuser", "password": "testpass"})
check("unauth API 401 does not ban", sc == 200, f"sc={sc} body={body}")

# но ошибки авторизованного юзера (400/404) НЕ должны банить
reset_ip()
sc, body, cookie, _ = req("/login", "POST", {"username": "testuser", "password": "testpass"})
ok_tok = cookie.split("session=")[1].split(";")[0] if cookie else ""
for _ in range(10):
    req("/api/manual/nope_drinker/fill", "POST", cookie=f"session={ok_tok}")
    req("/api/manual/pek_feeder/bad_action", "POST", cookie=f"session={ok_tok}")
sc, body, _, _ = req("/api/manual/pek_feeder/feed", "POST", cookie=f"session={ok_tok}")
check("auth 400/404 do not ban", sc == 200, f"sc={sc} body={body}")

# --- history (прямой API: базовое + HTTP) ---
print("== history api ==")
import numpy as np
h = app.history
check("history dir exists", h.images_dir.is_dir(), str(h.images_dir))
img = (np.random.rand(24, 24, 3) * 255).astype("uint8")
name = h.save_image(img, "test-label")
check("save_image returns name", bool(name) and name.endswith(".jpg") and "test-label" in name, str(name))
check("image file exists", (h.images_dir / name).is_file())
check("save_image None ok", h.save_image(None) is None)

print("== history http ==")
sc, body, _, ct = req("/history", cookie=f"session={ok_tok}")
check("history page 200 html", sc == 200 and "история" in txt(body) and "logbox" in txt(body), f"sc={sc} ct={ct}")

sc, body, _, _ = req("/api/history", cookie=f"session={ok_tok}")
check("api/history 200", sc == 200 and "images" in body and "log" in body and "dir" in body, f"sc={sc} body={str(body)[:120]}")
check("api/history has image", isinstance(body.get("images"), list) and len(body["images"]) >= 1, str(body)[:200])
check("api/history manual line", any("manual" in l for l in body.get("log", [])), str(body.get("log", [])[-3:]))
check("api/history apply line", any("settings applied" in l for l in body.get("log", [])), str(body.get("log", [])[-5:]))

img0 = body.get("images", [{}])[0].get("name")
sc, raw, _, ct = req(f"/history/image/{img0}", cookie=f"session={ok_tok}")
check("image 200 jpeg", sc == 200 and (ct or "").startswith("image/jpeg"), f"sc={sc} ct={ct}")
check("image has bytes", isinstance(raw, (bytes, bytearray)) and len(raw) > 100, f"len={len(raw) if raw else 0}")

# traversal -> 404 (сырой http, чтобы urllib не нормализовал ..)
import http.client
c = http.client.HTTPConnection("127.0.0.1", port)
c.putrequest("GET", "/history/image/../../../../etc/passwd")
c.putheader("Cookie", f"session={ok_tok}")
c.endheaders()
r = c.getresponse()
check("traversal 404", r.status == 404, f"sc={r.status}")
r.read(); c.close()

sc, body, _, _ = req("/history/image/nope.jpg", cookie=f"session={ok_tok}")
check("missing image 404", sc == 404, f"sc={sc}")

sc, body, _, _ = req("/api/history")
check("history api protected 401", sc == 401, f"sc={sc}")

# страница без сессии теперь редиректит на логин (urllib редирект следует)
sc, body, _, _ = req("/history")
check("history page -> redirect to login", sc == 200 and "логин" in txt(body), f"sc={sc} body={str(body)[:80]}")

# --- ретеншн (в конце, чтобы не сжег строки manual/apply выше) ---
print("== history retention ==")
import time as _t
for i in range(10):
    _t.sleep(0.002)
    h.save_image(img, f"retention-{i}")
count = len(list(h.images_dir.glob("*.jpg")))
check("image retention <= max", count <= h.max_images, f"count={count} max={h.max_images}")
for i in range(80):
    h.log(f"line {i}")
lines = h.tail_log(500)
check("log lines capped", len(lines) <= h.max_log_lines, f"len={len(lines)}")
check("tail_log keeps newest", bool(lines) and lines[-1].endswith("line 79"), str(lines[-1]) if lines else "")
listed = h.list_images(limit=200)
check("list_images nonempty", bool(listed))
check("list_images sorted newest first", listed and listed[0]["name"] >= listed[-1]["name"])
check("list_images fields", listed and all(set(x) >= {"name", "ts", "label", "size"} for x in listed), str(listed[:1]))
check("list_images newest label", listed and listed[0]["label"] == "retention-9", str(listed[0]))
check("fmt ts readable", bool(listed) and listed[0]["ts"][:4] == "2026", str(listed[0]))

# --- конфиг: сохранение/загрузка в файл ---
print("== config ==")
import pathlib
CFG = pathlib.Path(os.path.join(WORK, "config_test.json"))
CFG.unlink(missing_ok=True)

# нет файла -> дефолты, без падения
res = app.load_and_apply()
check("load no file -> defaults", res["loaded"] is False, str(res))

# битый файл -> дефолты, без падения
CFG.write_text("{broken json", encoding="utf-8")
res = app.load_and_apply()
check("load broken file -> defaults", res["loaded"] is False, str(res))

# валидный файл -> применяется к живым апдейтерам и DEVICES
CFG.write_text(json.dumps({
    "auto": {
        "pek_drinker": {"autofill_status": True, "logging_status": True,
                        "day_start_time": "07:45", "day_end_time": "20:30",
                        "cooldown_period": 1234, "daily_drink_amount": 4},
        "pop_feeder": {"autofeed_status": False, "feed_amount": 9,
                       "daily_feed_amount": 2, "day_start_time": "08:00", "day_end_time": "18:00"},
    },
    "cameras": {"pek_drinker": 4, "pek_feeder": 8, "pop_drinker": 6, "pop_feeder": 2},
}), encoding="utf-8")
res = app.load_and_apply()
check("load ok", res["loaded"] is True, str(res))
import datetime as _dt
u = app._find("drinker", "pek")
check("auto day_start from file", u.state.day_start_time == _dt.time(7, 45), str(u.state.day_start_time))
check("auto cooldown from file", int(u.state.cooldown_period.total_seconds()) == 1234, str(u.state.cooldown_period))
check("auto daily from file", u.state.daily_drink_amount == 4)
u2 = app._find("feeder", "pop")
check("auto feeder from file", u2.state.feed_amount == 9 and u2.state.autofeed_status is False, str(u2.state))
check("cameras pek_drinker from file", app.DEVICES["pek_drinker"]["camera"] == 4, str(app.DEVICES))
from src.automatic.automatic_mail import camera_mail_logging as cml
check("cml mapping pek drinker", cml.device_mapping["pek"]["drinker"] == 4, str(cml.device_mapping))
check("cml mapping pop feeder", cml.device_mapping["pop"]["feeder"] == 2, str(cml.device_mapping))

# GET /api/cameras
sc, body, _, _ = req("/api/cameras", cookie=f"session={ok_tok}")
check("api/cameras 200", sc == 200 and body["mapping"]["pek_drinker"] == 4 and "available" in body, f"sc={sc} body={str(body)[:120]}")

# POST /api/cameras: валидный своп камер pek (8 <-> 4) -> применение + файл
sc, body, _, _ = req("/api/cameras", "POST", {"pek_drinker": 8, "pek_feeder": 4}, cookie=f"session={ok_tok}")
check("api/cameras apply", sc == 200 and body.get("ok") is True
      and app.DEVICES["pek_drinker"]["camera"] == 8 and app.DEVICES["pek_feeder"]["camera"] == 4, f"sc={sc} body={body}")
saved = json.loads(CFG.read_text(encoding="utf-8"))
check("cameras saved to file", saved["cameras"]["pek_drinker"] == 8 and saved["cameras"]["pek_feeder"] == 4, str(saved["cameras"]))
check("cml mapping updated after http", cml.device_mapping["pek"]["drinker"] == 8 and cml.device_mapping["pek"]["feeder"] == 4, str(cml.device_mapping))

# POST /api/cameras: несуществующая камера -> отклонено, не сохранено
sc, body, _, _ = req("/api/cameras", "POST", {"pop_feeder": 99}, cookie=f"session={ok_tok}")
check("api/cameras bad rejected", sc == 200 and body["result"]["pop_feeder"] == "no-such-camera", f"sc={sc} body={body}")
check("bad camera not applied", app.DEVICES["pop_feeder"]["camera"] == 2, str(app.DEVICES))

# POST /api/cameras: дубль (камера 6 уже у pop_drinker) -> отклонено
sc, body, _, _ = req("/api/cameras", "POST", {"pek_feeder": 6}, cookie=f"session={ok_tok}")
check("api/cameras duplicate rejected", sc == 200 and "duplicate-camera" in body["result"]["pek_feeder"], f"sc={sc} body={body}")
check("duplicate not applied", app.DEVICES["pek_feeder"]["camera"] == 4, str(app.DEVICES))

# swap (pop_feeder 2 -> 6, pop_drinker 6 -> 2): финальный маппинг без дублей -> ок
sc, body, _, _ = req("/api/cameras", "POST", {"pop_feeder": 6, "pop_drinker": 2}, cookie=f"session={ok_tok}")
check("cameras swap ok", sc == 200 and body.get("ok") is True
      and app.DEVICES["pop_feeder"]["camera"] == 6 and app.DEVICES["pop_drinker"]["camera"] == 2, f"sc={sc} body={body}")

# POST /api/auto: apply -> файл обновился, остальные поля сохранились
sc, body, _, _ = req("/api/auto", "POST", {"pek_drinker": {"cooldown_period": 777}}, cookie=f"session={ok_tok}")
check("auto save 200", sc == 200 and body.get("ok") is True, f"sc={sc}")
saved = json.loads(CFG.read_text(encoding="utf-8"))
check("auto saved to file", saved["auto"]["pek_drinker"]["cooldown_period"] == 777, str(saved["auto"]["pek_drinker"]))
check("other auto preserved in file", saved["auto"]["pek_drinker"]["day_start_time"] == "07:45", str(saved["auto"]["pek_drinker"]))

# после всех сохранений: полная перезагрузка-симуляция — load_and_apply восстанавливает
res = app.load_and_apply()
check("reload after saves", res["loaded"] is True
      and all(v == "ok" for v in res["cameras"].values())
      and app.DEVICES["pek_drinker"]["camera"] == 8
      and int(app._find("drinker", "pek").state.cooldown_period.total_seconds()) == 777, str(res))

# app page содержит панель камер
page = app._app_page()
check("app page has cameras panel", "Камеры" in page and "save-cameras" in page)

# --- почта: очередь + API ---
print("== mail queue ==")
from src.mail.queue import mail_queue
sent_batches = []
mail_queue.sender = lambda items: sent_batches.append(list(items))
mail_queue.flush()  # очистим (страховка)
mail_queue.enqueue(text="pek, drinker: test line 1")
mail_queue.enqueue(text="pop, feeder: test line 2")
sc, body, _, _ = req("/api/mail", cookie=f"session={ok_tok}")
check("api/mail 200", sc == 200 and body["pending"] == 2
      and body["max_messages"] == 20 and body["max_age_seconds"] == 300, f"sc={sc} body={body}")
sc, body, _, _ = req("/api/mail/flush", "POST", cookie=f"session={ok_tok}")
check("api/mail/flush 200", sc == 200 and body.get("ok") is True and body.get("sent") == 2, f"sc={sc} body={body}")
check("flush batch to sender", len(sent_batches) == 1 and [it.text for it in sent_batches[0]]
      == ["pek, drinker: test line 1", "pop, feeder: test line 2"], str(sent_batches))
check("queue empty after flush", mail_queue.pending() == 0, str(mail_queue.pending()))
sc, body, _, _ = req("/api/mail")
check("api/mail requires auth", sc in (401, 403), f"sc={sc} body={str(body)[:80]}")
page = app._app_page()
check("app page has mail/cam links", "почта" in page and "дополнительная камера" in page, "")

# --- почта как отдельная страница /mail ---
print("== mail page ==")
mail_queue.flush()  # страховка
mail_queue.enqueue(text="pek, drinker: queued line A", image_name=img0)
mail_queue.enqueue(text="pop, feeder: queued line B")
sc, body, _, _ = req("/mail", cookie=f"session={ok_tok}")
page_txt = txt(body)
check("mail page 200 html", sc == 200 and "почта" in page_txt and "mail-flush" in page_txt, f"sc={sc}")
check("mail page shows queued text", "queued line A" in page_txt and "queued line B" in page_txt, page_txt[:300])
check("mail page shows image thumb", f"/history/image/{img0}" in page_txt, "")
sc, body, _, _ = req("/api/mail", cookie=f"session={ok_tok}")
check("api/mail items", sc == 200 and isinstance(body.get("items"), list) and len(body["items"]) == 2
      and any(i["text"] == "pek, drinker: queued line A" and i["image_name"] == img0 for i in body["items"])
      and all("created" in i for i in body["items"]), str(body)[:300])
mail_queue.flush()  # очистить для чистоты
check("mail page empty after flush", "очередь пуста" in txt(req("/mail", cookie=f"session={ok_tok}")[1]), "")

# --- сброс кранов при старте ---
print("== valve reset ==")
sim_open = app.birbs.pek_drinker.in_valve
sim_open.open()  # симулируем: кран остался открытым после сбоя
sim_open2 = app.birbs.pop_drinker.out_valve
sim_open2.open()
app.reset_drinker_valves()
all_closed = all(
    d.in_valve.calls and d.in_valve.calls[-1] == "close"
    and d.out_valve.calls and d.out_valve.calls[-1] == "close"
    for d in (app.birbs.pek_drinker, app.birbs.pop_drinker)
)
check("all drinker valves closed after reset", all_closed,
      str([(type(d).__name__, d.in_valve.calls, d.out_valve.calls) for d in (app.birbs.pek_drinker, app.birbs.pop_drinker)]))

class _BoomValve:
    def close(self): raise RuntimeError("valve boom")
orig_boom = app.birbs.pop_drinker.in_valve
app.birbs.pop_drinker.in_valve = _BoomValve()
sim_open3 = app.birbs.pek_drinker.out_valve
sim_open3.open()
app.reset_drinker_valves()  # не должно упасть на плохом кране
check("reset survives a failing valve", sim_open3.calls[-1] == "close", str(sim_open3.calls))
app.birbs.pop_drinker.in_valve = FakeValve()

# --- кнопка «запустить/остановить стрим» ---
print("== stream toggle ==")
page = app._app_page()
check("app page has stream button", 'id="stream-btn"' in page and "запустить стрим" in page, "")
check("stream JS wired", "toggleStream" in page and "stopStream" in page and "/api/video/" in page, "")
container = app.container
n_stopped = len(container.stopped)
# ВАЖНО: секция config выше сменила маппинг камер (swap) — берём текущий, а не дефолтный
drinker_cam = app.DEVICES["pek_drinker"]["camera"]
feeder_cam = app.DEVICES["pek_feeder"]["camera"]
sc, body, _, _ = req("/api/video/pek_drinker/stop", "POST", cookie=f"session={ok_tok}")
check("video stop 200", sc == 200 and body.get("ok") is True, f"sc={sc} body={body}")
check("stop_stream called for current drinker cam", len(container.stopped) == n_stopped + 1 and container.stopped[-1] == drinker_cam, f"expect={drinker_cam} got={container.stopped}")
sc, body, _, _ = req("/api/video/pek_feeder/stop", "POST", cookie=f"session={ok_tok}")
check("video stop feeder cam", sc == 200 and container.stopped[-1] == feeder_cam, f"expect={feeder_cam} stopped={container.stopped}")
sc, body, _, _ = req("/api/video/pek_drinker/stop", "POST", cookie=f"session={ok_tok}")
check("video stop idempotent", sc == 200 and body.get("ok") is True, f"sc={sc}")
sc, body, _, _ = req("/api/video/unknown/stop", "POST", cookie=f"session={ok_tok}")
check("video stop unknown 404", sc == 404, f"sc={sc}")
sc, body, _, _ = req("/api/video/pek_drinker/stop", "POST")
check("video stop requires auth", sc in (401, 403), f"sc={sc}")

# --- редирект неавторизованных на логин ---
print("== redirect to login ==")
reset_ip()  # выше набрано неудач — иначе IP в бане и вместо 303/401 будет 403
import http.client
def raw_req(path, method="GET", cookie=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    hdrs = {"Cookie": cookie} if cookie else {}
    c.request(method, path, headers=hdrs)
    r = c.getresponse()
    data = r.read()
    loc = r.getheader("Location")
    c.close()
    return r.status, loc, data
sc, loc, data = raw_req("/history")
check("unauth /history -> 303 login", sc in (302, 303) and loc == "/", f"sc={sc} loc={loc}")
sc, loc, data = raw_req("/mail")
check("unauth /mail -> 303 login", sc in (302, 303) and loc == "/", f"sc={sc} loc={loc}")
sc, loc, data = raw_req("/extra-camera")
check("unauth /extra-camera -> 303 login", sc in (302, 303) and loc == "/", f"sc={sc} loc={loc}")
sc, loc, data = raw_req("/api/mail")
check("unauth /api/mail -> 401 (not redirect)", sc == 401 and loc is None, f"sc={sc} loc={loc}")

# --- поилка: уровень воды до/после + ошибки всегда логируются ---
print("== drinker water level + error logging ==")
import asyncio
import src.automatic.automatic_mail as am


class _FakeAsyncio:
    @staticmethod
    async def sleep(_s):
        return None


CML_CALLS.clear()
real_asyncio = am.asyncio
am.asyncio = _FakeAsyncio()
try:
    asyncio.run(am.fill_drinker("pek", True))
finally:
    am.asyncio = real_asyncio
frames = [kw.get("alt_text") for kind, kw in CML_CALLS if kind == "frame"]
check("before fill has water level", any("before fill drinker" in (t or "") and "уровень 60 мм (raw 70)" in (t or "") for t in frames), str(frames))
check("after fill has water level", any("after fill drinker" in (t or "") and "уровень 60 мм (raw 70)" in (t or "") for t in frames), str(frames))

CML_CALLS.clear()
orig_fill = app.birbs.pek_drinker.fill
def _boom():
    raise RuntimeError("fill boom")
app.birbs.pek_drinker.fill = _boom
am.asyncio = _FakeAsyncio()
try:
    asyncio.run(am.fill_drinker("pek", False))  # logging_status=False!
finally:
    am.asyncio = real_asyncio
    app.birbs.pek_drinker.fill = orig_fill
msgs = [m for kind, m in CML_CALLS if kind == "msg"]
check("fill error logged even when logging off", any("drinker got error" in m and "fill boom" in m for m in msgs), str(msgs))

CML_CALLS.clear()
orig_open = app.birbs.pek_drinker.out_valve.open
def _boom2():
    raise RuntimeError("valve boom")
app.birbs.pek_drinker.out_valve.open = _boom2
am.asyncio = _FakeAsyncio()
try:
    asyncio.run(am.empty_drinker("pek", False))  # logging_status=False!
finally:
    am.asyncio = real_asyncio
    app.birbs.pek_drinker.out_valve.open = orig_open
msgs = [m for kind, m in CML_CALLS if kind == "msg"]
check("empty error logged even when logging off", any("drinker got error" in m and "valve boom" in m for m in msgs), str(msgs))

# --- прокси /extra-camera ---
print("== proxy ==")
reset_ip()  # выше уже набралось неудач — чистим, иначе бан съест прокси-тесты
from http.server import BaseHTTPRequestHandler


class TargetHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = ("EXTRA CAMERA PAGE " + self.path).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


tsrv = Srv(("127.0.0.1", 0), TargetHandler)
tport = tsrv.server_address[1]
threading.Thread(target=tsrv.serve_forever, daemon=True).start()

orig_target = app.settings.proxy["target"]
app.settings.proxy["target"] = f"http://127.0.0.1:{tport}"
sc, body, _, _ = req("/extra-camera", cookie=f"session={ok_tok}")
check("proxy 200 + target body", sc == 200 and "EXTRA CAMERA PAGE" in txt(body), f"sc={sc} body={str(body)[:120]}")
sc, body, _, _ = req("/extra-camera/cam/stream", cookie=f"session={ok_tok}")
check("proxy subpath", sc == 200 and "/cam/stream" in txt(body), f"sc={sc} body={str(body)[:120]}")
sc, body, _, _ = req("/extra-camera/stream?r=123", cookie=f"session={ok_tok}")
check("proxy forwards query", sc == 200 and "/stream?r=123" in txt(body), f"sc={sc} body={str(body)[:120]}")
app.settings.proxy["target"] = "http://127.0.0.1:1"
sc, body, _, _ = req("/extra-camera", cookie=f"session={ok_tok}")
check("proxy target down -> 502", sc == 502, f"sc={sc} body={str(body)[:120]}")
app.settings.proxy["target"] = orig_target
tsrv.shutdown()

# анти-буферинг стрима (аналог nginx proxy_buffering off):
# цель шлёт 1 КБ и замолкает на 2 с. С read(n) прокси ждал бы накопления 64 КБ,
# и первые байты приехали бы только через ~2 с; с read1() — сразу.
import socket as _socket
import time as _time


class SlowStreamHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        self.wfile.write(b"A" * 1000)
        self.wfile.flush()
        _time.sleep(2.0)
        self.wfile.write(b"B" * 1000)
        self.wfile.flush()

    def log_message(self, *a):
        pass


ssrv = Srv(("127.0.0.1", 0), SlowStreamHandler)
sport = ssrv.server_address[1]
threading.Thread(target=ssrv.serve_forever, daemon=True).start()

orig_target = app.settings.proxy["target"]
app.settings.proxy["target"] = f"http://127.0.0.1:{sport}"
t0 = _time.monotonic()
skt = _socket.create_connection(("127.0.0.1", port), timeout=8)
skt.sendall(b"GET /extra-camera/slow HTTP/1.0\r\nHost: x\r\nCookie: session=" + ok_tok.encode() + b"\r\n\r\n")
buf = b""
skt.settimeout(6)
while b"AAAA" not in buf:
    try:
        part = skt.recv(65536)
    except (TimeoutError, OSError):
        part = b""
    if not part:
        break
    buf += part
dt = _time.monotonic() - t0
skt.close()
check("proxy no-buffering: first bytes fast", b"AAAA" in buf and dt < 1.5, f"dt={dt:.2f}s buf={buf[:80]!r}")
app.settings.proxy["target"] = orig_target
ssrv.shutdown()

# --- прослушивание микрофона (аудио-стрим) ---
print("== mic listen ==")
reset_ip()

# HTML: кнопка + JS + rate из settings
sc, page, _, _ = req("/", cookie=f"session={ok_tok}")
page_txt = txt(page)
check("app page has listen button", 'id="listen-btn"' in page_txt and 'id="listen-note"' in page_txt, "")
check("listen js wired", "toggleListen" in page_txt and "startListen" in page_txt and "/api/audio/listen" in page_txt, "")
check("audio rate injected", f"const AUDIO_RATE = {app.settings.audio['rate']}" in page_txt, "")

class FakeAudioCapture:
    def __init__(self, device="default", rate=44100, channels=1):
        self.device, self.rate, self.channels = device, rate, channels
        self.started = False
        self.stopped = False
    def start(self):
        self.started = True
    def chunks(self, size=4096):
        buf = bytes(range(256)) * 32  # 8192 байт "pcm"
        for off in range(0, len(buf), size):
            yield buf[off:off + size]
    def stop(self):
        self.stopped = True

LISTEN_CAPS = []
class TrackingAudioCapture(FakeAudioCapture):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        LISTEN_CAPS.append(self)

orig_ac = app.AudioCapture
app.AudioCapture = TrackingAudioCapture

# без сессии -> 401 (и без учёта в автобане)
sc, body, _, _ = req("/api/audio/listen")
check("listen requires auth", sc == 401, f"sc={sc} body={str(body)[:80]}")

# с сессией -> 200 + pcm-байты + capture стартовал и остановился
sc, body, _, ct = req("/api/audio/listen", cookie=f"session={ok_tok}")
b = body if isinstance(body, (bytes, bytearray)) else b""
check("listen streams pcm", sc == 200 and len(b) == 8192, f"sc={sc} len={len(b)}")
check("listen content-type pcm", "audio/L16" in (ct or ""), ct or "")
check("capture started+stopped", bool(LISTEN_CAPS) and LISTEN_CAPS[-1].started and LISTEN_CAPS[-1].stopped,
      str([(c.started, c.stopped) for c in LISTEN_CAPS]))
check("capture got settings args", bool(LISTEN_CAPS) and
      LISTEN_CAPS[-1].device == app.settings.audio["device"] and
      LISTEN_CAPS[-1].rate == app.settings.audio["rate"],
      str(getattr(LISTEN_CAPS[-1], "device", None)) + "/" + str(getattr(LISTEN_CAPS[-1], "rate", None)))

# сбой захвата -> 503 с текстом причины
class BoomAudioCapture:
    def __init__(self, *a, **k): pass
    def start(self):
        raise app.AudioCaptureError("устройство занято")
    def chunks(self, size=4096):
        return
        yield b""
    def stop(self): pass
app.AudioCapture = BoomAudioCapture
sc, body, _, _ = req("/api/audio/listen", cookie=f"session={ok_tok}")
check("listen 503 on capture error", sc == 503 and "устройство занято" in txt(body), f"sc={sc} body={str(body)[:120]}")
app.AudioCapture = orig_ac

# --- AudioCapture unit (фейковый Popen) ---
import src.audio.microphone as micmod
import io as _io


class FakeProc:
    def __init__(self, data=b"", poll=None, err=b""):
        self.stdout = _io.BytesIO(data)
        self.stderr = _io.BytesIO(err)
        self._poll = poll
        self.terminated = False
    def poll(self):
        return self._poll
    def terminate(self):
        self.terminated = True
    def wait(self, timeout=None):
        return 0
    def kill(self):
        self.terminated = True


ac = micmod.AudioCapture()
fp = FakeProc(data=b"pcm" * 100)
ac._proc = fp
data = b"".join(ac.chunks(64))
check("capture chunks reads stdout", data == b"pcm" * 100, str(len(data)))
ac.stop()
check("capture stop terminates proc", fp.terminated and ac._proc is None, "")
ac.stop()
check("capture stop idempotent", True, "")

# start: нет arecord -> понятная ошибка
which_orig = micmod.shutil.which
micmod.shutil.which = lambda name: None
ac2 = micmod.AudioCapture()
try:
    ac2.start()
    check("start without arecord -> error", False, "")
except micmod.AudioCaptureError as e:
    check("start without arecord -> error", "alsa-utils" in str(e), str(e))
finally:
    micmod.shutil.which = which_orig

# start: устройство занято (arecord упал сразу) -> ошибка со stderr
popen_orig = micmod.subprocess.Popen
micmod.subprocess.Popen = lambda *a, **k: FakeProc(poll=1, err=b"arecord: set_params: 16: Device or resource busy")
ac3 = micmod.AudioCapture()
ac3.START_GRACE_SECONDS = 0.05
try:
    ac3.start()
    check("start busy device -> error", False, "")
except micmod.AudioCaptureError as e:
    check("start busy device -> error", "busy" in str(e), str(e))
finally:
    micmod.subprocess.Popen = popen_orig

# config_store: атомарность — рядом нет .tmp-остатков
leftovers = list(CFG.parent.glob(CFG.name + ".*.tmp"))
check("no tmp leftovers", not leftovers, str(leftovers))

srv.shutdown()

# ---------------------------------------------------------------------------
print(f"\nRESULT: {len(passed)} passed, {len(failed)} failed")
if failed:
    print("FAILED:", failed)
    sys.exit(1)
print("ALL OK")
