import os, sys, types, threading, time, urllib.request

# фейк вместо src.hardware.birbs — без железа
class FakeSensor:
    def __init__(self): self._lv = 70
    @property
    def level(self): return self._lv

class FakeValve:
    def __init__(self): self.state = "closed"
    def open(self): time.sleep(0.2); self.state = "open"
    def close(self): time.sleep(0.2); self.state = "closed"

class FakeDrinker:
    def __init__(self):
        self.water_sensor = FakeSensor()
        self.in_valve = FakeValve()
        self.out_valve = FakeValve()
    def fill(self):
        time.sleep(0.5)
        self.water_sensor._lv = 60
    def empty(self):
        time.sleep(0.5)
        self.water_sensor._lv = 75

class FakeWaterLevel:
    def level(self, i):
        # семантика adafruit_register.Struct: кортез значений (индексы 2=pop, 3=pek)
        return (74 if i == 2 else 78,)

fake = types.ModuleType("src.hardware.birbs")
class Birbs:
    def __init__(self):
        self.pop_drinker = FakeDrinker()
        self.pek_drinker = FakeDrinker()
        self.water_level = FakeWaterLevel()
fake.Birbs = Birbs
sys.modules["src.hardware.birbs"] = fake

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import src.water_debug_app as app

srv = app.HTTPServer(("127.0.0.1", 9123), app.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()

def get(p):
    with urllib.request.urlopen(f"http://127.0.0.1:9123{p}", timeout=5) as r:
        return r.status, r.read().decode()

def post(p):
    req = urllib.request.Request(f"http://127.0.0.1:9123{p}", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()

print("page:", get("/")[0], "len", len(get("/")[1]))
print("levels before:", get("/levels"))
print("post fill:", post("/pop/fill"))
time.sleep(0.1)
print("levels during (busy):", get("/levels"))
print("post fill again (busy -> 409):", post("/pop/fill"))
time.sleep(0.6)
print("levels after fill:", get("/levels"))
print("post in_open:", post("/pek/in_open"))
time.sleep(0.4)
print("pek in_valve state:", app.DRINKERS["pek"].in_valve.state)
print("post out_open:", post("/pek/out_open"))
print("post out_close:", post("/pek/out_close"))
time.sleep(0.4)
print("pek out_valve state:", app.DRINKERS["pek"].out_valve.state)
def get404(p):
    try:
        return get(p)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
def post404(p):
    req = urllib.request.Request(f"http://127.0.0.1:9123{p}", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
print("404:", get404("/nope"))
print("404 post:", post404("/pop/jump"))
srv.shutdown()
print("DONE")
