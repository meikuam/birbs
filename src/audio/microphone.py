"""Запись микрофона (OrangePi) в живой PCM-поток для браузера.

Без сторонних Python-пакетов: `arecord` (alsa-utils) как subprocess,
stdout — непрерывный PCM S16_LE (rate/channels настраиваются в
settings.audio). Только stdlib (subprocess, shutil, time) — как и остальная
веб-морда.

Один экземпляр AudioCapture = один живой arecord (один запрос
GET /api/audio/listen). Клиент (браузер) закрывает соединение ->
stop() -> arecord убивается.
"""
import logging
import shutil
import subprocess
import time

logger = logging.getLogger(name=__name__)


class AudioCaptureError(RuntimeError):
    """Не удалось начать запись (нет arecord, занято устройство и т.п.)."""


class AudioCapture:
    def __init__(self, device: str = "default", rate: int = 44100, channels: int = 1):
        self.device = device
        self.rate = rate
        self.channels = channels
        self._proc: subprocess.Popen | None = None
        # сколько ждать, пока arecord откроет устройство. Занятое/
        # несуществующее устройство arecord отклоняет сразу (exit != 0),
        # живое — просто держится. Класс-атрибут, чтобы тесты могли
        # сократить без monkeypatch констант.
        self.START_GRACE_SECONDS = 3.0

    def _command(self) -> list:
        return [
            "arecord", "-q",
            "-D", str(self.device),
            "-f", "S16_LE",
            "-r", str(self.rate),
            "-c", str(self.channels),
            "-t", "raw",
        ]

    def start(self) -> None:
        """Запускает arecord. Бросает AudioCaptureError, если устройство
        не открылось (занято/нет) или arecord отсутствует."""
        if self._proc is not None:
            return
        if shutil.which("arecord") is None:
            raise AudioCaptureError(
                "arecord не найден — установите alsa-utils: sudo apt install alsa-utils"
            )
        try:
            self._proc = subprocess.Popen(
                self._command(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as e:
            raise AudioCaptureError(f"не удалось запустить arecord: {e}")
        deadline = time.monotonic() + self.START_GRACE_SECONDS
        while time.monotonic() < deadline:
            code = self._proc.poll()
            if code is not None:
                err = ""
                try:
                    err = self._proc.stderr.read().decode("utf-8", "replace").strip()
                except Exception:
                    pass
                reason = err[:300] or f"exit code {code}"
                raise AudioCaptureError(
                    f"arecord не открыл устройство {self.device}: {reason}"
                )
            time.sleep(0.05)
        logger.info(
            f"audio capture started: device={self.device} "
            f"rate={self.rate} ch={self.channels} pid={self._proc.pid}"
        )

    def chunks(self, size: int = 4096):
        """Генератор чанков PCM из stdout. Завершается, когда процесс умер
        или stdout закрыт."""
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        while True:
            data = proc.stdout.read(size)
            if not data:
                break
            yield data

    def stop(self) -> None:
        """Останавливает запись. Идемпотентен."""
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
        except Exception:
            pass
        for pipe in (proc.stdout, proc.stderr):
            try:
                if pipe:
                    pipe.close()
            except Exception:
                pass
        logger.info("audio capture stopped")
