"""Сохранение/загрузка конфигурации приложения (автоматика + камеры) в файл.

JSON-файл (по умолчанию <root>/config.json, переопределяется BIRBS_CONFIG_FILE):
    {
      "auto":    { "pek_drinker": {...}, "pop_drinker": {...},
                   "pek_feeder":  {...}, "pop_feeder":  {...} },   # формат auto_payload()
      "cameras": { "pek_feeder": 4, "pek_drinker": 6,
                   "pop_feeder": 2, "pop_drinker": 8 }            # device -> /dev/videoN
    }

Атомарная запись: сначала в .tmp рядом, потом os.replace — так обрыв питания
на OrangePi не оставит наполовину записанный файл.
"""
from __future__ import annotations
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Optional

logger = logging.getLogger(name=__name__)


def save_config(path, auto: dict, cameras: dict) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "auto": auto or {},
        "cameras": cameras or {},
    }
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    logger.info(f"config saved: {path}")
    return path


def load_config(path) -> Optional[dict]:
    """Прочитать конфиг. Файла нет / битый JSON / чужая структура -> None
    (вызывающий код тогда использует дефолты)."""
    path = Path(path)
    if not path.is_file():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        logger.error(f"config load failed ({path}): {e} — will use defaults")
        return None
    if not isinstance(data, dict):
        logger.error(f"config {path}: unexpected structure — will use defaults")
        return None
    return data
