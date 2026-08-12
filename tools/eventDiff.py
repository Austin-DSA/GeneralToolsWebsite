"""Field-level diff between a stored PostedEvents row and a freshly submitted
EventInfo, plus which external systems each changed field touches.

Pure: no DB writes, no DB queries beyond attributes already loaded on the
passed-in ``event``, and no network calls. Feeds the edit "confirm your
changes" preview screen (tools/eventViews.py) and is unit-tested
independently of any view or model save.

The field -> system mapping below is not a guess - it mirrors exactly what
EventAutomationDriver.publishEvent sends to each of the three integrations
(the single place all three systems are written). Each entry cites the
publishEvent line(s) it was checked against; if those call sites ever change
what they read off EventInfo, this mapping has silently drifted and must be
re-verified against the same lines.
"""
import dataclasses

from .forms import acceptedZoneFor
from .timezones import DateTimeWithAcceptedTimeZone

# Action Network's EventInfo (EventAutomationDriver.py ~191-206) receives
# title, start/end, locationName, streetAddress/city/state/zip, description,
# country, and a composed instructions string - i.e. everything. Google
# Calendar's Event (~212-219) receives only title, start/end, a composed
# description, and a location STRING built from streetAddress/city/state/zip
# alone (NOT locationName - :218 never reads eventInfo.locationName). Zoom's
# createMeeting (~172-177) receives only title (as the meeting topic) and the
# start/duration derived from start and end. Nothing reaches Zoom that isn't
# title or time.
AN = "Action Network"
ZOOM = "Zoom"
GCAL = "Google Calendar"

# systemsTouched()'s stable output order. Deliberately its own order, not the
# same as any individual FieldChange.systems list above (those follow the
# field-by-field mapping table in the plan) - this is just the fixed order
# the preview screen wants the three system badges rendered in.
_SYSTEMS_TOUCHED_ORDER = (AN, ZOOM, GCAL)


@dataclasses.dataclass
class FieldChange:
    label: str          # human label, e.g. "Time"
    oldValue: str        # already formatted for display
    newValue: str
    systems: list       # e.g. ["Action Network", "Google Calendar", "Zoom"]


def _normalize(value) -> str:
    """String-normalize for COMPARISON and display only.

    A model CharField and an EventInfo attribute can disagree in type without
    disagreeing in substance: PostedEvents.zip is a CharField (string),
    EventInfo.zip may be an int (NewEventForm's zipcode is an IntegerField) or
    a string, depending on how the caller built it. None (never captured) and
    "" (captured as empty) must also compare equal - a blank optional field
    round-tripping through a form should never look like an edit.
    """
    if value is None:
        return ""
    return str(value).strip()


def _formatRange(start: DateTimeWithAcceptedTimeZone, end: DateTimeWithAcceptedTimeZone) -> str:
    """A readable localized range including the zone, e.g.
    "2030-07-01 18:00 - 19:00 (America/Chicago)". A user rescheduling thinks
    in terms of "the time", not three separate fields - see _timeChanged."""
    return f"{start.wallTime.strftime('%Y-%m-%d %H:%M')} - {end.wallTime.strftime('%Y-%m-%d %H:%M')} ({start.zoneName})"


def _oldTimeRange(event) -> tuple:
    """The stored event's start/end as DateTimeWithAcceptedTimeZone, built the
    same way PostedEvents.getEventInfo() does - reads already-loaded
    attributes only, no query."""
    start = DateTimeWithAcceptedTimeZone(
        wallTime=event.getStartLocalized().replace(tzinfo=None), zoneName=event.timezone,
    )
    end = DateTimeWithAcceptedTimeZone(
        wallTime=event.getEndLocalized().replace(tzinfo=None), zoneName=event.timezone,
    )
    return start, end


