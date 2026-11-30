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
