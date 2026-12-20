import json
from typing import Any, Callable, Dict, Optional

from app.calendar_service import CalendarService
from app.invite_service import build_google_calendar_link, send_calendar_invite
from app.knowledge_base import lookup_approved_info
from app.models import CallOutcome
from app.storage import CampaignStorage


class ToolDispatcher:
    """Executes function calls invoked by the OpenAI Realtime voice agent."""

    def __init__(
        self,
        storage: CampaignStorage,
        calendar: CalendarService,
        on_end_call: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.storage = storage
        self.calendar = calendar
        self.on_end_call = on_end_call

    def execute(self, call_sid: str, phone_number: str, tool_name: str, arguments_json: str) -> str:
        try:
            args: Dict[str, Any] = json.loads(arguments_json) if arguments_json else {}
        except json.JSONDecodeError:
            return json.dumps({"ok": False, "error": "Invalid JSON arguments"})

        if tool_name == "check_calendar_availability":
            res = self.calendar.check_availability(
                meeting_date=args.get("meeting_date", ""),
                meeting_time=args.get("meeting_time", ""),
            )
            return json.dumps(
                {
                    "ok": True,
                    "available": res.available,
                    "suggested_slots": res.suggested_slots,
                    "message": res.message,
                }
            )

        if tool_name == "book_demo":
            try:
                booking = self.calendar.book_demo(
                    call_sid=call_sid,
                    name=args["name"],
                    designation=args["designation"],
                    hotel_name=args["hotel_name"],
                    business_email=args["business_email"],
                    meeting_date=args["meeting_date"],
                    meeting_time=args["meeting_time"],
                )
                invite_sent, invite_status, ics_path = send_calendar_invite(booking)
                google_link = build_google_calendar_link(booking)
                self.storage.create_or_update_call(
                    call_sid=call_sid,
                    phone_number=phone_number,
                    hotel_name=booking.hotel_name,
                    status="completed",
                    outcome=CallOutcome.DEMO_SCHEDULED.value,
                    notes=f"Demo booked for {booking.meeting_date} {booking.meeting_time} ({booking.calendar_event_id}). {invite_status}",
                )
                return json.dumps(
                    {
                        "ok": True,
                        "calendar_event_id": booking.calendar_event_id,
                        "meeting_date": booking.meeting_date,
                        "meeting_time": booking.meeting_time,
                        "invite_sent": invite_sent,
                        "invite_status": invite_status,
                        "ics_path": ics_path,
                        "google_calendar_link": google_link,
                    }
                )
            except (KeyError, ValueError) as exc:
                return json.dumps({"ok": False, "error": str(exc)})

        if tool_name == "record_callback":
            requested_time = args.get("requested_time", "").strip()
            notes = args.get("notes")
            if not requested_time:
                return json.dumps({"ok": False, "error": "requested_time is required"})
            cb = self.storage.add_callback(
                call_sid=call_sid,
                phone_number=phone_number,
                requested_time=requested_time,
                notes=notes,
            )
            self.storage.create_or_update_call(
                call_sid=call_sid,
                phone_number=phone_number,
                status="completed",
                outcome=CallOutcome.CALLBACK_REQUESTED.value,
                notes=f"Callback requested: {requested_time}",
            )
            return json.dumps({"ok": True, "callback_id": cb.id, "requested_time": requested_time})

        if tool_name == "record_call_outcome":
            outcome = args.get("outcome", CallOutcome.NOT_INTERESTED.value)
            do_not_call = bool(args.get("do_not_call", False)) or outcome == CallOutcome.DO_NOT_CALL.value
            notes = args.get("notes")

            existing_call = self.storage.get_call(call_sid)
            if (
                existing_call
                and existing_call.outcome == CallOutcome.DEMO_SCHEDULED.value
                and outcome == CallOutcome.DEMO_SCHEDULED.value
                and existing_call.notes
            ):
                notes = existing_call.notes

            if do_not_call:
                self.storage.add_dnc(phone_number=phone_number, reason=notes or "Prospect requested do-not-call")
                outcome = CallOutcome.DO_NOT_CALL.value

            self.storage.create_or_update_call(
                call_sid=call_sid,
                phone_number=phone_number,
                status="completed",
                outcome=outcome,
                notes=notes,
            )
            return json.dumps({"ok": True, "outcome": outcome, "do_not_call": do_not_call})

        if tool_name == "lookup_product_faq":
            topic = args.get("topic", "")
            return json.dumps({"ok": True, "answer": lookup_approved_info(topic)})

        if tool_name == "end_call":
            reason = args.get("reason", "completed")
            if self.on_end_call:
                self.on_end_call(reason)
            return json.dumps({"ok": True, "ended": True, "reason": reason})

        return json.dumps({"ok": False, "error": f"Unknown tool: {tool_name}"})
