from __future__ import annotations
import cv2
from typing import Literal

from src.utils.common import Singleton
from src.camera.container import CameraStreamsContianer
from src.mail.ya import send_message
import logging
from src.camera.common import ReadFrameException


class CameraMailLogging(metaclass=Singleton):

    def __init__(self, camera_container: CameraStreamsContianer, device_mapping: dict, history=None):
        self.camera_container = camera_container
        self.device_mapping = device_mapping
        self.history = history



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
        note = alt_text or "frame"
        if frame is not None:
            frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            send_message(image_array=frame, message=alt_text)
        else:
            note = f"{note} (no image)"
            if alt_text:
                send_message(message=f"{birb_id}, {device_type}: {alt_text}")
        # история (папка + лог) независимо от того, ушла ли почта
        if self.history is not None:
            self.history.log(f"{birb_id} {device_type}: {note}")
            if frame is not None:
                self.history.save_image(frame, f"{birb_id}-{device_type}")

    async def log_message(self, text: str = None):
        send_message(message=text)
        if self.history is not None and text:
            self.history.log(text)
