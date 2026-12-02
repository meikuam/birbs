"""Focused test: camera_stream reinit/stop behavior + container select_stream.

Verifies the fixes for the V4L2 error storm on camera switch:
  1. stop() returns in bounded time even if reads always fail (old code: join() hung forever)
  2. reinit count is capped (no deinit/init storm)
  3. fatal error marks stream stopped -> start() can restart, stream_frame() raises (no hang)
  4. stream_frame() raises ReadFrameException instead of busy-spinning
  5. select_stream leaves only the target stream running, idempotent, rejects unknown id
"""
import os
import sys
import time
import types
import threading
import numpy as np

# Корень проекта — относительно файла (tests/ в проектной папке)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# --- stub timeout_decorator (installed on OrangePi, not on the laptop) ---
td = types.ModuleType("timeout_decorator")
class TimeoutError(Exception):  # noqa: A001 - matches real module API
    pass
td.TimeoutError = TimeoutError
sys.modules["timeout_decorator"] = td

sys.path.insert(0, ROOT)

from src.camera.common import ReadFrameException  # noqa: E402
import src.camera.camera_stream as cs_mod  # noqa: E402
from src.camera.camera_stream import CameraStream  # noqa: E402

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


class FakeCamera:
    def __init__(self, source="fake", fail_times=0):
        self.source = source
        self.fail_times = fail_times
        self.reads = 0
        self.inits = 0
        self.deinits = 0
        self.cap = object()
    def initialize(self):
        self.inits += 1
        self.cap = object()
    def deinitialize(self):
        self.deinits += 1
        self.cap = None
    def read(self):
        if self.cap is None:
            raise ReadFrameException("Not initialized")
        self.reads += 1
        if self.reads <= self.fail_times:
            raise ReadFrameException("Empty frame")
        return np.zeros((48, 48, 3), dtype=np.uint8)


def make_stream(cam, error_timeout=0.01):
    s = CameraStream(cam, print_date=False, print_fps=False)
    s.error_timeout = error_timeout
    return s


# --- 1 + 2: always-failing camera, stop() must return, reinit capped ---
print("test: stop() bounded + reinit capped on failing camera")
cam = FakeCamera("fail-cam", fail_times=9999)
s = make_stream(cam)
s.start()
t0 = time.time()
s.stop()  # old code: join() would hang forever (thread reinit loop)
dt = time.time() - t0
check("stop() returned in bounded time", dt < 5, f"dt={dt:.2f}s")
# after stop the thread is dead; let any in-flight sleep finish, reinit must stop growing
n1 = cam.inits
time.sleep(0.3)
n2 = cam.inits
check("reinit count stable after stop", n1 == n2, f"n1={n1} n2={n2}")
check("reinit count capped (<= 1 start + 8 retries)", cam.inits <= 10, f"inits={cam.inits}")

# --- 3: fatal error marks stream stopped; start() can restart; stream_frame raises ---
print("test: fatal error -> stream_running False, restartable, stream_frame raises")
cam2 = FakeCamera("dead-cam", fail_times=9999)
s2 = make_stream(cam2)
s2.start()
deadline = time.time() + 10
while s2.stream_running and time.time() < deadline:
    time.sleep(0.05)
check("stream marked stopped after repeated errors", s2.stream_running is False)
check("thread dead", not (s2.thread is not None and s2.thread.is_alive()))
try:
    gen = s2.stream_frame(encode=False)
    next(gen)
    check("stream_frame raises after death", False, "no exception")
except ReadFrameException:
    check("stream_frame raises after death", True)
except Exception as e:
    check("stream_frame raises after death", False, repr(e))
s2.start()
check("start() restarts after fatal stop", s2.stream_running is True and s2.thread.is_alive())
deadline = time.time() + 10
while s2.stream_running and time.time() < deadline:
    time.sleep(0.05)
s2.stop()
check("cleanup of restarted stream ok", True)

# --- 4: stream_frame on never-started stream raises immediately (no spin) ---
print("test: stream_frame on never-started stream raises immediately")
cam3 = FakeCamera("never-cam")
s3 = make_stream(cam3)
t0 = time.time()
try:
    next(s3.stream_frame(encode=False))
    check("raises ReadFrameException", False, "no exception")
except ReadFrameException:
    check("raises ReadFrameException", True)
except Exception as e:
    check("raises ReadFrameException", False, repr(e))
check("returned fast (no busy-spin)", time.time() - t0 < 2)

# --- healthy stream still produces frames ---
print("test: healthy camera produces frames")
cam4 = FakeCamera("good-cam")
s4 = make_stream(cam4)
s4.start()
gen = s4.stream_frame(encode=False)
frames = []
t0 = time.time()
while len(frames) < 3 and time.time() - t0 < 5:
    try:
        frames.append(next(gen))
    except ReadFrameException:
        break
check("got 3 frames", len(frames) == 3)
check("frames are ndarray", all(isinstance(f, np.ndarray) for f in frames))
s4.stop()
check("stop of healthy stream ok", s4.stream_running is False)

# --- 5: container select_stream behavior ---
print("test: container select_stream")
import src.camera.container as cont_mod  # noqa: E402


class FakeStream:
    def __init__(self):
        self.running = False
        self.stops = 0
        self.starts = 0
    def stop(self):
        self.stops += 1
        self.running = False
    def start(self):
        self.starts += 1
        self.running = True


streams = {2: FakeStream(), 4: FakeStream(), 6: FakeStream(), 8: FakeStream()}
orig = cont_mod.get_available_camera_streams
cont_mod.get_available_camera_streams = lambda key_index=True: streams
cont = cont_mod.CameraStreamsContianer()
cont_mod.get_available_camera_streams = orig

check("select_stream(6) accepted", cont.select_stream(6) is True)
check("stream 6 running", streams[6].running)
check("streams 2/4/8 stopped", not any(streams[i].running for i in (2, 4, 8)))
check("select_stream(6) idempotent", cont.select_stream(6) is True)
check("select_stream(99) rejected", cont.select_stream(99) is False)
# switch 6 -> 2: 6 must stop, 2 must run
check("switch 6->2 accepted", cont.select_stream(2) is True)
check("stream 2 running after switch", streams[2].running)
check("stream 6 stopped after switch", not streams[6].running)
# rapid double switch must not raise (switch lock serializes)
try:
    cont.select_stream(8)
    cont.select_stream(4)
    check("rapid switches ok", True)
except Exception as e:
    check("rapid switches ok", False, repr(e))

print(f"\nRESULT: {PASS} passed, {FAIL} failed")
print("ALL OK" if FAIL == 0 else "SOME FAILED")
sys.exit(1 if FAIL else 0)
