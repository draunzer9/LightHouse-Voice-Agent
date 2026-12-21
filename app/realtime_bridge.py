import asyncio
import json
import logging
import ssl
from typing import Optional
import certifi
from fastapi import WebSocket, WebSocketDisconnect
import websockets

from app.config import settings
from app.prompts import REALTIME_TOOLS, build_system_prompt
from app.tools import ToolDispatcher

logger = logging.getLogger(__name__)
_SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())


class RealtimeBridge:
    """Bidirectional WebSocket bridge between Twilio Media Streams and OpenAI Realtime API."""

    def __init__(
        self,
        twilio_ws: WebSocket,
        call_sid: str,
        phone_number: str,
        dispatcher: ToolDispatcher,
        hotel_name: Optional[str] = None,
        contact_name: Optional[str] = None,
    ) -> None:
        self.twilio_ws = twilio_ws
        self.call_sid = call_sid
        self.phone_number = phone_number
        self.dispatcher = dispatcher
        self.hotel_name = hotel_name
        self.contact_name = contact_name
        self.stream_sid: Optional[str] = None
        self._should_close = False

    async def run(self) -> None:
        await self.twilio_ws.accept()
        openai_url = (
            f"wss://api.openai.com/v1/realtime?model={settings.openai_realtime_model}"
        )
        headers = {
            "Authorization": f"Bearer {settings.openai_api_key}",
            "OpenAI-Beta": "realtime=v1",
        }

        async with websockets.connect(openai_url, additional_headers=headers, ssl=_SSL_CONTEXT) as openai_ws:
            await self._initialize_openai_session(openai_ws)

            twilio_task = asyncio.create_task(self._forward_twilio_to_openai(openai_ws))
            openai_task = asyncio.create_task(self._forward_openai_to_twilio(openai_ws))

            done, pending = await asyncio.wait(
                [twilio_task, openai_task],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    logger.exception("Bridge task failed", exc_info=exc)

    async def _initialize_openai_session(self, openai_ws) -> None:
        session_update = {
            "type": "session.update",
            "session": {
                "turn_detection": {"type": "server_vad"},
                "input_audio_format": "g711_ulaw",
                "output_audio_format": "g711_ulaw",
                "voice": settings.openai_voice,
                "instructions": build_system_prompt(
                    agent_name=settings.agent_name,
                    hotel_name=self.hotel_name,
                    contact_name=self.contact_name,
                ),
                "modalities": ["text", "audio"],
                "temperature": 0.6,
                "tools": REALTIME_TOOLS,
                "tool_choice": "auto",
            },
        }
        await openai_ws.send(json.dumps(session_update))

    async def _forward_twilio_to_openai(self, openai_ws) -> None:
        try:
            while not self._should_close:
                raw_msg = await self.twilio_ws.receive_text()
                data = json.loads(raw_msg)
                event_type = data.get("event")

                if event_type == "start":
                    self.stream_sid = data.get("start", {}).get("streamSid")
                    logger.info("Twilio stream started: %s", self.stream_sid)
                    await openai_ws.send(json.dumps({"type": "response.create"}))
                elif event_type == "media":
                    payload = data.get("media", {}).get("payload")
                    if payload:
                        await openai_ws.send(
                            json.dumps(
                                {
                                    "type": "input_audio_buffer.append",
                                    "audio": payload,
                                }
                            )
                        )
                elif event_type == "stop":
                    logger.info("Twilio stream stopped: %s", self.stream_sid)
                    break
        except WebSocketDisconnect:
            logger.info("Twilio WebSocket disconnected for call %s", self.call_sid)

    async def _forward_openai_to_twilio(self, openai_ws) -> None:
        async for raw_msg in openai_ws:
            event = json.loads(raw_msg)
            event_type = event.get("type")

            if event_type == "response.audio.delta" and self.stream_sid:
                delta = event.get("delta")
                if delta:
                    await self.twilio_ws.send_json(
                        {
                            "event": "media",
                            "streamSid": self.stream_sid,
                            "media": {"payload": delta},
                        }
                    )
            elif event_type == "input_audio_buffer.speech_started" and self.stream_sid:
                await self.twilio_ws.send_json(
                    {"event": "clear", "streamSid": self.stream_sid}
                )
            elif event_type == "response.function_call_arguments.done":
                await self._handle_tool_call(openai_ws, event)

    async def _handle_tool_call(self, openai_ws, event: dict) -> None:
        tool_name = event.get("name", "")
        call_id = event.get("call_id", "")
        arguments = event.get("arguments", "{}")

        result = self.dispatcher.execute(
            call_sid=self.call_sid,
            phone_number=self.phone_number,
            tool_name=tool_name,
            arguments_json=arguments,
        )

        await openai_ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": result,
                    },
                }
            )
        )
        await openai_ws.send(json.dumps({"type": "response.create"}))

        if tool_name == "end_call":
            await asyncio.sleep(2.0)
            self._should_close = True
            await self.twilio_ws.close()
