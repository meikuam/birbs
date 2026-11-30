"""
Минимальный веб-сервер для отладки уровня воды в поилках.

- GET  /                  — страница с уровнями (опрос раз в секунду) и кнопками fill/empty
- GET  /api/levels        — текущие уровни в JSON
- POST /api/<pop|pek>/fill   — команда fill  (последовательность как в src.automatic.automatic_mail)
- POST /api/<pop|pek>/empty  — команда empty (последовательность как в src.automatic.automatic_mail)

Запуск из корня проекта, без доп. зависимостей:
    python src/water_debug_app.py [порт]   # порт по умолчанию 9001
"""
import re
import sys
sys.path.append('.')

import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler

try:
    from http.server import ThreadingHTTPServer as HTTPServer
except ImportError:
    # fallback: простой HTTPServer (тогда во время fill/empty опрос уровней будет ждать)
    from http.server import HTTPServer

from src.hardware.birbs import Birbs

logger = logging.getLogger(__name__)

birbs = Birbs()

# сериализует команды fill/empty, чтобы они не пересекались
hw_lock = threading.Lock()

DRINKERS = {
    "pop": birbs.pop_drinker,
    "pek": birbs.pek_drinker,
}


def get_levels() -> dict:
    # без hw_lock: I2CDevice держит bus_lock на каждую транзакцию,
    # а уровень во время fill/empty как раз важно видеть
    return {
        birb_id: {
            "level": drinker.water_sensor.level,
            "min": drinker.water_sensor.min_level,
            "max": drinker.water_sensor.max_level,
            "full": drinker.is_full(),
            "empty": drinker.water_sensor.is_empty(),
        }
        for birb_id, drinker in DRINKERS.items()
    }


def do_fill(birb_id: str):
    """Аналог fill_drinker из src.automatic.automatic_mail (без камеры)."""
    drinker = DRINKERS[birb_id]
    if drinker.is_full():
        raise ValueError(f"{birb_id} already full")

    logger.info(f"{birb_id} drinker fill")
    if birb_id == "pek":
        drinker.fill()
        time.sleep(5)
        drinker.fill()
    else:
        drinker.fill()
    time.sleep(5)


def do_empty(birb_id: str):
    """Аналог empty_drinker из src.automatic.automatic_mail (без камеры)."""
    drinker = DRINKERS[birb_id]

    logger.info(f"{birb_id} empty drinker 1")
    drinker.out_valve.open()
    time.sleep(30)

    logger.info(f"{birb_id} clean drinker 2")
    drinker.fill()
    time.sleep(5)

    logger.info(f"{birb_id} empty drinker 3")
    drinker.out_valve.open()
    time.sleep(30)


PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>Birbs water debug</title>
<style>
  body { font-family: monospace; max-width: 560px; margin: 2rem auto; }
  .drinker { border: 1px solid #ccc; border-radius: 8px; padding: 1rem; margin-bottom: 1rem; }
  .level { font-size: 2rem; font-weight: bold; }
  button { padding: 0.4rem 1rem; font-size: 1rem; margin-right: 0.5rem; }
  button:disabled { opacity: 0.4; }
  .state { color: #666; font-size: 0.85rem; margin-bottom: 0.5rem; }
  .error { color: #c00; min-height: 1.2em; }
</style>
</head>
<body>
<h1>Birbs — water level debug</h1>
<div class="error" id="error"></div>
<div id="drinkers"></div>
<script>
const DRINKERS = ["pop", "pek"];

function make_card(birb) {
  const card = document.createElement("div");
  card.className = "drinker";
  card.innerHTML =
    `<div><b>${birb}</b></div>` +
    `<div class="level" id="${birb}-level">?</div>` +
    `<div class="state" id="${birb}-state"></div>` +
    `<button id="${birb}-fill">fill</button>` +
    `<button id="${birb}-empty">empty</button>`;
  document.getElementById("drinkers").appendChild(card);

  const setBusy = (busy) => {
    document.getElementById(birb + "-fill").disabled = busy;
    document.getElementById(birb + "-empty").disabled = busy;
  };

  const send = (action) => {
    setBusy(true);
    document.getElementById("error").textContent = `${birb} ${action}: running...`;
    fetch(`/api/${birb}/${action}`, { method: "POST" })
      .then(r => r.json().then(d => ({ ok: r.ok, d })))
      .then(({ ok, d }) => {
        document.getElementById("error").textContent =
          ok ? "" : `${birb} ${action}: ${d.error || JSON.stringify(d)}`;
      })
      .catch(e => { document.getElementById("error").textContent = `${birb} ${action}: ${e}`; })
      .finally(() => setBusy(false));
  };

  document.getElementById(birb + "-fill").onclick = () => send("fill");
  document.getElementById(birb + "-empty").onclick = () => {
    if (confirm(`Точно слить поилку ${birb}? Займёт ~65 секунд.`)) send("empty");
  };
}

DRINKERS.forEach(make_card);

function tick() {
  fetch("/api/levels")
    .then(r => r.json())
    .then(data => {
      if (data.error) throw new Error(data.error);
      DRINKERS.forEach(birb => {
        const s = data[birb];
        document.getElementById(birb + "-level").textContent = s.level;
        document.getElementById(birb + "-state").textContent =
          `${s.full ? "full" : "not full"} / ${s.empty ? "empty" : "not empty"} ` +
          `(min=${s.min}, max=${s.max})`;
      });
    })
    .catch(e => { document.getElementById("error").textContent = e.message || String(e); });
}

tick();
setInterval(tick, 1000);
</script>
</body>
</html>"""


class Handler(BaseHTTPRequestHandler):

    def _reply(self, code: int, body: bytes, content_type: str):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj):
        self._reply(code, json.dumps(obj).encode(), "application/json")

    def _html(self, code: int, text: str):
        self._reply(code, text.encode(), "text/html; charset=utf-8")

    def do_GET(self):
        if self.path == "/":
            self._html(200, PAGE)
        elif self.path == "/api/levels":
            try:
                self._json(200, get_levels())
            except Exception as e:
                self._json(500, {"error": str(e)})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        match = re.fullmatch(r"/api/(pop|pek)/(fill|empty)", self.path)
        if not match:
            self._json(404, {"error": "not found"})
            return
        birb_id, action = match.group(1), match.group(2)
        try:
            with hw_lock:
                if action == "fill":
                    do_fill(birb_id)
                else:
                    do_empty(birb_id)
        except Exception as e:
            logger.error(f"{birb_id} {action} failed: {e}")
            self._json(500, {"error": f"{birb_id} {action} failed: {e}"})
        else:
            logger.info(f"{birb_id} {action} done")
            self._json(200, {"ok": True, "birb": birb_id, "action": action})

    def log_message(self, format, *args):
        logger.debug(format % args)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9001
    server = HTTPServer(("0.0.0.0", port), Handler)
    logger.info(f"water debug web: http://0.0.0.0:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
