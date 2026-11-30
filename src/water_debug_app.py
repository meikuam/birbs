"""
Минимальный веб-сервер для отладки уровня воды.
Уровень обновляется каждые 300мс, во время fill/empty тоже.
Запуск из корня проекта: python src/water_debug_app.py [порт]  (порт по умолчанию 9001)
"""
import sys
sys.path.append('.')

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from src.hardware.birbs import Birbs

birbs = Birbs()
DRINKERS = {"pop": birbs.pop_drinker, "pek": birbs.pek_drinker}
# Индексы сырых регистров: WaterLevel.level(i) -> 2 = 0x08 (pop), 3 = 0x09 (pek).
# Важно: дескриптор Struct читает регистр в момент доступа, поэтому читать надо
# в каждом запросе, а не один раз при импорте (иначе значение замораживается).
RAW_IDX = {"pop": 2, "pek": 3}
BUSY = {b: False for b in DRINKERS}

PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>birbs water</title>
<style>
  body { font-family: monospace; margin: 2rem auto; max-width: 480px; }
  .drinker { border: 1px solid #ccc; border-radius: 8px; padding: 1rem; margin-bottom: 1rem; }
  .level { font-size: 1.8rem; font-weight: bold; }
  .raw { color: #666; font-size: 0.85rem; }
</style></head>
<body>
<h1>birbs water level</h1>
<div id="pop" class="drinker"></div>
<div id="pek" class="drinker"></div>
<script>
function cmd(b, a) {
  fetch("/" + b + "/" + a, { method: "POST" })
    .then(r => r.json())
    .then(x => { if (!x.ok) alert("error: " + x.error); });
}
for (const b of ["pop", "pek"]) {
  document.getElementById(b).innerHTML =
    `<b>${b}</b> <span class="level" id="${b}_lv">?</span> <span class="raw" id="${b}_raw"></span><br>` +
    `<button onclick="cmd('${b}', 'fill')">fill</button> ` +
    `<button onclick="cmd('${b}', 'empty')">empty</button><br>` +
    `вход: <button onclick="cmd('${b}', 'in_open')">открыть</button> ` +
    `<button onclick="cmd('${b}', 'in_close')">закрыть</button><br>` +
    `слив: <button onclick="cmd('${b}', 'out_open')">открыть</button> ` +
    `<button onclick="cmd('${b}', 'out_close')">закрыть</button>`;
}
function tick() {
  fetch("/levels").then(r => r.json()).then(d => {
    for (const b in d) {
      document.getElementById(b + "_lv").textContent = d[b].level + (d[b].busy ? " ..." : "");
      document.getElementById(b + "_raw").textContent = "raw " + d[b].raw;
    }
  });
}
tick();
setInterval(tick, 300);
</script></body></html>"""


ACTIONS = {
    "fill": lambda d: d.fill(),
    "empty": lambda d: d.empty(),
    "in_open": lambda d: d.in_valve.open(),
    "in_close": lambda d: d.in_valve.close(),
    "out_open": lambda d: d.out_valve.open(),
    "out_close": lambda d: d.out_valve.close(),
}


def run(birb_id, action):
    try:
        ACTIONS[action](DRINKERS[birb_id])
    except Exception as e:
        print(f"{birb_id} {action} error: {e}")
    finally:
        if action in ("fill", "empty"):
            BUSY[birb_id] = False


class H(BaseHTTPRequestHandler):

    def reply(self, code, text, **headers):
        b = text.encode()
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/":
            self.reply(200, PAGE)
        elif self.path == "/levels":
            wl = birbs.water_level
            data = {
                b: {
                    "level": d.water_sensor.level,
                    "raw": wl.level(RAW_IDX[b])[0],  # свежее чтение регистра в каждом запросе
                    "busy": BUSY[b],
                }
                for b, d in DRINKERS.items()
            }
            self.reply(200, json.dumps(data), **{"Cache-Control": "no-store"})
        else:
            self.reply(404, "not found")

    def do_POST(self):
        parts = self.path.strip("/").split("/")
        if len(parts) == 2 and parts[0] in DRINKERS and parts[1] in ACTIONS:
            birb_id, action = parts
            if action in ("fill", "empty"):
                if BUSY[birb_id]:
                    self.reply(409, json.dumps({"ok": False, "error": f"{birb_id} is busy"}))
                    return
                BUSY[birb_id] = True
            threading.Thread(target=run, args=(birb_id, action), daemon=True).start()
            self.reply(200, json.dumps({"ok": True, "msg": f"{birb_id} {action} started"}))
        else:
            self.reply(404, "not found")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9001
    print(f"http://0.0.0.0:{port}")
    HTTPServer(("0.0.0.0", port), H).serve_forever()
