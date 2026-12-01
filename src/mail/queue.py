"""Очередь почтовых сообщений: копим и отправляем пачкой (одним письмом).

Пачка уходит, когда наступит одно из:
    * в очереди накопилось >= N сообщений  (BIRBS_MAIL_QUEUE_MAX, дефолт 20);
    * первому сообщению в очереди исполнилось >= T секунд —
      разница между первым сообщением и текущим временем
      (BIRBS_MAIL_QUEUE_MAX_AGE, дефолт 300 сек).

В памяти — только ссылки: текст + имя файла изображения в папке истории
(BIRBS_HISTORY_DIR/images). Байты картинок не держим — подгружаются с диска
при отправке (send_batch в src/mail/ya.py).

При сбое SMTP пачка не уходит, но данные не теряются: изображение и строка
сообщения уже записаны в историю (папка + history.log) — не уходит только почта.

Потокобезопасно: enqueue() — из потока автоматики, flush() — из веб-потока,
фоновый поток — по таймеру.
"""
from __future__ import annotations

import atexit
import logging
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional

from src.time.time import local_now
from src.utils import settings

logger = logging.getLogger(__name__)


@dataclass
class MailItem:
    """Сообщение в очереди: текст + ссылка на изображение (не байты)."""
    text: Optional[str] = None
    image_name: Optional[str] = None  # имя файла в папке истории
    created: datetime = field(default_factory=local_now)
    image_path: Optional[str] = None  # абсолютный путь — заполняется перед отправкой


class MailQueue:
    def __init__(
        self,
        images_dir,
        max_messages: int = 20,
        max_age_seconds: float = 300,
        check_interval: float = 5.0,
        sender: Optional[Callable[[List[MailItem]], None]] = None,
    ):
        self.images_dir = Path(images_dir)
        self.max_messages = max(1, int(max_messages))
        self.max_age = timedelta(seconds=max(1.0, float(max_age_seconds)))
        self.check_interval = max(0.2, float(check_interval))
        self.sender = sender  # callable(items) -> None; None = ya.send_batch
        self._items: "deque[MailItem]" = deque()
        self._cond = threading.Condition()
        self._thread: Optional[threading.Thread] = None
        self._stopped = False

    # --- публичное API ---
    def enqueue(self, text: Optional[str] = None, image_name: Optional[str] = None) -> int:
        """Положить сообщение в очередь (ссылка на файл, не байты).

        Возвращает текущий размер очереди.
        """
        with self._cond:
            self._items.append(MailItem(text=text, image_name=image_name))
            self._ensure_thread_locked()
            self._cond.notify_all()
            return len(self._items)

    def flush(self) -> int:
        """Отправить всё, что накопилось, синхронно (сразу, не дожидаясь лимитов).

        Возвращает число отправленных сообщений.
        """
        with self._cond:
            batch = list(self._items)
            self._items.clear()
        if batch:
            self._send_batch(batch)
        return len(batch)

    def pending(self) -> int:
        with self._cond:
            return len(self._items)

    def snapshot(self) -> list:
        """Снимок очереди в JSON-совместимом виде (для страницы /mail)."""
        with self._cond:
            return [
                {
                    "text": it.text,
                    "image_name": it.image_name,
                    "created": it.created.strftime("%Y-%m-%d %H:%M:%S"),
                }
                for it in self._items
            ]

    def stop(self) -> None:
        """Остановить фоновый поток (навсегда). Остаток можно отправить flush()."""
        with self._cond:
            self._stopped = True
            self._cond.notify_all()

    # --- внутренности ---
    def _ensure_thread_locked(self) -> None:
        if self._stopped:
            return
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="mail-queue-flush", daemon=True)
            self._thread.start()

    def _should_flush_locked(self) -> bool:
        if not self._items:
            return False
        if len(self._items) >= self.max_messages:
            return True
        # возраст первого сообщения: now - created >= max_age
        return self._items[0].created + self.max_age <= local_now()

    def _wait_timeout_locked(self) -> float:
        if not self._items:
            return 30.0  # пусто: дремать, enqueue()/stop() разбудят
        due = (self._items[0].created + self.max_age - local_now()).total_seconds()
        # не спим дольше, чем до срока; check_interval — страховка от дрейфа часов
        return max(0.0, min(due, self.check_interval))

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._stopped and not self._should_flush_locked():
                    self._cond.wait(timeout=self._wait_timeout_locked())
                if self._stopped:
                    return
                batch = list(self._items)
                self._items.clear()
            self._send_batch(batch)

    def _send_batch(self, batch: List[MailItem]) -> None:
        # ссылки на файлы -> абсолютные пути (отправщик подгрузит с диска)
        for it in batch:
            if it.image_name:
                it.image_path = str(self.images_dir / it.image_name)
        if self.sender is not None:
            fn = self.sender
        else:
            from src.mail.ya import send_batch as fn  # дефолтный отправщик
        try:
            fn(batch)
        except Exception as e:
            logger.error(f"mail queue: отправка пачки не удалась ({len(batch)} шт.): {e}")


# Одна очередь на процесс. Папка картинок — та же, что у истории автоматики.
mail_queue = MailQueue(
    images_dir=Path(settings.history["dir"]) / "images",
    max_messages=settings.mail["queue_max_messages"],
    max_age_seconds=settings.mail["queue_max_age_seconds"],
    check_interval=settings.mail["queue_check_interval"],
)

# Чистый выход процесса (Ctrl+C / exit) — дошликуем накопившееся.
atexit.register(mail_queue.flush)
