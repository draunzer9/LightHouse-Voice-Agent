import asyncio
from io import BytesIO
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from twilio.rest import Client as TwilioClient
from twilio.twiml.voice_response import Connect, Stream, VoiceResponse

from app.calendar_service import CalendarService
from app.config import settings
from app.invite_service import send_calendar_invite
from app.models import (
    CallbackRecord,
    CallRecord,
    DemoBooking,
    DncRecord,
    OutboundCallRequest,
    OutboundCallResponse,
)
from app.realtime_bridge import RealtimeBridge
from app.simulator import LocalVoiceBridge, run_text_chat_turn
from app.storage import CampaignStorage
from app.tools import ToolDispatcher


STATIC_INDEX = Path(__file__).parent / "static" / "index.html"


class SimulatorChatRequest(BaseModel):
    call_sid: str = "LOCAL-SIM"
    phone_number: str = "+15551234567"
    hotel_name: Optional[str] = None
    contact_name: Optional[str] = None
    preferred_language: Optional[str] = None
    messages: List[Dict[str, Any]] = Field(default_factory=list)


class TtsRequest(BaseModel):
    text: str
    language: str = "en-IN"


def _build_ws_url(base_url: str, path: str, query_params: Optional[Dict[str, str]] = None) -> str:
    ws_base = base_url.rstrip("/")
    if ws_base.startswith("https://"):
        ws_base = "wss://" + ws_base[len("https://") :]
    elif ws_base.startswith("http://"):
        ws_base = "ws://" + ws_base[len("http://") :]
    url = f"{ws_base}{path}"
    if query_params:
        filtered = {k: v for k, v in query_params.items() if v}
        if filtered:
            url = f"{url}?{urlencode(filtered)}"
    return url


