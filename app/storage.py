import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, List, Optional

from app.models import CallbackRecord, CallRecord, DemoBooking, DncRecord


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class CampaignStorage:
    """SQLite-backed storage for outbound calls, demo bookings, callbacks, and DNC list."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS calls (
                    call_sid TEXT PRIMARY KEY,
                    phone_number TEXT NOT NULL,
                    hotel_name TEXT,
                    status TEXT NOT NULL,
                    outcome TEXT,
                    notes TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS demo_bookings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_sid TEXT NOT NULL,
                    name TEXT NOT NULL,
                    designation TEXT NOT NULL,
                    hotel_name TEXT NOT NULL,
                    business_email TEXT NOT NULL,
                    meeting_date TEXT NOT NULL,
                    meeting_time TEXT NOT NULL,
                    calendar_event_id TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS callbacks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_sid TEXT NOT NULL,
                    phone_number TEXT NOT NULL,
                    requested_time TEXT NOT NULL,
                    notes TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS do_not_call (
                    phone_number TEXT PRIMARY KEY,
                    reason TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )

    def create_or_update_call(
        self,
        call_sid: str,
        phone_number: str,
        status: str,
        hotel_name: Optional[str] = None,
        outcome: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT call_sid FROM calls WHERE call_sid = ?", (call_sid,)
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE calls
                    SET status = ?,
                        outcome = COALESCE(?, outcome),
                        notes = COALESCE(?, notes),
                        hotel_name = COALESCE(?, hotel_name),
                        updated_at = ?
                    WHERE call_sid = ?
                    """,
                    (status, outcome, notes, hotel_name, now, call_sid),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO calls (call_sid, phone_number, hotel_name, status, outcome, notes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (call_sid, phone_number, hotel_name, status, outcome, notes, now, now),
                )

    def get_call(self, call_sid: str) -> Optional[CallRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM calls WHERE call_sid = ?", (call_sid,)
            ).fetchone()
            if not row:
                return None
            return CallRecord(**dict(row))

    def list_calls(self) -> List[CallRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM calls ORDER BY created_at DESC"
            ).fetchall()
            return [CallRecord(**dict(r)) for r in rows]

    def add_demo_booking(self, booking: DemoBooking) -> DemoBooking:
        now = _utc_now_iso()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO demo_bookings (
                    call_sid, name, designation, hotel_name, business_email,
                    meeting_date, meeting_time, calendar_event_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    booking.call_sid,
                    booking.name,
                    booking.designation,
                    booking.hotel_name,
                    booking.business_email,
                    booking.meeting_date,
                    booking.meeting_time,
                    booking.calendar_event_id,
                    now,
                ),
            )
            booking.id = cursor.lastrowid
            booking.created_at = datetime.fromisoformat(now)
            return booking

    def list_demo_bookings(self) -> List[DemoBooking]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM demo_bookings ORDER BY created_at DESC"
            ).fetchall()
            return [DemoBooking(**dict(r)) for r in rows]

    def is_slot_booked(self, meeting_date: str, meeting_time: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM demo_bookings
                WHERE meeting_date = ? AND meeting_time = ?
                """,
                (meeting_date, meeting_time),
            ).fetchone()
            return row is not None

    def add_callback(
        self,
        call_sid: str,
        phone_number: str,
        requested_time: str,
        notes: Optional[str] = None,
    ) -> CallbackRecord:
        now = _utc_now_iso()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO callbacks (call_sid, phone_number, requested_time, notes, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (call_sid, phone_number, requested_time, notes, now),
            )
            return CallbackRecord(
                id=cursor.lastrowid,
                call_sid=call_sid,
                phone_number=phone_number,
                requested_time=requested_time,
                notes=notes,
                created_at=datetime.fromisoformat(now),
            )

    def list_callbacks(self) -> List[CallbackRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM callbacks ORDER BY created_at DESC"
            ).fetchall()
            return [CallbackRecord(**dict(r)) for r in rows]

    def add_dnc(self, phone_number: str, reason: Optional[str] = None) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO do_not_call (phone_number, reason, created_at)
                VALUES (?, ?, ?)
                """,
                (phone_number, reason, now),
            )

    def is_dnc(self, phone_number: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM do_not_call WHERE phone_number = ?",
                (phone_number,),
            ).fetchone()
            return row is not None

    def list_dnc(self) -> List[DncRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM do_not_call ORDER BY created_at DESC"
            ).fetchall()
            return [DncRecord(**dict(r)) for r in rows]
