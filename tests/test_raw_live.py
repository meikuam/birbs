"""Проверка, что /levels отдаёт ЖИВЫЕ значения raw (не снапшот импорта).

Фейк повторяет семантику adafruit_register.Struct: дескриптор читает
регистр в момент доступа __get__ и возвращает кортез значений.
"""
import importlib.util
import json
import os
import sys
import threading
import types
import urllib.request

# "реестр" на стороне Nano
REGS = {0x00: 75, 0x01: 79, 0x08: 74, 0x09: 78}


class FakeStruct:
    def __init__(self, addr):
        self.addr = addr

    def __get__(self, obj, objtype):
        if obj is None:
            return self
        return (REGS[self.addr],)  # чтение регистра в момент доступа


class FakeWaterLevel:
    level1 = FakeStruct(0x00)
    level2 = FakeStruct(0x01)
    raw1 = FakeStruct(0x08)
    raw2 = FakeStruct(0x09)

    def level(self, i):
        if i == 0:
            return self.level1
        elif i == 1:
            return self.level2
        elif i == 2:
            return self.raw1
        elif i == 3:
            return self.raw2


class FakeWaterSensor:
    def __init__(self, wl, sid):
        self.water_level = wl
        self.sensor_id = sid

    @property
    def level(self):
        return self.water_level.level(self.sensor_id)[0]


class FakeValve:
    def open(self):
        pass

    def close(self):
        pass


class FakeDrinker:
    def __init__(self, ws):
        self.water_sensor = ws
        self.in_valve = FakeValve()
        self.out_valve = FakeValve()

    def fill(self):
        pass

    def empty(self):
        pass


class FakeBirbs:
    def __init__(self):
        wl = FakeWaterLevel()
        self.water_level = wl
        self.pop_water_sensor = FakeWaterSensor(wl, 0)
        self.pek_water_sensor = FakeWaterSensor(wl, 1)
        self.pop_drinker = FakeDrinker(self.pop_water_sensor)
        self.pek_drinker = FakeDrinker(self.pek_water_sensor)


fake_birbs = types.ModuleType("src.hardware.birbs")
fake_birbs.Birbs = FakeBirbs
sys.modules["src"] = types.ModuleType("src")
sys.modules["src.hardware"] = types.ModuleType("src.hardware")
sys.modules["src.hardware.birbs"] = fake_birbs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
spec = importlib.util.spec_from_file_location(
    "water_debug_app", os.path.join(ROOT, "src", "water_debug_app.py")
)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

PORT = 9124
srv = app.HTTPServer(("127.0.0.1", PORT), app.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()


def get_levels():
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/levels") as r:
        return json.loads(r.read())


d1 = get_levels()
print("t0:", d1)
assert d1["pop"]["level"] == 75 and d1["pop"]["raw"] == 74
assert d1["pek"]["level"] == 79 and d1["pek"]["raw"] == 78

# имитируем: вода налилась, Nano обновил регистры
REGS[0x00] = 68
REGS[0x08] = 66

d2 = get_levels()
print("t1:", d2)
assert d2["pop"]["level"] == 68 and d2["pop"]["raw"] == 66, "значения обязаны обновиться в следующем запросе"

# и обратно — слили
REGS[0x00] = 77
REGS[0x08] = 79
d3 = get_levels()
assert d3["pop"]["level"] == 77 and d3["pop"]["raw"] == 79

print("OK: raw и level живут в каждом запросе")
srv.shutdown()
