"""История автоматики: изображения с временными метками + текстовый лог событий.

Папка (по умолчанию <root>/history, переопределяется BIRBS_HISTORY_DIR):
    images/        JPEG, имя файла <таймстемп>_<label>.jpg
    history.log    текстовый лог, одна строка на событие

Ретеншн:
    * не больше N изображений (BIRBS_HISTORY_MAX_IMAGES, дефолт 200) —
      старые удаляются;
    * не больше N строк лога (BIRBS_HISTORY_MAX_LOG_LINES, дефолт 2000) —
      самые старые строки обрезаются.

Потокобезопасно: пишет поток автоматики, читает потоки веб-сервера.
"""
from __future__ import annotations
import re
import threading
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from src.time.time import local_now


def fmt_ts(ts_raw: str) -> str:
    """20261130-123456-789012 -> 2026-11-30 12:34:56 (мусор возвращаем как есть)."""
    try:
        date, rest = ts_raw.split("-", 1)
        hms = rest.split("-", 1)[0]
        return f"{date[:4]}-{date[4:6]}-{date[6:8]} {hms[:2]}:{hms[2:4]}:{hms[4:6]}"
    except Exception:
        return ts_raw


class History:
    def __init__(self, base_dir, max_images: int = 200, max_log_lines: int = 2000):
        self.base_dir = Path(base_dir)
        self.images_dir = self.base_dir / "images"
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.log_file = self.base_dir / "history.log"
        self.max_images = max(1, int(max_images))
        self.max_log_lines = max(10, int(max_log_lines))
        self._lock = threading.Lock()

    # --- запись ---
    def log(self, text: str) -> None:
        """Добавить строку в текстовый лог (с таймстампом) и обрезать по ретеншну."""
        line = f"[{local_now().strftime('%Y-%m-%d %H:%M:%S')}] {text}\n"
        with self._lock:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(line)
            self._prune_log()

    def save_image(self, image: np.ndarray, label: str = "frame") -> Optional[str]:
        """Сохранить JPEG с таймстампом в имени.

        Возвращает имя файла (для /history/image/<name>) или None при ошибке.
        """
        if image is None:
            return None
        safe = re.sub(r"[^A-Za-z0-9_-]+", "_", str(label)).strip("_")[:40] or "frame"
        ts = local_now().strftime("%Y%m%d-%H%M%S-%f")
        name = f"{ts}_{safe}.jpg"
        with self._lock:
            ok, buf = cv2.imencode(".jpg", image)
            if not ok:
                return None
            (self.images_dir / name).write_bytes(buf.tobytes())
            self._prune_images()
        return name

    # --- ретеншн (вызывать только под self._lock) ---
    def _prune_images(self) -> None:
        try:
            # имя = таймстемп в начале -> по имени сортируется по времени
            files = sorted(self.images_dir.glob("*.jpg"))
        except OSError:
            return
        excess = len(files) - self.max_images
        for p in files[: max(0, excess)]:
            try:
                p.unlink()
            except OSError:
                pass

    def _prune_log(self) -> None:
        try:
            with open(self.log_file, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except FileNotFoundError:
            return
        if len(lines) > self.max_log_lines:
            with open(self.log_file, "w", encoding="utf-8") as f:
                f.writelines(lines[-self.max_log_lines:])

    # --- чтение (веб-страница) ---
    def list_images(self, limit: int = 200) -> list:
        """Свежие сначала: [{name, ts, label, size}]"""
        try:
            files = sorted(self.images_dir.glob("*.jpg"), reverse=True)
        except OSError:
            return []
        out = []
        for p in files[: max(1, int(limit))]:
            stem = p.name[:-4] if p.name.endswith(".jpg") else p.stem
            ts_raw, _, label = stem.partition("_")
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            out.append({
                "name": p.name,
                "ts": fmt_ts(ts_raw),
                "label": label or None,
                "size": size,
            })
        return out

    def tail_log(self, n: int = 500) -> list:
        """Последние n строк лога (старые -> новые)."""
        try:
            with open(self.log_file, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except FileNotFoundError:
            return []
        n = max(1, int(n))
        return [l.rstrip("\n") for l in lines[-n:]]
