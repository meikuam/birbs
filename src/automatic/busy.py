"""Поточно-безопасный флаг "устройство занято" по birb.

Используется, чтобы ручное управление (веб) и автоматика не крутили
один и тот же серво/кран одновременно. Простой bool + lock — работает
и на CircuitPython (без lock.locked()).
"""
import threading

_state_lock = threading.Lock()
_busy = {}


def try_acquire(birb_id: str) -> bool:
    """Взять устройство. Вернёт False, если оно уже занято."""
    with _state_lock:
        if _busy.get(birb_id):
            return False
        _busy[birb_id] = True
        return True


def release(birb_id: str) -> None:
    with _state_lock:
        _busy[birb_id] = False


def is_busy(birb_id: str) -> bool:
    with _state_lock:
        return bool(_busy.get(birb_id))
