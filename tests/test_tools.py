import json
from app.calendar_service import CalendarService
from app.storage import CampaignStorage
from app.tools import ToolDispatcher


def _make_dispatcher(tmp_path):
    db_path = str(tmp_path / "test.db")
    storage = CampaignStorage(db_path)
    calendar = CalendarService(storage=storage)
    dispatcher = ToolDispatcher(storage=storage, calendar=calendar)
    return storage, dispatcher


def test_check_availability_and_book_demo_prevents_double_booking(tmp_path):
    storage, dispatcher = _make_dispatcher(tmp_path)

    # Monday 2026-12-21
    avail_raw = dispatcher.execute(
        call_sid="CA123",
        phone_number="+15551234567",
        tool_name="check_calendar_availability",
        arguments_json=json.dumps({"meeting_date": "2026-12-21", "meeting_time": "10:00"}),
    )
    avail = json.loads(avail_raw)
    assert avail["ok"] is True
    assert avail["available"] is True

    book_raw = dispatcher.execute(
        call_sid="CA123",
        phone_number="+15551234567",
        tool_name="book_demo",
        arguments_json=json.dumps(
            {
                "name": "Maya Lin",
                "designation": "Revenue Manager",
                "hotel_name": "Oceanview Suites",
                "business_email": "maya@oceanview.example.com",
                "meeting_date": "2026-12-21",
                "meeting_time": "10:00",
            }
        ),
    )
    book = json.loads(book_raw)
    assert book["ok"] is True
    assert book["calendar_event_id"].startswith("lh-demo-")
    assert book["ics_path"].endswith(".ics")
    assert "calendar.google.com/calendar/render" in book["google_calendar_link"]
    from pathlib import Path
    ics_text = Path(book["ics_path"]).read_text(encoding="utf-8")
    assert "ATTENDEE" in ics_text and "maya@oceanview.example.com" in ics_text

    # Second check for same slot must report unavailable
    avail2 = json.loads(
        dispatcher.execute(
            call_sid="CA456",
            phone_number="+15559998888",
            tool_name="check_calendar_availability",
            arguments_json=json.dumps({"meeting_date": "2026-12-21", "meeting_time": "10:00"}),
        )
    )
    assert avail2["available"] is False
    assert "11:00" in avail2["suggested_slots"]
    assert len(storage.list_demo_bookings()) == 1


def test_weekend_rejected_for_demo(tmp_path):
    _, dispatcher = _make_dispatcher(tmp_path)
    # Sunday 2026-12-20
    avail = json.loads(
        dispatcher.execute(
            call_sid="CA123",
            phone_number="+15551234567",
            tool_name="check_calendar_availability",
            arguments_json=json.dumps({"meeting_date": "2026-12-20", "meeting_time": "10:00"}),
        )
    )
    assert avail["available"] is False
    assert "Monday through Friday" in avail["message"]


def test_callback_and_dnc_recording(tmp_path):
    storage, dispatcher = _make_dispatcher(tmp_path)

    cb = json.loads(
        dispatcher.execute(
            call_sid="CA111",
            phone_number="+15550001111",
            tool_name="record_callback",
            arguments_json=json.dumps({"requested_time": "Thursday at 2pm", "notes": "Busy at check-in"}),
        )
    )
    assert cb["ok"] is True
    assert len(storage.list_callbacks()) == 1

    dnc = json.loads(
        dispatcher.execute(
            call_sid="CA222",
            phone_number="+15550002222",
            tool_name="record_call_outcome",
            arguments_json=json.dumps({"outcome": "not_interested", "do_not_call": True}),
        )
    )
    assert dnc["ok"] is True
    assert dnc["do_not_call"] is True
    assert storage.is_dnc("+15550002222") is True


def test_lookup_product_faq_pricing_and_unknown(tmp_path):
    _, dispatcher = _make_dispatcher(tmp_path)

    pricing = json.loads(
        dispatcher.execute(
            call_sid="CA1",
            phone_number="+1555",
            tool_name="lookup_product_faq",
            arguments_json=json.dumps({"topic": "What is the pricing and can I get a discount?"}),
        )
    )
    assert "property size" in pricing["answer"]

    unknown = json.loads(
        dispatcher.execute(
            call_sid="CA1",
            phone_number="+1555",
            tool_name="lookup_product_faq",
            arguments_json=json.dumps({"topic": "Do you support custom PMS XML v1.2 webhooks?"}),
        )
    )
    assert "product specialist" in unknown["answer"]


def test_google_calendar_event_creation_with_mock_service():
    from unittest.mock import MagicMock
    from app.google_calendar import create_google_calendar_event
    from app.models import DemoBooking

    mock_service = MagicMock()
    mock_service.events.return_value.insert.return_value.execute.return_value = {
        "id": "gcal_evt_123",
        "htmlLink": "https://calendar.google.com/event?eid=123",
    }

    booking = DemoBooking(
        call_sid="CA_GCAL",
        name="Anish",
        designation="Revenue Manager",
        hotel_name="Grand Horizon",
        business_email="anish@hotel.example.com",
        meeting_date="2026-12-22",
        meeting_time="15:00",
        calendar_event_id="lh-demo-abc",
    )
    evt_id, link = create_google_calendar_event(booking, "Asia/Kolkata", service=mock_service)
    assert evt_id == "gcal_evt_123"
    assert "calendar.google.com" in link
    insert_kwargs = mock_service.events.return_value.insert.call_args.kwargs
    assert insert_kwargs["sendUpdates"] == "all"
    assert insert_kwargs["body"]["attendees"][0]["email"] == "anish@hotel.example.com"
