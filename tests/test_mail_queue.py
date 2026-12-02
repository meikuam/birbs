"""Очередь почты (src/mail/queue.py) + ya.send_batch.

Проверяет:
  * ниже лимита — не отправляется;
  * накопилось >= max_messages — пачка уходит;
  * первому сообщению исполнилось >= max_age — пачка уходит;
  * image_name -> image_path (файл существует на диске);
  * flush() — синхронная отправка;
  * потокобезопасность (много потоков, ничего не теряется/не дублируется);
  * stop() — фоновая отправка останавливается, ручная flush() работает;
  * сбой отправщика — очередь живёт дальше, без падений;
  * ya.send_batch — ОДНО письмо: одна SMTP-сессия, текст-строки,
    вложения только с существующих файлов.
"""
import os

# Корень проекта — относительно файла (tests/ в проектной папке)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["BIRBS_HISTORY_DIR"] = os.path.join(ROOT, "tests", "_work", "mail_queue_test_history")

import sys
import time
import threading
import tempfile
import pathlib

sys.path.insert(0, ROOT)

from src.mail.queue import MailQueue, MailItem  # noqa: E402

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


class FakeSender:
    def __init__(self, delay=0.0):
        self.batches = []
        self.lock = threading.Lock()
        self.delay = delay
        self.raise_on = None
    def __call__(self, items):
        if self.delay:
            time.sleep(self.delay)
        if self.raise_on:
            raise RuntimeError(self.raise_on)
        with self.lock:
            self.batches.append(list(items))
    def total(self):
        with self.lock:
            return sum(len(b) for b in self.batches)
    def all_items(self):
        with self.lock:
            return [it for b in self.batches for it in b]


