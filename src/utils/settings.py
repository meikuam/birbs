import os
from dotenv import load_dotenv

from src.utils.common import project_root

load_dotenv(project_root() / ".env")

postgres = {
    "host": os.environ.get("POSTGRES_HOST"),
    "port": os.environ.get("POSTGRES_PORT"),
    "user": os.environ.get("POSTGRES_USER"),
    "password": os.environ.get("POSTGRES_PASSWORD"),
}

telegram = {
    "token": os.environ.get("API_TELEGRAM_TOKEN")
}

fastapi = {
    "admin_email": os.environ.get("API_ADMIN_EMAIL", "admin@admin.com"),
    "admin_password": os.environ.get("API_ADMIN_PASSWORD", "adminpassword1"),
    "secret": os.environ.get("API_SECRET", "SECRET"),
    "token_lifetime": 60*60*24*30  # 30 days lifetime
}

yandex = {
    "address": os.environ.get("YANDEX_MAIL_ADDRESS", "admin@yandex.ru"),
    "password": os.environ.get("YANDEX_MAIL_APP_PASSWORD", ""),
}

# История автоматики (src/birbs_app.py): папка и ретеншн.
# Папка: <dir>/images/*.jpg + <dir>/history.log
history = {
    "dir": os.environ.get("BIRBS_HISTORY_DIR") or str(project_root() / "history"),
    "max_images": int(os.environ.get("BIRBS_HISTORY_MAX_IMAGES", "200")),
    "max_log_lines": int(os.environ.get("BIRBS_HISTORY_MAX_LOG_LINES", "2000")),
}

# Почта (src/mail/queue.py): сообщения копим в очереди и отправляем пачкой,
# когда наступит одно из:
#   * в очереди >= N сообщений (queue_max_messages);
#   * первому сообщению в очереди исполнилось >= T секунд (queue_max_age_seconds).
mail = {
    "queue_max_messages": int(os.environ.get("BIRBS_MAIL_QUEUE_MAX", "20")),
    "queue_max_age_seconds": int(os.environ.get("BIRBS_MAIL_QUEUE_MAX_AGE", "300")),
    "queue_check_interval": float(os.environ.get("BIRBS_MAIL_QUEUE_CHECK_INTERVAL", "5")),
}

# Прослушивание микрофона (src/birbs_app.py, GET /api/audio/listen):
# arecord (alsa-utils) стримит PCM S16_LE в браузер ("слушать/не слушать"
# на странице ручного управления). device — ALSA-устройство:
# "default" (обычно хватает) или конкретное из `arecord -l`,
# например "hw:0,0" / "plughw:1,0".
audio = {
    "device": os.environ.get("BIRBS_AUDIO_DEVICE", "default"),
    "rate": int(os.environ.get("BIRBS_AUDIO_RATE", "44100")),
    "channels": int(os.environ.get("BIRBS_AUDIO_CHANNELS", "1")),
}

# "Дополнительная камера" (src/birbs_app.py): reverse-прокси
# /extra-camera[/...] -> target[/...] (только для залогиненных).
proxy = {
    "target": os.environ.get("BIRBS_PROXY_TARGET", "http://192.168.0.140"),
    "timeout": float(os.environ.get("BIRBS_PROXY_TIMEOUT", "30")),
}

# Конфиг приложения (src/birbs_app.py): файл с параметрами автоматики и камер.
config = {
    "file": os.environ.get("BIRBS_CONFIG_FILE") or str(project_root() / "config.json"),
}

# Веб-морда (src/birbs_app.py): логин/пароль и автобан.
# ВАЖНО для внешней сети: задай BIRBS_WEB_USER / BIRBS_WEB_PASS в .env.
web = {
    "username": os.environ.get("BIRBS_WEB_USER") or os.environ.get("API_ADMIN_USER") or "admin",
    "password": os.environ.get("BIRBS_WEB_PASS") or os.environ.get("API_ADMIN_PASSWORD") or "admin",
    "using_default_password": not (os.environ.get("BIRBS_WEB_PASS") or os.environ.get("API_ADMIN_PASSWORD")),
    # автобан: сколько неудач (логинов / странных запросов) за window => бан ip на ban_duration
    "autoban_max_attempts": int(os.environ.get("BIRBS_WEB_MAX_ATTEMPTS", "5")),
    "autoban_window": int(os.environ.get("BIRBS_WEB_WINDOW", "300")),
    "autoban_duration": int(os.environ.get("BIRBS_WEB_BAN_DURATION", "600")),
    "session_ttl": int(os.environ.get("BIRBS_WEB_SESSION_TTL", "86400")),
    "port": int(os.environ.get("BIRBS_WEB_PORT", "9002")),
}
