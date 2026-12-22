from dataclasses import dataclass
from datetime import datetime
from typing import List
import uuid

from app.config import settings
from app.google_calendar import check_google_freebusy, is_google_calendar_configured
from app.models import DemoBooking
from app.storage import CampaignStorage


DEFAULT_AVAILABLE_SLOTS = ["09:00", "10:00", "11:00", "14:00", "15:00", "16:00"]


@dataclass
class AvailabilityResult:
    available: bool
    requested_date: str
    requested_time: str
    suggested_slots: List[str]
    message: str


class CalendarService:
    """Checks sales representative availability and books 20-minute Yanolja cloud solution RMS demos."""

    def __init__(self, storage: CampaignStorage, timezone_name: str = "UTC") -> None:
        self.storage = storage
        self.timezone_name = timezone_name

    def check_availability(self, meeting_date: str, meeting_time: str) -> AvailabilityResult:
        """Validate date/time format, business hours (Mon-Fri), and existing bookings."""
        try:
            parsed_date = datetime.strptime(meeting_date, "%Y-%m-%d").date()
        except ValueError:
            return AvailabilityResult(
                available=False,
                requested_date=meeting_date,
                requested_time=meeting_time,
                suggested_slots=[],
                message="Invalid date format. Please use YYYY-MM-DD.",
            )

        if parsed_date.weekday() >= 5:
            return AvailabilityResult(
                available=False,
                requested_date=meeting_date,
                requested_time=meeting_time,
                suggested_slots=[],
                message="Sales demonstrations are available Monday through Friday.",
            )

        normalized_time = meeting_time.strip()
        is_booked = self.storage.is_slot_booked(meeting_date, normalized_time)
        if not is_booked and settings.calendar_provider == "google" and is_google_calendar_configured():
            try:
                is_free = check_google_freebusy(
                    meeting_date=meeting_date,
                    meeting_time=normalized_time,
                    timezone_name=self.timezone_name,
                )
                is_booked = not is_free
            except Exception:
                pass
        open_slots = [
            slot for slot in DEFAULT_AVAILABLE_SLOTS
            if not self.storage.is_slot_booked(meeting_date, slot)
        ]

        if is_booked:
            return AvailabilityResult(
                available=False,
                requested_date=meeting_date,
                requested_time=normalized_time,
                suggested_slots=open_slots,
                message=(
                    f"The {normalized_time} slot on {meeting_date} is already booked. "
                    f"Available times on {meeting_date}: {', '.join(open_slots) or 'none'}."
                ),
            )

        return AvailabilityResult(
            available=True,
            requested_date=meeting_date,
            requested_time=normalized_time,
            suggested_slots=open_slots,
            message=f"Slot {meeting_date} at {normalized_time} ({self.timezone_name}) is available.",
        )

    def book_demo(
        self,
        call_sid: str,
        name: str,
        designation: str,
        hotel_name: str,
        business_email: str,
        meeting_date: str,
        meeting_time: str,
    ) -> DemoBooking:
        """Check availability and persist the 20-minute demo booking."""
        availability = self.check_availability(meeting_date, meeting_time)
        if not availability.available:
            raise ValueError(availability.message)

        event_id = f"lh-demo-{uuid.uuid4().hex[:10]}"
        booking = DemoBooking(
            call_sid=call_sid,
            name=name.strip(),
            designation=designation.strip(),
            hotel_name=hotel_name.strip(),
            business_email=business_email.strip(),
            meeting_date=meeting_date.strip(),
            meeting_time=meeting_time.strip(),
            calendar_event_id=event_id,
        )
        return self.storage.add_demo_booking(booking)
