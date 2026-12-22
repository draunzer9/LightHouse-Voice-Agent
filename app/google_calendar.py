from datetime import datetime, timedelta
import logging
import os
from pathlib import Path
from typing import Optional, Tuple
from zoneinfo import ZoneInfo

from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from app.config import settings
from app.models import DemoBooking

logger = logging.getLogger(__name__)
SCOPES = ["https://www.googleapis.com/auth/calendar"]


def is_google_calendar_configured() -> bool:
    """Return True if Google Calendar OAuth token or service account credentials exist."""
    if settings.google_oauth_token_file and Path(settings.google_oauth_token_file).exists():
        return True
    sa_path = settings.google_service_account_file or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
    return bool(sa_path and Path(sa_path).exists())


def build_google_calendar_service():
    """Build an authenticated Google Calendar API v3 client."""
    if settings.google_oauth_token_file and Path(settings.google_oauth_token_file).exists():
        creds = Credentials.from_authorized_user_file(settings.google_oauth_token_file, SCOPES)
        return build("calendar", "v3", credentials=creds, cache_discovery=False)

    sa_path = settings.google_service_account_file or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
    if sa_path and Path(sa_path).exists():
        creds = service_account.Credentials.from_service_account_file(sa_path, scopes=SCOPES)
        if settings.google_delegated_user:
            creds = creds.with_subject(settings.google_delegated_user)
        return build("calendar", "v3", credentials=creds, cache_discovery=False)

    raise RuntimeError(
        "Google Calendar credentials not found. Provide token.json (GOOGLE_OAUTH_TOKEN_FILE) "
        "or a service account JSON (GOOGLE_SERVICE_ACCOUNT_FILE)."
    )


def _slot_window(meeting_date: str, meeting_time: str, timezone_name: str) -> Tuple[datetime, datetime]:
    tz = ZoneInfo(timezone_name)
    start_dt = datetime.strptime(f"{meeting_date} {meeting_time}", "%Y-%m-%d %H:%M").replace(tzinfo=tz)
    return start_dt, start_dt + timedelta(minutes=20)


def check_google_freebusy(
    meeting_date: str,
    meeting_time: str,
    timezone_name: str,
    service=None,
) -> bool:
    """Return True if the sales rep's Google Calendar is free for the 20-minute slot."""
    client = service or build_google_calendar_service()
    start_dt, end_dt = _slot_window(meeting_date, meeting_time, timezone_name)
    body = {
        "timeMin": start_dt.isoformat(),
        "timeMax": end_dt.isoformat(),
        "timeZone": timezone_name,
        "items": [{"id": settings.google_calendar_id}],
    }
    resp = client.freebusy().query(body=body).execute()
    busy_blocks = resp.get("calendars", {}).get(settings.google_calendar_id, {}).get("busy", [])
    return len(busy_blocks) == 0


def create_google_calendar_event(
    booking: DemoBooking,
    timezone_name: str,
    service=None,
) -> Tuple[str, str]:
    """Create a Google Calendar event and send an email invite to booking.business_email.

    Returns (google_event_id, html_link).
    """
    client = service or build_google_calendar_service()
    start_dt, end_dt = _slot_window(booking.meeting_date, booking.meeting_time, timezone_name)
    event_body = {
        "summary": f"Yanolja cloud solution RMS Product Demonstration - {booking.hotel_name}",
        "description": (
            f"20-minute online Yanolja cloud solution Revenue Management System (RMS) demonstration.\n\n"
            f"Contact: {booking.name} ({booking.designation})\n"
            f"Hotel: {booking.hotel_name}\n"
            f"Email: {booking.business_email}"
        ),
        "start": {"dateTime": start_dt.isoformat(), "timeZone": timezone_name},
        "end": {"dateTime": end_dt.isoformat(), "timeZone": timezone_name},
        "attendees": [
            {
                "email": booking.business_email,
                "displayName": booking.name,
            }
        ],
        "reminders": {"useDefault": True},
    }
    created = (
        client.events()
        .insert(
            calendarId=settings.google_calendar_id,
            body=event_body,
            sendUpdates="all",
        )
        .execute()
    )
    return created.get("id", booking.calendar_event_id), created.get("htmlLink", "")
