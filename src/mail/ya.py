import io
import logging
import smtplib
from datetime import datetime
from email.message import EmailMessage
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
