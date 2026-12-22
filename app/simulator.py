import asyncio
import json
import logging
import re
import ssl
from typing import Any, Dict, List, Optional
import certifi
from fastapi import WebSocket, WebSocketDisconnect
import httpx
import websockets

from app.config import settings
from app.prompts import REALTIME_TOOLS, build_system_prompt
from app.tools import ToolDispatcher

logger = logging.getLogger(__name__)
_SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())


def _normalize_spoken_email(text: str) -> str:
    """Convert common spoken email phrases into a clean email address string."""
    if not text:
        return text
    cleaned = text
    # Hindi & English spoken '@' and '.'
    cleaned = re.sub(r"\b(?:at the rate of|at the rate|at)\b", "@", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(?:ऐट द रेट|एट द रेट|ऐट|एट)", "@", cleaned)
    cleaned = re.sub(r"\bdot\b", ".", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"डॉट", ".", cleaned)
    # Collapse spaces around '@' and '.' inside email-like fragments
    cleaned = re.sub(r"\s*@\s*", "@", cleaned)
    cleaned = re.sub(r"\s*\.\s*", ".", cleaned)
    # Handle common spoken domains preceded by spaces in the local part
    match = re.search(
        r"([A-Za-z0-9._+-]+(?:\s+[A-Za-z0-9._+-]+){0,4})@([A-Za-z0-9.-]+\.[A-Za-z]{2,})",
        cleaned,
    )
    if match:
        tokens = match.group(1).split()
        # Drop leading conversational filler words before the email username
        filler = {"my", "email", "mail", "id", "is", "address", "its", "it's", "send", "to", "mera", "emailid", "please", "yes"}
        while len(tokens) > 1 and tokens[0].lower() in filler:
            tokens.pop(0)
        compact_local = "".join(tokens).lower()
        domain = match.group(2).lower()
        candidate = f"{compact_local}@{domain}"
        prefix = cleaned[: match.start()]
        dropped_count = len(match.group(1).split()) - len(tokens)
        if dropped_count:
            dropped = " ".join(match.group(1).split()[:dropped_count]) + " "
            prefix += dropped
        return prefix + candidate + cleaned[match.end() :]
    return text


def _detect_reply_language(text: str) -> str:
    """Return 'hi-IN' if reply contains Devanagari script, else 'en-IN'."""
    return "hi-IN" if re.search(r"[\u0900-\u097F]", text or "") else "en-IN"


def _infer_session_language(
    messages: List[Dict[str, Any]],
    preferred_language: Optional[str] = None,
) -> Optional[str]:
    """Infer whether the prospect chose Hindi or English during the conversation."""
    if preferred_language in ("hi-IN", "en-IN"):
        return preferred_language
    for m in reversed(messages):
        if m.get("role") != "user":
            continue
        txt = (m.get("content") or "").lower()
        if any(k in txt for k in ("hindi", "हिंदी", "हिन्दी")) or re.search(r"[\u0900-\u097F]", txt):
            return "hi-IN"
        if "english" in txt:
            return "en-IN"
    return None


def _chat_tools_schema() -> List[Dict[str, Any]]:
    """Convert OpenAI Realtime tool definitions into Chat Completions tool format."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["parameters"],
            },
        }
        for tool in REALTIME_TOOLS
    ]


def _gemini_tools_schema() -> List[Dict[str, Any]]:
    """Convert tool definitions into Gemini functionDeclarations format."""
    return [
        {
            "functionDeclarations": [
                {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": tool["parameters"],
                }
                for tool in REALTIME_TOOLS
            ]
        }
    ]


class LocalVoiceBridge:
    """Browser-to-AI Realtime WebSocket bridge (OpenAI Realtime or Gemini Live, no Twilio/ngrok needed)."""

    def __init__(
        self,
        browser_ws: WebSocket,
        call_sid: str,
        phone_number: str,
        dispatcher: ToolDispatcher,
        hotel_name: Optional[str] = None,
        contact_name: Optional[str] = None,
    ) -> None:
        self.browser_ws = browser_ws
        self.call_sid = call_sid
        self.phone_number = phone_number
        self.dispatcher = dispatcher
        self.hotel_name = hotel_name
        self.contact_name = contact_name
        self._should_close = False

    async def run(self) -> None:
        await self.browser_ws.accept()
        try:
            if settings.openai_api_key:
                await self._run_openai_realtime()
                return
            if settings.gemini_api_key:
                await self._run_gemini_live()
                return

            await self.browser_ws.send_json(
                {
                    "type": "error",
                    "message": "Set OPENAI_API_KEY or GEMINI_API_KEY in .env to enable live voice. Text Chat works in offline demo mode.",
                }
            )
            await self.browser_ws.close()
        except Exception as exc:
            logger.exception("LocalVoiceBridge error for %s", self.call_sid)
            try:
                await self.browser_ws.send_json({"type": "error", "message": str(exc)})
                await self.browser_ws.close()
            except Exception:
                pass

    async def _run_openai_realtime(self) -> None:

        openai_url = (
            f"wss://api.openai.com/v1/realtime?model={settings.openai_realtime_model}"
        )
        headers = {
            "Authorization": f"Bearer {settings.openai_api_key}",
            "OpenAI-Beta": "realtime=v1",
        }

        async with websockets.connect(openai_url, additional_headers=headers, ssl=_SSL_CONTEXT) as openai_ws:
            await openai_ws.send(
                json.dumps(
                    {
                        "type": "session.update",
                        "session": {
                            "turn_detection": {"type": "server_vad"},
                            "input_audio_format": "pcm16",
                            "output_audio_format": "pcm16",
                            "voice": settings.openai_voice,
                            "instructions": build_system_prompt(
                                agent_name=settings.agent_name,
                                hotel_name=self.hotel_name,
                                contact_name=self.contact_name,
                            ),
                            "modalities": ["text", "audio"],
                            "input_audio_transcription": {"model": "whisper-1"},
                            "temperature": 0.6,
                            "tools": REALTIME_TOOLS,
                            "tool_choice": "auto",
                        },
                    }
                )
            )
            await openai_ws.send(json.dumps({"type": "response.create"}))

            browser_task = asyncio.create_task(self._forward_browser_to_openai(openai_ws))
            openai_task = asyncio.create_task(self._forward_openai_to_browser(openai_ws))

            done, pending = await asyncio.wait(
                [browser_task, openai_task],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    logger.exception("Local voice bridge task failed", exc_info=exc)

    async def _forward_browser_to_openai(self, openai_ws) -> None:
        try:
            while not self._should_close:
                raw = await self.browser_ws.receive_text()
                data = json.loads(raw)
                msg_type = data.get("type")
                if msg_type == "audio" and data.get("audio"):
                    await openai_ws.send(
                        json.dumps(
                            {
                                "type": "input_audio_buffer.append",
                                "audio": data["audio"],
                            }
                        )
                    )
                elif msg_type == "stop":
                    break
        except WebSocketDisconnect:
            logger.info("Browser voice WebSocket disconnected for %s", self.call_sid)

    async def _forward_openai_to_browser(self, openai_ws) -> None:
        async for raw_msg in openai_ws:
            event = json.loads(raw_msg)
            event_type = event.get("type")

            if event_type == "response.audio.delta" and event.get("delta"):
                await self.browser_ws.send_json(
                    {"type": "audio", "audio": event["delta"]}
                )
            elif event_type == "response.audio_transcript.done" and event.get("transcript"):
                await self.browser_ws.send_json(
                    {"type": "transcript", "role": "assistant", "text": event["transcript"]}
                )
            elif (
                event_type == "conversation.item.input_audio_transcription.completed"
                and event.get("transcript")
            ):
                await self.browser_ws.send_json(
                    {"type": "transcript", "role": "user", "text": event["transcript"]}
                )
            elif event_type == "input_audio_buffer.speech_started":
                await self.browser_ws.send_json({"type": "clear"})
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
        await self.browser_ws.send_json(
            {"type": "tool_call", "name": tool_name, "result": json.loads(result)}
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
            await asyncio.sleep(1.5)
            self._should_close = True
            await self.browser_ws.close()

    async def _run_gemini_live(self) -> None:
        gemini_url = (
            "wss://generativelanguage.googleapis.com/ws/"
            "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
            f"?key={settings.gemini_api_key}"
        )
        async with websockets.connect(gemini_url, ssl=_SSL_CONTEXT) as gemini_ws:
            setup_msg = {
                "setup": {
                    "model": settings.gemini_live_model,
                    "generationConfig": {
                        "responseModalities": ["AUDIO"],
                    },
                    "systemInstruction": {
                        "parts": [
                            {
                                "text": build_system_prompt(
                                    agent_name=settings.agent_name,
                                    hotel_name=self.hotel_name,
                                    contact_name=self.contact_name,
                                )
                            }
                        ]
                    },
                    "tools": _gemini_tools_schema(),
                }
            }
            await gemini_ws.send(json.dumps(setup_msg))
            await gemini_ws.recv()  # setupComplete
            await gemini_ws.send(
                json.dumps(
                    {
                        "clientContent": {
                            "turns": [{"role": "user", "parts": [{"text": "Start the call now with the opening greeting."}]}],
                            "turnComplete": True,
                        }
                    }
                )
            )

            browser_task = asyncio.create_task(self._forward_browser_to_gemini(gemini_ws))
            gemini_task = asyncio.create_task(self._forward_gemini_to_browser(gemini_ws))
            done, pending = await asyncio.wait(
                [browser_task, gemini_task],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    logger.exception("Gemini live bridge task failed", exc_info=exc)

    async def _forward_browser_to_gemini(self, gemini_ws) -> None:
        try:
            while not self._should_close:
                raw = await self.browser_ws.receive_text()
                data = json.loads(raw)
                if data.get("type") == "audio" and data.get("audio"):
                    await gemini_ws.send(
                        json.dumps(
                            {
                                "realtimeInput": {
                                    "mediaChunks": [
                                        {
                                            "mimeType": "audio/pcm;rate=24000",
                                            "data": data["audio"],
                                        }
                                    ]
                                }
                            }
                        )
                    )
                elif data.get("type") == "stop":
                    break
        except WebSocketDisconnect:
            logger.info("Browser voice WebSocket disconnected for %s", self.call_sid)

    async def _forward_gemini_to_browser(self, gemini_ws) -> None:
        async for raw_msg in gemini_ws:
            event = json.loads(raw_msg)
            server_content = event.get("serverContent") or {}
            model_turn = server_content.get("modelTurn") or {}
            for part in model_turn.get("parts") or []:
                inline = part.get("inlineData") or {}
                if inline.get("data"):
                    await self.browser_ws.send_json({"type": "audio", "audio": inline["data"]})
                if part.get("text"):
                    await self.browser_ws.send_json(
                        {"type": "transcript", "role": "assistant", "text": part["text"]}
                    )

            tool_call = event.get("toolCall") or {}
            function_calls = tool_call.get("functionCalls") or []
            if function_calls:
                responses = []
                should_end = False
                for fc in function_calls:
                    fn_name = fc.get("name", "")
                    fn_args = json.dumps(fc.get("args") or {})
                    result = self.dispatcher.execute(
                        call_sid=self.call_sid,
                        phone_number=self.phone_number,
                        tool_name=fn_name,
                        arguments_json=fn_args,
                    )
                    parsed = json.loads(result)
                    await self.browser_ws.send_json(
                        {"type": "tool_call", "name": fn_name, "result": parsed}
                    )
                    responses.append(
                        {
                            "id": fc.get("id", fn_name),
                            "name": fn_name,
                            "response": parsed,
                        }
                    )
                    if fn_name == "end_call":
                        should_end = True
                await gemini_ws.send(json.dumps({"toolResponse": {"functionResponses": responses}}))
                if should_end:
                    await asyncio.sleep(1.5)
                    self._should_close = True
                    await self.browser_ws.close()


async def run_text_chat_turn(
    messages: List[Dict[str, Any]],
    call_sid: str,
    phone_number: str,
    dispatcher: ToolDispatcher,
    hotel_name: Optional[str] = None,
    contact_name: Optional[str] = None,
    preferred_language: Optional[str] = None,
) -> Dict[str, Any]:
    """Run one turn of the Yanolja cloud solution RMS agent via OpenAI, Gemini, or offline fallback."""
    effective_lang = _infer_session_language(messages, preferred_language)
    normalized_messages = [
        {**m, "content": _normalize_spoken_email(m.get("content", ""))}
        if m.get("role") == "user"
        else m
        for m in messages
    ]
    if not settings.openai_api_key:
        if settings.gemini_api_key:
            return await _run_gemini_chat_turn(
                messages=normalized_messages,
                call_sid=call_sid,
                phone_number=phone_number,
                dispatcher=dispatcher,
                hotel_name=hotel_name,
                contact_name=contact_name,
                preferred_language=effective_lang,
            )
        return _offline_demo_turn(
            normalized_messages,
            call_sid,
            phone_number,
            dispatcher,
            hotel_name=hotel_name,
            preferred_language=effective_lang,
        )

    system_msg = {
        "role": "system",
        "content": build_system_prompt(
            agent_name=settings.agent_name,
            hotel_name=hotel_name,
            contact_name=contact_name,
            preferred_language=effective_lang,
        ),
    }
    convo: List[Dict[str, Any]] = [system_msg, *normalized_messages]
    tool_events: List[Dict[str, Any]] = []
    tools = _chat_tools_schema()

    async with httpx.AsyncClient(timeout=30.0) as client:
        for _ in range(5):
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {settings.openai_api_key}"},
                json={
                    "model": "gpt-4o-mini",
                    "messages": convo,
                    "tools": tools,
                    "tool_choice": "auto",
                    "temperature": 0.6,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            choice = data["choices"][0]["message"]
            convo.append(choice)

            tool_calls = choice.get("tool_calls") or []
            if not tool_calls:
                reply_text = choice.get("content", "")
                return {
                    "mode": "openai",
                    "reply": reply_text,
                    "language": _detect_reply_language(reply_text),
                    "tool_events": tool_events,
                    "call_ended": any(ev["name"] == "end_call" for ev in tool_events),
                }

            for tc in tool_calls:
                fn_name = tc["function"]["name"]
                fn_args = tc["function"].get("arguments", "{}")
                result = dispatcher.execute(
                    call_sid=call_sid,
                    phone_number=phone_number,
                    tool_name=fn_name,
                    arguments_json=fn_args,
                )
                tool_events.append({"name": fn_name, "result": json.loads(result)})
                convo.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": result,
                    }
                )

    return {"mode": "openai", "reply": "Thank you for your time. Have a great day!", "tool_events": tool_events}


async def _run_gemini_chat_turn(
    messages: List[Dict[str, Any]],
    call_sid: str,
    phone_number: str,
    dispatcher: ToolDispatcher,
    hotel_name: Optional[str] = None,
    contact_name: Optional[str] = None,
    preferred_language: Optional[str] = None,
) -> Dict[str, Any]:
    """Run one turn using the Google Gemini REST API with function calling."""
    contents: List[Dict[str, Any]] = []
    for m in messages:
        role = "model" if m.get("role") == "assistant" else "user"
        contents.append({"role": role, "parts": [{"text": m.get("content", "")}]})
    if not contents:
        start_prompt = (
            "Start the call now in Hindi (Devanagari script) with the opening greeting."
            if preferred_language == "hi-IN"
            else "Start the call now with the opening greeting."
        )
        contents.append({"role": "user", "parts": [{"text": start_prompt}]})
    elif preferred_language == "hi-IN":
        # Reinforce Devanagari Hindi when user explicitly selected Hindi
        last_parts = contents[-1].get("parts") or []
        if last_parts and "text" in last_parts[0]:
            last_parts[0]["text"] = f"{last_parts[0]['text']}\n[Respond in polite Hindi using Devanagari script.]"

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.gemini_model}:generateContent?key={settings.gemini_api_key}"
    )
    tool_events: List[Dict[str, Any]] = []

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            for _ in range(5):
                payload = {
                    "systemInstruction": {
                        "parts": [
                            {
                                "text": build_system_prompt(
                                    agent_name=settings.agent_name,
                                    hotel_name=hotel_name,
                                    contact_name=contact_name,
                                    preferred_language=preferred_language,
                                )
                            }
                        ]
                    },
                    "contents": contents,
                    "tools": _gemini_tools_schema(),
                    "generationConfig": {"temperature": 0.6},
                }
                resp = await client.post(url, json=payload)
                resp.raise_for_status()
                data = resp.json()
                candidate = (data.get("candidates") or [{}])[0]
                content = candidate.get("content") or {}
                parts = content.get("parts") or []
                contents.append({"role": "model", "parts": parts})

                fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]
                if not fn_calls:
                    text_reply = " ".join(p["text"] for p in parts if "text" in p).strip()
                    final_reply = text_reply or "Thank you for your time. Have a great day!"
                    return {
                        "mode": "gemini",
                        "reply": final_reply,
                        "language": preferred_language if preferred_language in ("hi-IN", "en-IN") else _detect_reply_language(final_reply),
                        "tool_events": tool_events,
                        "call_ended": any(ev["name"] == "end_call" for ev in tool_events),
                    }

                fn_response_parts: List[Dict[str, Any]] = []
                for fc in fn_calls:
                    fn_name = fc.get("name", "")
                    fn_args = json.dumps(fc.get("args") or {})
                    result = dispatcher.execute(
                        call_sid=call_sid,
                        phone_number=phone_number,
                        tool_name=fn_name,
                        arguments_json=fn_args,
                    )
                    parsed = json.loads(result)
                    tool_events.append({"name": fn_name, "result": parsed})
                    fn_response_parts.append(
                        {
                            "functionResponse": {
                                "name": fn_name,
                                "response": parsed,
                            }
                        }
                    )
                contents.append({"role": "user", "parts": fn_response_parts})
    except httpx.HTTPError as exc:
        logger.exception("Gemini API request failed")
        return {
            "mode": "gemini",
            "reply": "माफ़ कीजिए, अभी तकनीकी समस्या आ रही है। कृपया थोड़ी देर बाद फिर प्रयास करें।"
            if preferred_language == "hi-IN"
            else f"Sorry, the AI service returned an error ({exc}). Please try again.",
            "language": preferred_language or "en-IN",
            "tool_events": tool_events,
            "call_ended": False,
        }

    return {
        "mode": "gemini",
        "reply": "Thank you for your time. Have a great day!",
        "language": preferred_language or "en-IN",
        "tool_events": tool_events,
        "call_ended": any(ev["name"] == "end_call" for ev in tool_events),
    }


def _next_weekday_str() -> str:
    from datetime import date, timedelta

    d = date.today() + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d.isoformat()


def _parse_natural_date(text: str) -> Optional[str]:
    """Parse common spoken or written dates into YYYY-MM-DD without asking the user for a format."""
    from datetime import date, timedelta

    date_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
    if date_match:
        return date_match.group(1)

    lower = text.lower()
    today = date.today()

    if re.search(r"\b(day after tomorrow|परसों|parso)\b", lower):
        return (today + timedelta(days=2)).isoformat()
    if re.search(r"\b(tomorrow|kal|कल)\b", lower):
        return _next_weekday_str()
    if re.search(r"\b(today|aaj|आज)\b", lower):
        return today.isoformat()

    weekdays = {
        "monday": 0, "सोमवार": 0,
        "tuesday": 1, "मंगलवार": 1,
        "wednesday": 2, "बुधवार": 2,
        "thursday": 3, "गुरुवार": 3, "वीरवार": 3,
        "friday": 4, "शुक्रवार": 4,
    }
    for name, target_wd in weekdays.items():
        if name in lower:
            delta = (target_wd - today.weekday()) % 7
            if delta == 0:
                delta = 7
            return (today + timedelta(days=delta)).isoformat()

    months = {
        "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
        "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
        "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
        "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
    }
    # e.g., "25th December" or "December 25" or "25 Dec"
    m1 = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]+)\b", lower)
    m2 = re.search(r"\b([a-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?\b", lower)
    day_num, month_num = None, None
    if m1 and m1.group(2) in months:
        day_num, month_num = int(m1.group(1)), months[m1.group(2)]
    elif m2 and m2.group(1) in months:
        month_num, day_num = months[m2.group(1)], int(m2.group(2))
    if day_num and month_num:
        year = today.year
        try:
            candidate = date(year, month_num, day_num)
            if candidate < today:
                candidate = date(year + 1, month_num, day_num)
            return candidate.isoformat()
        except ValueError:
            pass
    return None


def _parse_natural_time(text: str) -> Optional[str]:
    """Parse common spoken or written times into 24-hour HH:MM."""
    time_24 = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", text)
    time_12 = re.search(r"\b(1[0-2]|[1-9])(?::([0-5]\d))?\s*(a\.?m\.?|p\.?m\.?|o'?clock|बजे)\b", text, re.IGNORECASE)
    if time_24 and not re.search(r"\b(?:am|pm|a\.m\.|p\.m\.)\b", text, re.IGNORECASE):
        return f"{int(time_24.group(1)):02d}:{time_24.group(2)}"
    if time_12:
        hr = int(time_12.group(1))
        mins = time_12.group(2) or "00"
        suffix = time_12.group(3).lower().replace(".", "")
        if suffix == "pm" and hr != 12:
            hr += 12
        elif suffix == "am" and hr == 12:
            hr = 0
        elif suffix in ("o'clock", "oclock", "बजे") and 1 <= hr <= 6:
            hr += 12
        return f"{hr:02d}:{mins}"
    if time_24:
        return f"{int(time_24.group(1)):02d}:{time_24.group(2)}"
    lower = text.lower()
    if "morning" in lower or "सुबह" in lower:
        return "10:00"
    if "afternoon" in lower or "दोपहर" in lower:
        return "14:00"
    if "evening" in lower or "शाम" in lower:
        return "16:00"
    return None


def _extract_booking_fields(messages: List[Dict[str, Any]], default_hotel: Optional[str]) -> Dict[str, Optional[str]]:
    """Extract name, designation, hotel_name, business_email, meeting_date, meeting_time from user turns."""
    user_turns = [m.get("content", "") for m in messages if m.get("role") == "user"]
    joined = "\n".join(user_turns)

    email_match = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", joined)
    parsed_date = _parse_natural_date(joined)
    parsed_time = _parse_natural_time(joined)

    # Check if user replied directly to a specific prompt
    name: Optional[str] = None
    designation: Optional[str] = None
    hotel_name: Optional[str] = default_hotel

    name_match = re.search(r"(?:my name is|i am|i'm|this is|मेरा नाम)\s+([A-Za-z\u0900-\u097F]+(?:\s+[A-Za-z\u0900-\u097F]+)?)", joined, re.IGNORECASE)
    if name_match:
        name = name_match.group(1).strip()

    for idx, msg in enumerate(messages):
        if msg.get("role") != "user" or idx == 0:
            continue
        prev = (messages[idx - 1].get("content") or "").lower()
        val = (msg.get("content") or "").strip()
        if not val:
            continue
        if any(k in prev for k in ("full name", "your name", "पूरा नाम", "आपका नाम")) and not name and "@" not in val:
            name = val
        elif any(k in prev for k in ("designation", "role", "position", "title", "पद", "ओहदा")) and not designation and "@" not in val:
            designation = val
        elif any(k in prev for k in ("hotel name", "होटल का नाम")) and "@" not in val:
            hotel_name = val

    return {
        "name": name,
        "designation": designation,
        "hotel_name": hotel_name,
        "business_email": email_match.group(0) if email_match else None,
        "meeting_date": parsed_date,
        "meeting_time": parsed_time,
    }


def _offline_demo_turn(
    messages: List[Dict[str, Any]],
    call_sid: str,
    phone_number: str,
    dispatcher: ToolDispatcher,
    hotel_name: Optional[str] = None,
    preferred_language: Optional[str] = None,
) -> Dict[str, Any]:
    """Full multi-turn conversational fallback in English and Hindi when no LLM API key is set."""
    all_user_text = " ".join(
        m.get("content", "") for m in messages if m.get("role") == "user"
    ).lower()
    use_hindi = preferred_language == "hi-IN" or any(
        k in all_user_text for k in ("hindi", "हिंदी", "हिन्दी")
    ) or bool(re.search(r"[\u0900-\u097F]", all_user_text))
    lang = "hi-IN" if use_hindi else "en-IN"

    if not messages:
        if use_hindi:
            return {
                "mode": "offline_demo",
                "language": "hi-IN",
                "reply": (
                    f"नमस्ते! मैं {settings.agent_name} बोल रहा हूँ, Yanolja cloud solution की तरफ़ से। "
                    "क्या मेरी बात होटल के रेवेन्यू मैनेजर या रूम प्राइसिंग संभालने वाले व्यक्ति से हो रही है?"
                ),
                "tool_events": [],
                "call_ended": False,
            }
        return {
            "mode": "offline_demo",
            "language": "en-IN",
            "reply": (
                "Good morning! Am I speaking with the Revenue Manager or the person "
                "responsible for room pricing and revenue management at the hotel? "
                "Would you prefer to speak in English or Hindi?"
            ),
            "tool_events": [],
            "call_ended": False,
        }

    last_user = (messages[-1].get("content") or "").strip().lower()
    tool_events: List[Dict[str, Any]] = []

    if any(w in last_user for w in ("do not call", "don't call", "stop calling", "remove me", "मत कॉल", "कॉल मत")):
        res = dispatcher.execute(
            call_sid, phone_number, "record_call_outcome",
            json.dumps({"outcome": "do_not_call", "do_not_call": True, "notes": "Offline sim DNC"}),
        )
        tool_events.append({"name": "record_call_outcome", "result": json.loads(res)})
        end_res = dispatcher.execute(call_sid, phone_number, "end_call", json.dumps({"reason": "do_not_call"}))
        tool_events.append({"name": "end_call", "result": json.loads(end_res)})
        return {
            "mode": "offline_demo",
            "language": lang,
            "reply": (
                "बिल्कुल, मैं समझता हूँ। मैंने आपका नंबर डू-नॉट-कॉल लिस्ट में डाल दिया है। आपके समय के लिए धन्यवाद, आपका दिन शुभ हो!"
                if use_hindi
                else "Absolutely, I understand. I've marked your number as do-not-call. Thank you for your time. Have a wonderful day!"
            ),
            "tool_events": tool_events,
            "call_ended": True,
        }

    if any(w in last_user for w in ("not interested", "no thanks", "no thank you", "दिलचस्पी नहीं", "नहीं चाहिए")):
        res = dispatcher.execute(
            call_sid, phone_number, "record_call_outcome",
            json.dumps({"outcome": "not_interested", "do_not_call": False}),
        )
        tool_events.append({"name": "record_call_outcome", "result": json.loads(res)})
        end_res = dispatcher.execute(call_sid, phone_number, "end_call", json.dumps({"reason": "not_interested"}))
        tool_events.append({"name": "end_call", "result": json.loads(end_res)})
        return {
            "mode": "offline_demo",
            "language": lang,
            "reply": (
                "बिल्कुल, मैं समझता हूँ। आपके कीमती समय के लिए धन्यवाद। आपका दिन शुभ हो!"
                if use_hindi
                else "Absolutely, I understand. Thank you for your time. Have a wonderful day!"
            ),
            "tool_events": tool_events,
            "call_ended": True,
        }

    is_pricing_question = (
        any(w in last_user for w in ("price", "cost", "how much", "discount", "कीमत", "कितना", "फीस", "खर्च", "प्राइस क्या", "प्राइस कितना"))
        or ("pricing" in last_user and "room pricing" not in last_user and "manage" not in last_user)
    )
    if is_pricing_question:
        res = dispatcher.execute(
            call_sid, phone_number, "lookup_product_faq",
            json.dumps({"topic": last_user}),
        )
        parsed = json.loads(res)
        tool_events.append({"name": "lookup_product_faq", "result": parsed})
        reply = (
            "प्राइसिंग होटल की प्रॉपर्टी साइज़ और ज़रूरतों पर निर्भर करती है। हमारी सेल्स टीम 20 मिनट के डेमो में सही पैकेज बता सकती है। क्या आप डेमो शेड्यूल करना चाहेंगे?"
            if use_hindi
            else parsed["answer"] + " Would you like to schedule a short 20-minute demo?"
        )
        return {"mode": "offline_demo", "language": lang, "reply": reply, "tool_events": tool_events, "call_ended": False}

    if any(w in last_user for w in ("later", "busy", "call back", "callback", "not now", "बाद में", "व्यस्त", "अभी नहीं")):
        res = dispatcher.execute(
            call_sid, phone_number, "record_callback",
            json.dumps({"requested_time": "Next available business day", "notes": last_user}),
        )
        tool_events.append({"name": "record_callback", "result": json.loads(res)})
        end_res = dispatcher.execute(call_sid, phone_number, "end_call", json.dumps({"reason": "callback_requested"}))
        tool_events.append({"name": "end_call", "result": json.loads(end_res)})
        return {
            "mode": "offline_demo",
            "language": lang,
            "reply": (
                "कोई बात नहीं! मैंने आपका कॉलबैक अनुरोध नोट कर लिया है। आपके समय के लिए धन्यवाद, नमस्ते!"
                if use_hindi
                else "No problem at all. I've noted your callback request. Thank you for your time. Have a great day!"
            ),
            "tool_events": tool_events,
            "call_ended": True,
        }

    # Check if we're in the demo booking flow (only after the demo or booking fields were asked)
    assistant_text = " ".join(m.get("content", "").lower() for m in messages if m.get("role") == "assistant")
    asked_demo = any(
        k in assistant_text
        for k in (
            "20-minute",
            "20 मिनट",
            "your full name",
            "आपका पूरा नाम",
            "designation",
            "आपका पद",
            "hotel name",
            "होटल का नाम",
            "business email",
            "ईमेल",
            "what date and time",
            "preferred date",
            "किस तारीख",
        )
    )
    wants_demo = any(
        w in last_user
        for w in ("yes", "sure", "okay", "ok", "schedule", "demo", "हाँ", "हां", "जी", "ठीक है", "डेमो", "शेड्यूल")
    )
    fields = _extract_booking_fields(messages, hotel_name)
    has_any_booking_field = any([fields["business_email"], fields["meeting_date"], fields["meeting_time"], fields["name"], fields["designation"]])

    if asked_demo and (wants_demo or has_any_booking_field):
        # Ask for missing fields one step at a time
        if not fields["name"]:
            return {
                "mode": "offline_demo",
                "language": lang,
                "reply": "बहुत बढ़िया! कृपया अपना पूरा नाम बताइए?" if use_hindi else "Wonderful! May I have your full name, please?",
                "tool_events": [],
                "call_ended": False,
            }
        if not fields["designation"]:
            return {
                "mode": "offline_demo",
                "language": lang,
                "reply": f"धन्यवाद {fields['name']} जी! होटल में आपका पद (Designation) क्या है?" if use_hindi else f"Thanks {fields['name']}! What is your designation at the hotel?",
                "tool_events": [],
                "call_ended": False,
            }
        if not fields["hotel_name"]:
            return {
                "mode": "offline_demo",
                "language": lang,
                "reply": "आपके होटल का नाम क्या है?" if use_hindi else "What is your hotel name?",
                "tool_events": [],
                "call_ended": False,
            }
        if not fields["business_email"]:
            return {
                "mode": "offline_demo",
                "language": lang,
                "reply": "कृपया अपना बिज़नेस ईमेल पता बताइए (या चैट बॉक्स में टाइप करें) ताकि हम कैलेंडर इनवाइट भेज सकें।" if use_hindi else "What is your business email address so we can send the calendar invite?",
                "tool_events": [],
                "call_ended": False,
            }
        if not fields["meeting_date"] or not fields["meeting_time"]:
            return {
                "mode": "offline_demo",
                "language": lang,
                "reply": "आप किस तारीख और समय पर डेमो रखना चाहेंगे?" if use_hindi else "What date and time works best for you?",
                "tool_events": [],
                "call_ended": False,
            }

        # All 6 fields collected -> check calendar & book!
        avail_raw = dispatcher.execute(
            call_sid, phone_number, "check_calendar_availability",
            json.dumps({"meeting_date": fields["meeting_date"], "meeting_time": fields["meeting_time"]}),
        )
        avail = json.loads(avail_raw)
        tool_events.append({"name": "check_calendar_availability", "result": avail})
        if not avail.get("available"):
            slots = ", ".join(avail.get("suggested_slots") or []) or "none"
            return {
                "mode": "offline_demo",
                "language": lang,
                "reply": (
                    f"माफ़ कीजिए, {fields['meeting_date']} को {fields['meeting_time']} उपलब्ध नहीं है। उपलब्ध समय: {slots}। कृपया कोई दूसरा समय चुनें।"
                    if use_hindi
                    else f"Sorry, {avail.get('message')} Please pick another available date or time."
                ),
                "tool_events": tool_events,
                "call_ended": False,
            }

        book_raw = dispatcher.execute(
            call_sid, phone_number, "book_demo",
            json.dumps(fields),
        )
        book = json.loads(book_raw)
        tool_events.append({"name": "book_demo", "result": book})
        end_raw = dispatcher.execute(call_sid, phone_number, "end_call", json.dumps({"reason": "demo_scheduled"}))
        tool_events.append({"name": "end_call", "result": json.loads(end_raw)})
        return {
            "mode": "offline_demo",
            "language": lang,
            "reply": (
                f"धन्यवाद! आपकी मीटिंग {fields['meeting_date']} को {fields['meeting_time']} बजे शेड्यूल हो गई है और कैलेंडर इनवाइट {fields['business_email']} पर भेज दिया गया है। नमस्ते!"
                if use_hindi
                else f"Thank you! Your meeting has been scheduled for {fields['meeting_date']} at {fields['meeting_time']}. You will receive a confirmation shortly. Have a great day!"
            ),
            "tool_events": tool_events,
            "call_ended": True,
        }

    # Discovery & Product Introduction progression
    user_count = sum(1 for m in messages if m.get("role") == "user")
    if user_count == 1:
        if use_hindi:
            return {
                "mode": "offline_demo",
                "language": "hi-IN",
                "reply": (
                    f"नमस्ते! मेरा नाम {settings.agent_name} है और मैं Yanolja cloud solution से बोल रहा हूँ। "
                    "हमारा Revenue Management System मार्केट डिमांड और कॉम्पिटिटर रेट्स के हिसाब से रूम रेट्स को ऑटोमैटिकली एडजस्ट करने में मदद करता है। "
                    "क्या मैं पूछ सकता हूँ कि अभी आपके होटल में रूम प्राइसिंग कैसे मैनेज की जाती है—मैनुअली या किसी सॉफ्टवेयर से?"
                ),
                "tool_events": [],
                "call_ended": False,
            }
        return {
            "mode": "offline_demo",
            "language": "en-IN",
            "reply": (
                f"Hello! My name is {settings.agent_name}, calling from Yanolja cloud solution. "
                "We help hotels automate room rate adjustments based on market demand and competitor pricing, saving teams hours of manual work. "
                "May I ask how your hotel currently manages room pricing—manually or using an RMS?"
            ),
            "tool_events": [],
            "call_ended": False,
        }

    if user_count == 2:
        if use_hindi:
            return {
                "mode": "offline_demo",
                "language": "hi-IN",
                "reply": (
                    "समझ गया, बिल्कुल! क्या आप नियमित रूप से कॉम्पिटिटर्स के रेट्स और मार्केट डिमांड को ट्रैक करते हैं, "
                    "या इसमें ज़्यादा समय लगता है?"
                ),
                "tool_events": [],
                "call_ended": False,
            }
        return {
            "mode": "offline_demo",
            "language": "en-IN",
            "reply": (
                "Got it—thank you for sharing that. Do you currently track competitor rates and demand shifts manually, or does it take up a lot of your team's time?"
            ),
            "tool_events": [],
            "call_ended": False,
        }

    return {
        "mode": "offline_demo",
        "language": lang,
        "reply": (
            "यही वह जगह है जहाँ Yanolja cloud solution मदद कर सकता है—आपकी प्राइसिंग रणनीति के अनुसार मार्केट देखकर रेट्स एडजस्ट होते हैं। "
            "क्या आप हमारी सेल्स टीम के साथ 20 मिनट के ऑनलाइन डेमो के लिए समय शेड्यूल करना चाहेंगे?"
            if use_hindi
            else "That's exactly where Yanolja cloud solution may be useful—adjusting rates dynamically according to your pricing rules. "
            "Would you be interested in scheduling a short 20-minute online demonstration with our sales team?"
        ),
        "tool_events": [],
        "call_ended": False,
    }