def wait_for(fn, timeout=5.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return True
        time.sleep(interval)
    return fn()


tmp = tempfile.mkdtemp(prefix="mailq_")

# --- 1. ниже лимита — не отправляется ---
fs = FakeSender()
q = MailQueue(images_dir=tmp, max_messages=3, max_age_seconds=60, check_interval=0.5, sender=fs)
q.enqueue(text="a")
q.enqueue(text="b")
check("pending == 2", q.pending() == 2, str(q.pending()))
time.sleep(0.8)  # дай фоновому потоку несколько циклов
check("no batch below max", fs.total() == 0, str(fs.batches))

# --- 2. накопилось >= max -> пачка ---
q.enqueue(text="c")
check("flushed at max", wait_for(lambda: fs.total() == 3), f"total={fs.total()}")
batch = fs.batches[0]
check("batch order preserved", [it.text for it in batch] == ["a", "b", "c"],
      str([it.text for it in batch]))
check("pending after flush", q.pending() == 0, str(q.pending()))
q.stop()

# --- 3. возраст первого сообщения >= max_age -> пачка ---
fs2 = FakeSender()
q2 = MailQueue(images_dir=tmp, max_messages=100, max_age_seconds=1, check_interval=0.2, sender=fs2)
q2.enqueue(text="x1")
q2.enqueue(text="x2")
check("flushed by age", wait_for(lambda: fs2.total() == 2, timeout=5.0), f"total={fs2.total()}")
check("age batch content", [it.text for it in fs2.batches[0]] == ["x1", "x2"], str(fs2.batches))
q2.stop()

# --- 4. изображение: image_name -> image_path, файл существует ---
fs3 = FakeSender()
q3 = MailQueue(images_dir=tmp, max_messages=100, max_age_seconds=60, check_interval=0.5, sender=fs3)
img_file = pathlib.Path(tmp) / "20260101-000000-000000_test.jpg"
img_file.write_bytes(b"\xff\xd8fakejpg")
q3.enqueue(text="with image", image_name=img_file.name)
q3.enqueue(text="no image")
sent = q3.flush()
check("flush() sent 2", sent == 2, str(sent))
items = fs3.batches[0]
check("image_path resolved", items[0].image_path == str(img_file), str(items[0].image_path))
check("no-image item has no path", items[1].image_path is None)
check("image file exists", pathlib.Path(items[0].image_path).is_file())
q3.stop()

# --- 5. потокобезопасность: 8 потоков × 30 сообщений ---
fs4 = FakeSender(delay=0.01)
N_THREADS, PER = 8, 30
q4 = MailQueue(images_dir=tmp, max_messages=10, max_age_seconds=60, check_interval=0.5, sender=fs4)
def worker(n):
    for i in range(PER):
        q4.enqueue(text=f"t{n}-{i}")
threads = [threading.Thread(target=worker, args=(n,)) for n in range(N_THREADS)]
for t in threads:
    t.start()
for t in threads:
    t.join()
expected = N_THREADS * PER
check("no loss under concurrency", wait_for(lambda: fs4.total() == expected, timeout=10.0),
      f"sent={fs4.total()} expected={expected}")
got = sorted(it.text for it in fs4.all_items())
want = sorted(f"t{n}-{i}" for n in range(N_THREADS) for i in range(PER))
check("no dup/drop", got == want, f"diff={set(want) ^ set(got)}")
q4.stop()
check("pending 0 at end", q4.pending() == 0, str(q4.pending()))

# --- 6. stop() -> фоновая отправка больше не работает, ручная flush() да ---
fs5 = FakeSender()
q5 = MailQueue(images_dir=tmp, max_messages=1, max_age_seconds=60, check_interval=0.5, sender=fs5)
q5.stop()
q5.enqueue(text="after stop")
time.sleep(0.6)
check("no background send after stop", fs5.total() == 0, str(fs5.batches))
check("item still pending", q5.pending() == 1, str(q5.pending()))
q5.flush()
check("manual flush after stop", fs5.total() == 1, str(fs5.batches))

# --- 7. сбой отправщика: пачка не ушла, очередь живёт дальше ---
fs6 = FakeSender()
fs6.raise_on = "smtp down"
q6 = MailQueue(images_dir=tmp, max_messages=1, max_age_seconds=60, check_interval=0.5, sender=fs6)
q6.enqueue(text="will fail")
check("failed batch consumed", wait_for(lambda: q6.pending() == 0, timeout=5.0), str(q6.pending()))
fs6.raise_on = None
q6.enqueue(text="next one")
check("queue alive after failure", wait_for(lambda: fs6.total() == 1, timeout=5.0),
      f"total={fs6.total()} pending={q6.pending()}")
check("next item delivered", fs6.batches and fs6.batches[-1][0].text == "next one", str(fs6.batches))
q6.stop()

# --- 8. ya.send_batch: одно письмо, вложения с диска ---
import src.mail.ya as ya  # noqa: E402

sent_msgs = []
class FakeSMTP:
    def __init__(self, *a, **k):
        pass
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def login(self, user, pwd):
        sent_msgs.append(("login", user, pwd))
    def send_message(self, msg):
        sent_msgs.append(("send", msg))

orig = ya.smtplib.SMTP_SSL
ya.smtplib.SMTP_SSL = lambda *a, **k: FakeSMTP()
try:
    items = [
        MailItem(text="line 1", image_path=str(img_file)),
        MailItem(text="line 2", image_path=str(pathlib.Path(tmp) / "missing.jpg")),  # файла нет
        MailItem(text="line 3"),
    ]
    ya.send_batch(items)
finally:
    ya.smtplib.SMTP_SSL = orig

check("one login", sum(1 for e in sent_msgs if e[0] == "login") == 1, str(sent_msgs))
check("one send", sum(1 for e in sent_msgs if e[0] == "send") == 1, str(sent_msgs))
msg = [e for e in sent_msgs if e[0] == "send"][0][1]
check("from/to set", msg["From"] == msg["To"] and bool(msg["From"]), f"{msg['From']} -> {msg['To']}")
body = msg.get_body().get_content()
check("body has all lines", body and all(s in body for s in ("line 1", "line 2", "line 3")), str(body))
check("subject has count", "3 шт." in msg["Subject"], msg["Subject"])
parts = [p for p in msg.walk() if p.get_content_type() == "image/jpeg"]
check("1 jpeg attachment (missing file skipped)", len(parts) == 1, str(len(parts)))
check("attachment filename", parts and parts[0].get_filename() == img_file.name,
      str(parts and parts[0].get_filename()))
check("attachment payload", parts and parts[0].get_payload(decode=True) == b"\xff\xd8fakejpg")

# пустая пачка — SMTP не трогаем
sent_msgs.clear()
ya.smtplib.SMTP_SSL = lambda *a, **k: FakeSMTP()
try:
    ya.send_batch([])
finally:
    ya.smtplib.SMTP_SSL = orig
check("empty batch -> no smtp", len(sent_msgs) == 0, str(sent_msgs))

print(f"\nRESULT: {PASS} passed, {FAIL} failed")
print("ALL OK" if FAIL == 0 else "SOME FAILED")
sys.exit(1 if FAIL else 0)
