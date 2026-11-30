from __future__ import annotations
import cv2
from typing import Literal

from src.utils.common import Singleton
from src.camera.container import CameraStreamsContianer
from src.telegram.bot import log_image, log_message
import logging


class CameraTelegramLogging(metaclass=Singleton):

    def __init__(self, camera_container: CameraStreamsContianer):
        self.camera_container = camera_container
        self.device_mapping = {
            "pop": {
                "feeder": 2,
                "drinker": 8 # drinker 0
            },
            "pek": {
                "feeder": 4,
                "drinker": 6  # drinker 1
            }
        }

    def get_frame_from_stream(
        self,
        birb_id: Literal["pek", "pop"],
        device_type: Literal["feeder", "drinker"]
    ):
        device_id = self.device_mapping[birb_id][device_type]
        stream_select_state = self.camera_container.select_stream(device_id)
        if stream_select_state:
            try:
                return next(self.camera_container.stream_frame(encode=False))
            except Exception as e:
                # камера мертва / не успела отдать кадр — не роняем автоматику,
                # log_stream_frame() уйдёт на текстовое сообщение
                logging.error(f"{birb_id} {device_type}: get_frame_from_stream error: {e}")
                return None
        else:
            return None

    async def log_stream_frame(
        self,
        birb_id: Literal["pek", "pop"],
        device_type: Literal["feeder", "drinker"],
        alt_text: str = None
    ):
        frame = self.get_frame_from_stream(birb_id=birb_id, device_type=device_type)
        if frame is not None:
            frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            await log_image(frame, caption=alt_text)
        else:
            if alt_text:
                await log_message(message=f"{birb_id}, {device_type}: {alt_text}")

    async def log_message(self, text: str = None):
        await log_message(text)
