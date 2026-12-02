"""Интеграция: реальный CameraMailLogging + реальная History.

Проверяет, что при событии автоматики:
  * кадр сохраняется в images/ с label "<birb>-<device>",
  * в history.log попадает строка события,
  * при отсутствии кадра — строка с "(no image)",
  * log_message пишет строку в лог.
"""
import os
import shutil

# Корень проекта — относительно файла (tests/ в проектной папке)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.join(ROOT, "tests", "_work")

# Состояние прошлых прогонов не должно влиять на текущий (репро).
shutil.rmtree(os.path.join(WORK, "history_integration"), ignore_errors=True)

os.environ["BIRBS_HISTORY_DIR"] = os.path.join(WORK, "history_integration")
os.environ["BIRBS_HISTORY_MAX_IMAGES"] = "10"
os.environ["BIRBS_HISTORY_MAX_LOG_LINES"] = "100"

import sys
import types
import asyncio
import numpy as np

# --- фейки до импортов ---
td = types.ModuleType("timeout_decorator")
class TimeoutError(Exception):  # noqa: A001
    pass
td.TimeoutError = TimeoutError
sys.modules["timeout_decorator"] = td

sys.path.insert(0, ROOT)


class FakeWaterLevel:
    def level(self, i):
        return (60,)


class FakeWaterSensor:
    @property
    def level(self):
        return 60
    def is_full(self):
        return False
    def is_empty(self):
        return False


class FakeValve:
    def open(self): pass
    def close(self): pass


class FakeDrinker:
    def __init__(self):
        self.water_sensor = FakeWaterSensor()
        self.in_valve = FakeValve()
        self.out_valve = FakeValve()
    def fill(self): pass
    def empty(self): pass
    def is_full(self):
        return False


class FakeFeeder:
    def feed(self): pass
    def empty(self): pass


class Birbs:
    _inst = None
    def __new__(cls):
        if cls._inst is None:
            inst = super().__new__(cls)
            inst.water_level = FakeWaterLevel()
            inst.pek_drinker = FakeDrinker()
            inst.pop_drinker = FakeDrinker()
            inst.pek_feeder = FakeFeeder()
            inst.pop_feeder = FakeFeeder()
            cls._inst = inst
        return cls._inst


birbs_mod = types.ModuleType("src.hardware.birbs")
birbs_mod.Birbs = Birbs
sys.modules["src.hardware.birbs"] = birbs_mod

FRAME = (np.random.rand(32, 32, 3) * 255).astype("uint8")


class CameraStreamsContianer:
    _inst = None
    def __new__(cls):
        if cls._inst is None:
            cls._inst = super().__new__(cls)
            cls._inst.fail = False
        return cls._inst
    def device_ids(self):
        return [2, 4, 6, 8]
    def select_stream(self, device_id):
        return device_id in (2, 4, 6, 8)
    def stream_frame(self, encode=True):
        def gen():
            if self.fail:
                raise RuntimeError("stream dead")
            yield FRAME.copy()
        return gen()
    def stop_streams(self):
        pass


cont_mod = types.ModuleType("src.camera.container")
cont_mod.CameraStreamsContianer = CameraStreamsContianer
sys.modules["src.camera.container"] = cont_mod

sent_batches = []
from src.mail.queue import mail_queue  # noqa: E402
mail_queue.sender = lambda items: sent_batches.append(list(items))
mail_queue.flush()  # очистим на случай остатков

# --- импорты реальных модулей ---
from src.automatic.history import History  # noqa: E402
import src.automatic.camera_mail_logging as cml_mod  # noqa: E402
from src.automatic.camera_mail_logging import CameraMailLogging  # noqa: E402
from src.utils import settings  # noqa: E402

import shutil
shutil.rmtree(os.path.join(WORK, "history_integration"), ignore_errors=True)

h = History(
    base_dir=settings.history["dir"],
    max_images=settings.history["max_images"],
    max_log_lines=settings.history["max_log_lines"],
)

PASS = 0
FAIL = 0
def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {name}")
    else:
        FAIL += 1
        print(f" FAIL {name} {extra}")


logging = CameraMailLogging(
    CameraStreamsContianer(),
    device_mapping={"pek": {"feeder": 4, "drinker": 6}, "pop": {"feeder": 2, "drinker": 8}},
    history=h,
)

# --- событие с кадром: в очередь (не отправлено сразу) + история (image + строка) ---
sent_batches.clear()
asyncio.run(logging.log_stream_frame(birb_id="pek", device_type="drinker", alt_text="before fill"))
check("enqueued, not sent yet", mail_queue.pending() == 1 and not sent_batches,
      f"pending={mail_queue.pending()} sent={sent_batches}")
images = h.list_images()
check("image saved to history", len(images) == 1, str(images))
check("image label", images and images[0]["label"] == "pek-drinker", str(images))
img_name = images[0]["name"] if images else None
lines = h.tail_log(50)
check("log line for event", len(lines) == 1 and "pek drinker: before fill" in lines[0], str(lines))

# --- событие БЕЗ кадра (стрим мёртв): строка с (no image), файла нет ---
cont = CameraStreamsContianer()
cont.fail = True
asyncio.run(logging.log_stream_frame(birb_id="pop", device_type="feeder", alt_text="after feed"))
images2 = h.list_images()
check("no new image on dead stream", len(images2) == 1, str(images2))
lines2 = h.tail_log(50)
check("log line with (no image)", lines2[-1].endswith("pop feeder: after feed (no image)"), str(lines2))
check("still queued, not sent", mail_queue.pending() == 2 and not sent_batches,
      f"pending={mail_queue.pending()}")
cont.fail = False

# --- log_message -> в очередь + строка ---
asyncio.run(logging.log_message("pop drinker got error TestError"))
lines3 = h.tail_log(50)
check("log_message line", lines3[-1].endswith("pop drinker got error TestError"), str(lines3))
check("3 in queue, none sent", mail_queue.pending() == 3 and not sent_batches,
      f"pending={mail_queue.pending()} sent={len(sent_batches)}")

# --- flush: пачкой одним батчем; ссылки на файлы разрешены в пути ---
sent_n = mail_queue.flush()
check("flush sent 3", sent_n == 3 and len(sent_batches) == 1, f"sent_n={sent_n} batches={len(sent_batches)}")
batch = sent_batches[0]
check("batch order", [it.text for it in batch] == [
    "pek, drinker: before fill",
    "pop, feeder: after feed (no image)",
    "pop drinker got error TestError",
], str([it.text for it in batch]))
check("image item: name+path", batch[0].image_name == img_name and batch[0].image_path == str(h.images_dir / img_name),
      f"name={batch[0].image_name} path={batch[0].image_path}")
import pathlib
check("image file on disk", pathlib.Path(batch[0].image_path).is_file(), str(batch[0].image_path))
check("no-image item: no ref", batch[1].image_name is None and batch[1].image_path is None)
check("text item: no ref", batch[2].image_name is None)
check("queue empty after flush", mail_queue.pending() == 0, str(mail_queue.pending()))

# --- get_frame_from_stream: мёртвый стрим -> None, не исключение ---
cont.fail = True
frame = logging.get_frame_from_stream("pek", "feeder")
check("dead stream -> None (no raise)", frame is None)
cont.fail = False
frame = logging.get_frame_from_stream("pek", "feeder")
check("alive stream -> frame", isinstance(frame, np.ndarray))

print(f"\nRESULT: {PASS} passed, {FAIL} failed")
print("ALL OK" if FAIL == 0 else "SOME FAILED")
sys.exit(1 if FAIL else 0)
