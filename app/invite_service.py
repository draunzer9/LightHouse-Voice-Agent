from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import logging
from pathlib import Path
import smtplib
from typing import Tuple
from urllib.parse import urlencode

from app.config import settings
from app.google_calendar import create_google_calendar_event, is_google_calendar_configured
from app.models import DemoBooking

logger = logging.getLogger(__name__)


def build_ics_invite(booking: DemoBooking, organizer_email: str) -> str:
    """Build an RFC 5545 .ics calendar invite for a 20-minute Yanolja cloud solution RMS demo."""
    start_dt = datetime.strptime(
        f"{booking.meeting_date} {booking.meeting_time}", "%Y-%m-%d %H:%M"
    ).replace(tzinfo=timezone.utc)
    end_dt = start_dt + timedelta(minutes=20)
    now_dt = datetime.now(timezone.utc)

    fmt = "%Y%m%dT%H%M%SZ"
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Yanolja cloud solution//RMS Sales Campaign//EN\r\n"
        "METHOD:REQUEST\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{booking.calendar_event_id}@yanolja.example.com\r\n"
        f"DTSTAMP:{now_dt.strftime(fmt)}\r\n"
        f"DTSTART:{start_dt.strftime(fmt)}\r\n"
        f"DTEND:{end_dt.strftime(fmt)}\r\n"
        f"SUMMARY:Yanolja cloud solution RMS Product Demonstration - {booking.hotel_name}\r\n"
        f"DESCRIPTION:20-minute online Yanolja cloud solution Revenue Management System (RMS) demonstration "
        f"for {booking.name} ({booking.designation}) at {booking.hotel_name}.\r\n"
        f"ORGANIZER;CN=Yanolja cloud solution Sales:mailto:{organizer_email}\r\n"
        f"ATTENDEE;CN={booking.name};RSVP=TRUE:mailto:{booking.business_email}\r\n"
        "STATUS:CONFIRMED\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


def build_google_calendar_link(booking: DemoBooking) -> str:
    """Build a pre-filled Google Calendar event creation URL."""
    start_dt = datetime.strptime(f"{booking.meeting_date} {booking.meeting_time}", "%Y-%m-%d %H:%M")
    end_dt = start_dt + timedelta(minutes=20)
    fmt = "%Y%m%dT%H%M%S"
    params = {
        "action": "TEMPLATE",
        "text": f"Yanolja cloud solution RMS Product Demonstration - {booking.hotel_name}",
        "dates": f"{start_dt.strftime(fmt)}/{end_dt.strftime(fmt)}",
        "details": f"20-minute Yanolja cloud solution RMS demo for {booking.name} ({booking.designation}) at {booking.hotel_name}.",
        "add": booking.business_email,
    }
    return f"https://calendar.google.com/calendar/render?{urlencode(params)}"


def send_calendar_invite(booking: DemoBooking, invites_dir: str | None = None) -> Tuple[bool, str, str]:
    """Send a Google Calendar invite (if configured) or generate a .ics & email via SMTP.

    Returns (invite_sent, status_message, ics_file_path).
    """
    organizer = settings.smtp_from or settings.smtp_user or "sales@yanolja.example.com"
    ics_content = build_ics_invite(booking, organizer_email=organizer)

    out_dir = Path(invites_dir or settings.invites_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ics_path = out_dir / f"{booking.calendar_event_id}.ics"
    ics_path.write_text(ics_content, encoding="utf-8")

    if settings.calendar_provider == "google" and is_google_calendar_configured():
        try:
            event_id, html_link = create_google_calendar_event(
                booking=booking,
                timezone_name=settings.sales_rep_timezone,
            )
            return (
                True,
                f"Google Calendar invite sent to {booking.business_email} (event {event_id}): {html_link}",
                str(ics_path),
            )
        except Exception as exc:
            logger.exception("Google Calendar event insert failed; falling back to SMTP/.ics")
            google_err = str(exc)
    else:
        google_err = ""

    if not settings.smtp_host or not settings.smtp_user or not settings.smtp_password:
        prefix = f"Google Calendar failed ({google_err}). " if google_err else ""
        return (
            False,
            f"{prefix}Invite saved at {ics_path}. Set CALENDAR_PROVIDER=google (with token.json or service account) or SMTP_* in .env to email invites.",
            str(ics_path),
        )

    msg = EmailMessage()
    msg["Subject"] = f"Calendar Invite: Yanolja cloud solution RMS Demo ({booking.meeting_date} {booking.meeting_time})"
    msg["From"] = organizer
    msg["To"] = booking.business_email
    msg.set_content(
        f"Hello {booking.name},\n\n"
        f"Thank you for scheduling a 20-minute Yanolja cloud solution RMS online demonstration for {booking.hotel_name}.\n"
        f"Date: {booking.meeting_date}\n"
        f"Time: {booking.meeting_time} ({settings.sales_rep_timezone})\n\n"
        "Please find the calendar invitation attached.\n\n"
        "Best regards,\nYanolja cloud solution Sales Team"
    )
    msg.add_attachment(
        ics_content.encode("utf-8"),
        maintype="text",
        subtype="calendar",
        filename=f"{booking.calendar_event_id}.ics",
        params={"method": "REQUEST"},
    )

    try:
        if settings.smtp_port == 465:
            with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=15) as server:
                server.login(settings.smtp_user, settings.smtp_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(settings.smtp_user, settings.smtp_password)
                server.send_message(msg)
        return True, f"Calendar invite emailed to {booking.business_email}.", str(ics_path)
    except Exception as exc:
        logger.exception("Failed to send calendar invite email")
        return False, f"Saved .ics locally at {ics_path}, but SMTP email failed: {exc}", str(ics_path)
