"""
Минимальный веб-сервер для отладки уровня воды.
Запуск из корня проекта: python src/water_debug_app.py [порт]  (порт по умолчанию 9001)
"""
import sys
sys.path.append('.')

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from src.hardware.birbs import Birbs

birbs = Birbs()
DRINKERS = {"pop": birbs.pop_drinker, "pek": birbs.pek_drinker}

PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>birbs water</title>
<style>
  body { font-family: monospace; margin: 2rem auto; max-width: 480px; }
  .drinker { border: 1px solid #ccc; border-radius: 8px; padding: 1rem; margin-bottom: 1rem; }
  .level { font-size: 1.8rem; font-weight: bold; }
</style></head>
<body>
<h1>birbs water level</h1>
<div id="pop" class="drinker"></div>
<div id="pek" class="drinker"></div>
<script>
function cmd(b, a) {
  fetch("/" + b + "/" + a, { method: "POST" })
    .then(r => r.json())
    .then(x => alert(x.ok ? "ok" : "error: " + x.error));
}
for (const b of ["pop", "pek"]) {
  document.getElementById(b).innerHTML =
    `<b>${b}</b> <span class="level" id="${b}_lv">?</span><br>` +
    `<button onclick="cmd('${b}', 'fill')">fill</button> ` +
    `<button onclick="cmd('${b}', 'empty')">empty</button>`;
}
setInterval(() => fetch("/levels")
  .then(r => r.json())
  .then(d => { for (const b in d) document.getElementById(b + "_lv").textContent = d[b]; }), 1000);
</script></body></html>"""


class H(BaseHTTPRequestHandler):

    def reply(self, code, text):
        b = text.encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/":
            self.reply(200, PAGE)
        elif self.path == "/levels":
            self.reply(200, json.dumps({b: d.water_sensor.level for b, d in DRINKERS.items()}))
        else:
            self.reply(404, "not found")

    def do_POST(self):
        parts = self.path.strip("/").split("/")
        if len(parts) == 2 and parts[0] in DRINKERS and parts[1] in ("fill", "empty"):
            try:
                getattr(DRINKERS[parts[0]], parts[1])()
                self.reply(200, json.dumps({"ok": True}))
            except Exception as e:
                self.reply(500, json.dumps({"error": str(e)}))
        else:
            self.reply(404, "not found")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9001
    print(f"http://0.0.0.0:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