def create_app(
    database_path: Optional[str] = None,
    twilio_client: Optional[Any] = None,
) -> FastAPI:
    app = FastAPI(title="Ysnolja cloud solution RMS Outbound AI Voice Agent", version="1.0.0")
    storage = CampaignStorage(database_path or settings.database_path)
    calendar = CalendarService(storage=storage, timezone_name=settings.sales_rep_timezone)
    dispatcher = ToolDispatcher(storage=storage, calendar=calendar)

    def _get_twilio_client() -> Any:
        if twilio_client is not None:
            return twilio_client
        if settings.twilio_account_sid and settings.twilio_api_key_sid and settings.twilio_api_key_secret:
            return TwilioClient(
                settings.twilio_api_key_sid,
                settings.twilio_api_key_secret,
                settings.twilio_account_sid,
            )
        if not settings.twilio_account_sid or not settings.twilio_auth_token:
            raise HTTPException(
                status_code=500,
                detail="Configure TWILIO_ACCOUNT_SID + TWILIO_AUTH_TOKEN (or TWILIO_API_KEY_SID + TWILIO_API_KEY_SECRET).",
            )
        return TwilioClient(settings.twilio_account_sid, settings.twilio_auth_token)

    app.state.storage = storage
    app.state.calendar = calendar
    app.state.dispatcher = dispatcher

    @app.get("/")
    def simulator_ui() -> FileResponse:
        return FileResponse(STATIC_INDEX)

    @app.post("/simulator/chat")
    async def simulator_chat(req: SimulatorChatRequest) -> Dict[str, Any]:
        storage.create_or_update_call(
            call_sid=req.call_sid,
            phone_number=req.phone_number,
            hotel_name=req.hotel_name,
            status="in-progress",
        )
        return await run_text_chat_turn(
            messages=req.messages,
            call_sid=req.call_sid,
            phone_number=req.phone_number,
            dispatcher=dispatcher,
            hotel_name=req.hotel_name,
            contact_name=req.contact_name,
            preferred_language=req.preferred_language,
        )

    @app.post("/simulator/tts")
    async def simulator_tts(req: TtsRequest) -> Response:
        text = req.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Text is required.")

        try:
            from gtts import gTTS

            def _synthesize_gtts() -> bytes:
                buf = BytesIO()
                if req.language == "hi-IN":
                    tts = gTTS(text=text, lang="hi")
                else:
                    tts = gTTS(text=text, lang="en", tld="co.in")
                tts.write_to_fp(buf)
                return buf.getvalue()

            mp3_bytes = await asyncio.to_thread(_synthesize_gtts)
            return Response(content=mp3_bytes, media_type="audio/mpeg")
        except Exception:
            pass

        say_bin = shutil.which("say")
        if say_bin:
            voice = "Lekha" if req.language == "hi-IN" else "Rishi"
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                tmp_path = tmp.name

            try:
                proc = await asyncio.create_subprocess_exec(
                    say_bin,
                    "-v",
                    voice,
                    "-o",
                    tmp_path,
                    "--data-format=LEI16@22050",
                    text,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                await proc.communicate()
                if proc.returncode == 0:
                    audio_bytes = Path(tmp_path).read_bytes()
                    return Response(content=audio_bytes, media_type="audio/wav")
            finally:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

        raise HTTPException(status_code=503, detail="TTS unavailable.")

    @app.websocket("/ws/local-voice/{call_sid}")
    async def local_voice_ws(websocket: WebSocket, call_sid: str) -> None:
        phone_number = websocket.query_params.get("phone_number", "+15551234567")
        hotel_name = websocket.query_params.get("hotel_name") or None
        contact_name = websocket.query_params.get("contact_name") or None
        storage.create_or_update_call(
            call_sid=call_sid,
            phone_number=phone_number,
            hotel_name=hotel_name,
            status="in-progress",
        )
        bridge = LocalVoiceBridge(
            browser_ws=websocket,
            call_sid=call_sid,
            phone_number=phone_number,
            dispatcher=dispatcher,
            hotel_name=hotel_name,
            contact_name=contact_name,
        )
        await bridge.run()

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "agent_name": settings.agent_name,
            "realtime_voice_enabled": bool(settings.openai_api_key),
            "llm_mode": "openai" if settings.openai_api_key else ("gemini" if settings.gemini_api_key else "offline_demo"),
        }

    @app.post("/calls/outbound", response_model=OutboundCallResponse)
    def initiate_outbound_call(req: OutboundCallRequest) -> OutboundCallResponse:
        if storage.is_dnc(req.to_number):
            raise HTTPException(
                status_code=409,
                detail=f"Number {req.to_number} is on the Do-Not-Call list.",
            )

        client = _get_twilio_client()
        base = settings.public_base_url.rstrip("/")
        query = urlencode(
            {k: v for k, v in {"hotel_name": req.hotel_name, "contact_name": req.contact_name}.items() if v}
        )
        voice_url = f"{base}/twilio/voice" + (f"?{query}" if query else "")
        status_url = f"{base}/twilio/status"

        call = client.calls.create(
            to=req.to_number,
            from_=settings.twilio_phone_number,
            url=voice_url,
            status_callback=status_url,
            status_callback_event=["initiated", "ringing", "answered", "completed"],
        )

        storage.create_or_update_call(
            call_sid=call.sid,
            phone_number=req.to_number,
            hotel_name=req.hotel_name,
            status=getattr(call, "status", "queued"),
        )
        return OutboundCallResponse(
            call_sid=call.sid,
            to_number=req.to_number,
            status=getattr(call, "status", "queued"),
        )

    @app.post("/twilio/voice")
    async def twilio_voice_webhook(request: Request) -> Response:
        form = await request.form()
        call_sid = str(form.get("CallSid", "unknown-call"))
        to_number = str(form.get("To", ""))
        hotel_name = request.query_params.get("hotel_name")
        contact_name = request.query_params.get("contact_name")

        if to_number:
            storage.create_or_update_call(
                call_sid=call_sid,
                phone_number=to_number,
                hotel_name=hotel_name,
                status="in-progress",
            )

        ws_url = _build_ws_url(
            settings.public_base_url,
            f"/ws/media-stream/{call_sid}",
            {"hotel_name": hotel_name or "", "contact_name": contact_name or ""},
        )
        twiml = VoiceResponse()
        connect = Connect()
        stream = Stream(url=ws_url)
        connect.append(stream)
        twiml.append(connect)

        return Response(content=str(twiml), media_type="application/xml")

    @app.post("/twilio/status")
    async def twilio_status_webhook(request: Request) -> Dict[str, str]:
        form = await request.form()
        call_sid = str(form.get("CallSid", ""))
        call_status = str(form.get("CallStatus", "unknown"))
        to_number = str(form.get("To", ""))
        if call_sid:
            storage.create_or_update_call(
                call_sid=call_sid,
                phone_number=to_number,
                status=call_status,
            )
        return {"status": "received"}

    @app.websocket("/ws/media-stream/{call_sid}")
    async def media_stream_ws(websocket: WebSocket, call_sid: str) -> None:
        call_record = storage.get_call(call_sid)
        phone_number = call_record.phone_number if call_record else ""
        hotel_name = websocket.query_params.get("hotel_name") or (
            call_record.hotel_name if call_record else None
        )
        contact_name = websocket.query_params.get("contact_name")

        bridge = RealtimeBridge(
            twilio_ws=websocket,
            call_sid=call_sid,
            phone_number=phone_number,
            dispatcher=dispatcher,
            hotel_name=hotel_name,
            contact_name=contact_name,
        )
        await bridge.run()

    @app.get("/calls", response_model=List[CallRecord])
    def list_calls() -> List[CallRecord]:
        return storage.list_calls()

    @app.get("/bookings", response_model=List[DemoBooking])
    def list_bookings() -> List[DemoBooking]:
        return storage.list_demo_bookings()

    @app.get("/bookings/{event_id}/invite.ics")
    def download_booking_invite(event_id: str) -> FileResponse:
        ics_file = Path(settings.invites_dir) / f"{event_id}.ics"
        if not ics_file.exists():
            raise HTTPException(status_code=404, detail="Calendar invite not found.")
        return FileResponse(
            ics_file,
            media_type="text/calendar",
            filename=f"{event_id}.ics",
        )

    @app.post("/bookings/{event_id}/resend-invite")
    def resend_booking_invite(event_id: str) -> Dict[str, Any]:
        booking = next(
            (b for b in storage.list_demo_bookings() if b.calendar_event_id == event_id),
            None,
        )
        if not booking:
            raise HTTPException(status_code=404, detail="Booking not found.")
        sent, status, ics_path = send_calendar_invite(booking)
        return {"invite_sent": sent, "invite_status": status, "ics_path": ics_path}

    @app.get("/callbacks", response_model=List[CallbackRecord])
    def list_callbacks() -> List[CallbackRecord]:
        return storage.list_callbacks()

    @app.get("/dnc", response_model=List[DncRecord])
    def list_dnc() -> List[DncRecord]:
        return storage.list_dnc()

    return app


app = create_app()
