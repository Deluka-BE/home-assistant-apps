from datetime import date, datetime
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema


# RFC 5545 floating values have no offset, so RFC 3339's date-time format
# cannot describe them. Extend only the advertised schema; keep Python values
# and Pydantic parsing/serialization unchanged, without assigning a timezone.
CalendarTime = Annotated[datetime | date, WithJsonSchema({
    'anyOf': [
        {'type': 'string', 'format': 'date-time'},
        {'type': 'string', 'format': 'date'},
        {'type': 'string', 'description': 'Floating local datetime without a timezone offset.',
         'pattern': r'^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T'
                    r'([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]{1,6})?$'},
    ],
})]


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
    start: CalendarTime
    end: CalendarTime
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
