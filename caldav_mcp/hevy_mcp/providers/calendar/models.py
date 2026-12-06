from datetime import date, datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class CalendarInfo(BaseModel):
    id: str
    name: str


class Calendars(BaseModel):
    calendars: list[CalendarInfo]


class CalendarEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str
    uid: str
    title: str
    start: datetime | date
    end: datetime | date
    calendar: CalendarInfo
    location: str | None = None
    description: str | None = None
    all_day: bool
    floating: bool = Field(default=False, description="True for offset-free RFC 5545 floating DATE-TIME; start/end are local wall-clock values, not instants.")


class Events(BaseModel):
    events: list[CalendarEvent]


class TimezoneObservance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dtstart: str | None = None
    tzoffsetfrom: str | None = None
    tzoffsetto: str | None = None
    rrule: str | None = None
    rdate: list[str] = []
    rdate_truncated: bool = False


class TimezoneDiagnostic(BaseModel):
    model_config = ConfigDict(extra="forbid")
    present: bool
    parse_status: Literal["absent", "invalid", "parsed"]
    validation_status: Literal["not_checked", "invalid_structure", "invalid_definition", "valid_definition"]
    tzid: str | None = None
    standard: list[TimezoneObservance] = []
    daylight: list[TimezoneObservance] = []
    observances_truncated: bool = False