def _timeChanged(event, eventInfo) -> bool:
    """Compares the actual instants and the zone name, not formatted strings
    (a wall-time string comparison would miss a same-wall-time-different-zone
    edit, and a naive instant-only comparison would miss a same-instant-
    different-zone one - AN/Zoom/gCal all care about the zone, not just the
    UTC instant, because that's what they render back to attendees).

    The zone comparison runs through acceptedZoneFor (tools/forms.py) rather
    than a raw string ==: PostedEvents.timezone may be stored as an IANA name
    (e.g. "America/Chicago") while eventInfo.start.zoneName is always one of
    NewEventForm's four accepted aliases (e.g. "US/Central") - same zone, two
    spellings. Comparing the raw strings would report a phantom "Time
    changed" on every untouched event whose stored zone happens to be spelled
    the IANA way, pushing a pointless write to all three systems. Falls back
    to the raw stored value if it's unmappable, so an unresolvable zone still
    reads as "changed" rather than silently comparing equal to anything.
    """
    oldStart = event.getStartLocalized()
    oldEnd = event.getEndLocalized()
    oldZone = acceptedZoneFor(event.timezone) or event.timezone
    return (
        oldStart != eventInfo.start.utc()
        or oldEnd != eventInfo.end.utc()
        or oldZone != eventInfo.start.zoneName
    )


# (label, model attribute, EventInfo attribute, systems touched, publishEvent citation)
# Order here is the location-field display order used below: locationName,
# then the street/city/state/zip/country group, matching the order
# publishEvent itself passes them to ActionNetworkAutomation.EventInfo.
_LOCATION_FIELD_SPECS = (
    ("Location name", "locationName", "locationName", [AN]),                # :196 only - gCal's location string (:218) never reads this
    ("Street address", "streetAddress", "streetAddress", [AN, GCAL]),       # :197 (AN), :218 (gCal location string)
    ("City", "city", "city", [AN, GCAL]),                                   # :198, :218
    ("State", "state", "state", [AN, GCAL]),                                # :199, :218
    ("Zip code", "zip", "zip", [AN, GCAL]),                                 # :200, :218
    ("Country", "country", "country", [AN]),                                # :202 only - GoogleCalendarAPI.Event has no country field
)


def diffEvent(event, eventInfo) -> list:
    """What changed between the stored ``event`` (a PostedEvents instance -
    attributes read only, never saved or queried) and a freshly submitted
    ``eventInfo`` (an EventAutomationDriver.EventInfo, e.g. from
    EditEventForm.convertToEventInfo()). Returns only fields that actually
    differ, title first, then time, then location fields, then description/
    instructions - the order the preview screen displays them in."""
    changes = []

    if _normalize(event.title) != _normalize(eventInfo.title):
        changes.append(FieldChange(
            label="Title",
            oldValue=_normalize(event.title),
            newValue=_normalize(eventInfo.title),
            # :193 (AN), :214 (gCal), :173 (Zoom meeting topic)
            systems=[AN, GCAL, ZOOM],
        ))

    if _timeChanged(event, eventInfo):
        oldStart, oldEnd = _oldTimeRange(event)
        changes.append(FieldChange(
            label="Time",
            oldValue=_formatRange(oldStart, oldEnd),
            newValue=_formatRange(eventInfo.start, eventInfo.end),
            # :194-195 (AN), :215-216 (gCal), :174-175 (Zoom start/duration)
            systems=[AN, GCAL, ZOOM],
        ))

    for label, modelAttr, eventInfoAttr, systems in _LOCATION_FIELD_SPECS:
        oldValue = getattr(event, modelAttr)
        newValue = getattr(eventInfo, eventInfoAttr)
        if _normalize(oldValue) != _normalize(newValue):
            changes.append(FieldChange(
                label=label,
                oldValue=_normalize(oldValue),
                newValue=_normalize(newValue),
                systems=list(systems),
            ))

    if _normalize(event.description) != _normalize(eventInfo.description):
        changes.append(FieldChange(
            label="Description",
            oldValue=_normalize(event.description),
            newValue=_normalize(eventInfo.description),
            systems=[AN, GCAL],  # :201 (AN, raw), :217 (gCal, composed with the AN share link)
        ))

    if _normalize(event.instructions) != _normalize(eventInfo.instructions):
        changes.append(FieldChange(
            label="Instructions",
            oldValue=_normalize(event.instructions),
            newValue=_normalize(eventInfo.instructions),
            systems=[AN],  # :203 - composed into AN's instructions field only, never passed to GoogleCalendarAPI.Event
        ))

    return changes


def systemsTouched(changes) -> list:
    """The union of every changed field's systems, in the stable display
    order Action Network, Zoom, Google Calendar."""
    touched = {system for change in changes for system in change.systems}
    return [system for system in _SYSTEMS_TOUCHED_ORDER if system in touched]
