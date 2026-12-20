from datetime import datetime
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field


class CallOutcome(str, Enum):
    DEMO_SCHEDULED = "demo_scheduled"
    CALLBACK_REQUESTED = "callback_requested"
    NOT_INTERESTED = "not_interested"
    DO_NOT_CALL = "do_not_call"
    WRONG_CONTACT = "wrong_contact"
    NO_ANSWER = "no_answer"
    IN_PROGRESS = "in_progress"


class OutboundCallRequest(BaseModel):
    to_number: str = Field(..., description="Prospect hotel phone number in E.164 format")
    hotel_name: Optional[str] = Field(None, description="Optional hotel name for context")
    contact_name: Optional[str] = Field(None, description="Optional contact name if known")


class OutboundCallResponse(BaseModel):
    call_sid: str
    to_number: str
    status: str


class CallRecord(BaseModel):
    call_sid: str
    phone_number: str
    hotel_name: Optional[str] = None
    status: str
    outcome: Optional[str] = None
    notes: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class DemoBooking(BaseModel):
    id: Optional[int] = None
    call_sid: str
    name: str
    designation: str
    hotel_name: str
    business_email: str
    meeting_date: str
    meeting_time: str
    calendar_event_id: str
    created_at: Optional[datetime] = None


class CallbackRecord(BaseModel):
    id: Optional[int] = None
    call_sid: str
    phone_number: str
    requested_time: str
    notes: Optional[str] = None
    created_at: Optional[datetime] = None


class DncRecord(BaseModel):
    phone_number: str
    reason: Optional[str] = None
    created_at: datetime
