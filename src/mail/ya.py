import io
import logging
import smtplib
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
import numpy as np
from PIL import Image


logger = logging.getLogger(name=__name__)
from src.utils import settings

# Настройки Яндекс.Почты
SMTP_SERVER = "smtp.yandex.ru"
SMTP_PORT = 465
EMAIL_ADDRESS = settings.yandex["address"]
APP_PASSWORD = settings.yandex["password"]


def send_message(image_array: np.ndarray = None, caption: str = "Снимок с Orange Pi", message: str = None) -> None:

    try:
        message_text = ""
        if image_array is not None:
            buffered = io.BytesIO()
            img = Image.fromarray(image_array)
            img.save(buffered, format="PNG")
            img_bytes = buffered.getvalue()

            timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            message_text += f"\nИзображение сформировано: {timestamp}"

        message_text += f"\n {message}"

        msg = EmailMessage()
        msg["Subject"] = f"{caption} ({timestamp})"
        msg["From"] = EMAIL_ADDRESS
        msg["To"] = EMAIL_ADDRESS
        msg.set_content(message_text)

        if image_array is not None:
            msg.add_attachment(
                img_bytes,
                maintype="image",
                subtype="png",
                filename=f"image_{timestamp}.png",
            )

        with smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, timeout=30) as smtp:
            smtp.login(EMAIL_ADDRESS, APP_PASSWORD)
            smtp.send_message(msg)
        
    except Exception as e:
        logger.error(f"Error log_message: {message} {e}")


def send_batch(items: list) -> None:
    """Отправить накопленные сообщения ОДНИМ письмом (одна SMTP-сессия).

    items — список MailItem (src/mail/queue.py):
      * в теле письма — строки текста с таймстампами;
      * во вложениях — изображения (по it.image_path, если файл есть на диске;
        файла нет — строка остаётся, вложение пропускается).
    """
    if not items:
        return

    first = items[0].created
    last = items[-1].created
    subject = (
        f"Снимки с Orange Pi — {len(items)} шт. "
        f"({first:%Y-%m-%d %H:%M}–{last:%Y-%m-%d %H:%M})"
    )
    body_lines = [f"[{it.created:%Y-%m-%d %H:%M:%S}] {it.text or ''}" for it in items]

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = EMAIL_ADDRESS
    msg["To"] = EMAIL_ADDRESS
    msg.set_content("\n".join(body_lines) or "(без текста)")

    attached = 0
    for it in items:
        if not it.image_path:
            continue
        try:
            p = Path(it.image_path)
            data = p.read_bytes()
        except OSError as e:
            logger.error(f"mail batch: не удалось прочитать вложение {it.image_path}: {e}")
            continue
        msg.add_attachment(
            data,
            maintype="image",
            subtype="jpeg",
            filename=p.name,
        )
        attached += 1

    with smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, timeout=30) as smtp:
        smtp.login(EMAIL_ADDRESS, APP_PASSWORD)
        smtp.send_message(msg)
    logger.info(f"mail batch sent: {len(items)} сообщений, {attached} вложений")
