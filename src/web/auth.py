"""Авторизация по cookie-сессии + автобан IP.

Только stdlib (secrets, threading, time) — работает на CircuitPython.
Логика:
  * успешный логин  -> создаём сессию (token), чистим счётчик неудач;
  * неудачный логин / "странный" запрос -> +1 в скользящем окне;
  * >= max_attempts за window -> бан ip на ban_duration.
"""
import secrets
import threading
import time

DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_WINDOW = 300       # сек, скользящее окно учёта неудач
DEFAULT_BAN = 600          # сек, срок бана
DEFAULT_TTL = 86400        # сек, жизнь сессии


class AuthState:
    def __init__(
        self,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        window: int = DEFAULT_WINDOW,
        ban_duration: int = DEFAULT_BAN,
        session_ttl: int = DEFAULT_TTL,
    ):
        self.max_attempts = max_attempts
        self.window = window
        self.ban_duration = ban_duration
        self.session_ttl = session_ttl
        self._lock = threading.Lock()
        self._sessions = {}  # token -> expiry (monotonic)
        self._fails = {}     # ip  -> [monotonic ts, ...]
        self._bans = {}      # ip  -> ban expiry (monotonic)

    # --- bans / failures ---
    def is_banned(self, ip: str) -> bool:
        now = time.monotonic()
        with self._lock:
            exp = self._bans.get(ip)
            if exp is None:
                return False
            if exp < now:
                del self._bans[ip]
                return False
            return True

    def ban(self, ip: str, duration: int = None) -> None:
        duration = duration if duration is not None else self.ban_duration
        with self._lock:
            self._bans[ip] = time.monotonic() + duration

    def record_failure(self, ip: str) -> bool:
        """Неудачный логин / странный запрос. Возвращает True, если IP забанен."""
        now = time.monotonic()
        with self._lock:
            cutoff = now - self.window
            ts = [t for t in self._fails.get(ip, []) if t > cutoff]
            ts.append(now)
            if len(ts) >= self.max_attempts:
                self._bans[ip] = now + self.ban_duration
                self._fails.pop(ip, None)
                return True
            self._fails[ip] = ts
            return False

    def clear_failures(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)

    # --- sessions ---
    def create_session(self) -> str:
        token = secrets.token_hex(24)
        with self._lock:
            self._sessions[token] = time.monotonic() + self.session_ttl
        return token

    def valid_session(self, token: str) -> bool:
        if not token:
            return False
        now = time.monotonic()
        with self._lock:
            exp = self._sessions.get(token)
            if exp is None:
                return False
            if exp < now:
                del self._sessions[token]
                return False
            return True

    def delete_session(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(token, None)
