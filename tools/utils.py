import datetime

import pytz

DATE_TIME_FORMAT = "%Y-%m-%d %H:%M %Z"

# The chapter's timezone. Owner expirations are entered and displayed in this
# zone (the DB stores UTC, per the localize-at-the-edges discipline), and it is
# the zone readers of these pages are assumed to be in - see
# formatEventDateTime, which hides the zone abbreviation when it matches.
# Defined here rather than in forms.py so models can reach it without importing
# forms (forms imports models); forms re-exports it for its existing callers.
CHAPTER_TIMEZONE = "America/Chicago"


def _chapterNow() -> datetime.datetime:
    return datetime.datetime.now(pytz.timezone(CHAPTER_TIMEZONE))


def formatEventDateTime(localized: datetime.datetime, *, now: datetime.datetime = None) -> str:
    """A start time a human can read at a glance: "Mon, Jul 1 at 7:00 PM".

    DATE_TIME_FORMAT ("2027-03-14 19:00 CDT") is still what emails use; this is
    the on-page variant, where the weekday is the thing people scan for and a
    24-hour clock is a small tax on every row. Pass an ALREADY-LOCALIZED
    datetime (getStartLocalized()) - this function does no timezone conversion,
    so handing it a UTC value silently prints a UTC time labelled UTC.

    Two things are dropped when they carry no information, because a column
    that says the same thing on every row stops being read:

    * **The year**, when the event falls in the current year (in the chapter's
      timezone). Anything in another year - including a past event - keeps it,
      so "Jan 3" can never be silently last January.
    * **The zone abbreviation**, when the event's zone agrees with the
      chapter's for that instant. Austin events are overwhelmingly Central and
      the reader is assumed to be too, but the event form offers Eastern,
      Mountain and Pacific as well, so a non-Central event still prints "PDT"
      and stays unambiguous. Comparing the ABBREVIATION rather than the zone
      name is what makes this correct for rows stored as "America/Chicago"
      instead of the form's "US/Central" - same zone, two spellings, and both
      resolve to CST/CDT here.

    Pass ``now`` to pin the current year in tests.

    Built by hand rather than with a single strftime because the no-leading-
    zero hour directive is platform-specific ("%-I" on glibc, "%#I" on
    Windows) and this project develops on Windows and deploys on Linux.
    """
    reference = now if now is not None else _chapterNow()
    hour = localized.hour % 12 or 12

    datePart = f"{localized:%a, %b} {localized.day}"
    if localized.year != reference.year:
        datePart += f", {localized:%Y}"

    timePart = f"{hour}:{localized:%M %p}"
    abbreviation = localized.strftime("%Z")
    chapterAbbreviation = localized.astimezone(pytz.timezone(CHAPTER_TIMEZONE)).strftime("%Z")
    if abbreviation and abbreviation != chapterAbbreviation:
        timePart += f" {abbreviation}"

    return f"{datePart} at {timePart}"


def formatMinutes(totalMinutes: int) -> str:
    """A span of minutes as "1h 30m" / "45m" / "2h" / "2d 3h".

    Returns "" for a zero-length or backwards span rather than "0m" or a
    negative: rows predating the duration dropdown were built from a free end
    time that nothing validated against the start, so such rows exist, and
    inventing a plausible-looking duration for them hides the bad data.
    Callers decide what to show instead.

    Whole units are omitted when zero, so a two-hour event reads "2h", not
    "2h 0m". Spans of a day or more lead with a day count - the alternative
    for a weekend-long event is "51h 30m", which is technically hours and
    minutes and useless to read.
    """
    if totalMinutes <= 0:
        return ""
    days, remainder = divmod(totalMinutes, 24 * 60)
    hours, minutes = divmod(remainder, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    return " ".join(parts)


def durationMinutes(start: datetime.datetime, end: datetime.datetime) -> int:
    """Whole minutes between two datetimes; negative if end precedes start.

    Both arguments must be in the same timezone-awareness state, which is
    guaranteed by the callers (each pair is localized off the same row).
    """
    return int((end - start).total_seconds() // 60)


def formatDuration(start: datetime.datetime, end: datetime.datetime) -> str:
    """How long an event runs, as "1h 30m" / "45m" / "2h". See formatMinutes."""
    return formatMinutes(durationMinutes(start, end))


# Event length is picked from a dropdown rather than typed as a second
# datetime, and the step is 15 minutes because that is the only granularity
# Action Network's date picker can represent (forms._QUARTER_HOUR_MINUTES).
# With a quarter-hour start, every duration this dropdown offers lands the end
# on a boundary too, so a valid form can no longer produce a time AN has to
# round or refuse.
DURATION_STEP_MINUTES = 15
# Length is asked as two inputs - a free hours count and a minutes dropdown -
# rather than one combined dropdown. The hours side is deliberately UNCAPPED:
# a single list long enough to cover a weekend-long event is unusable for the
# 90-minute meeting that is the common case, and the old 12h ceiling silently
# made multi-day events uncreatable (they were only reachable by editing a row
# that predated the dropdown).
#
# The minutes side stays a dropdown, and stays on 15, because that is the only
# granularity Action Network's date picker can represent
# (forms._QUARTER_HOUR_MINUTES). With a quarter-hour start, every length these
# two inputs can express lands the end on a boundary too, so a valid form
# cannot produce a time AN has to round or refuse.
DEFAULT_DURATION_HOURS = 1
DEFAULT_DURATION_MINUTES_PART = 0


def durationMinuteChoices() -> list[tuple[int, str]]:
    """(minutes, label) pairs for the sub-hour half of the duration input.

    Includes 0 - "2h 0m" is a normal length, and without it every whole-hour
    event would have to be entered as something else.

    Labels are bare numbers, not "45m": the input sits beside a "minutes"
    label in the rendered row, so a unit inside each option reads "45m
    minutes".
    """
    return [
        (minutes, str(minutes))
        for minutes in range(0, 60, DURATION_STEP_MINUTES)
    ]


def splitDuration(totalMinutes: int) -> tuple[int, int]:
    """A span in minutes as the (hours, minutes) pair the two inputs hold.

    Hours are not wrapped at 24: a two-day event is 48h, not 2d 0h, because
    the hours input is a plain number with no day component beside it.

    A non-positive span (rows predating the duration input were built from a
    free end time that nothing validated) returns (0, 0) rather than a
    negative or an invented default - see EditEventForm, which lets such a row
    load so the rest of it stays editable, and makes the user set a real
    length before it will save.
    """
    if totalMinutes <= 0:
        return (0, 0)
    return divmod(totalMinutes, 60)


def defaultEventStart(*, now: datetime.datetime = None) -> datetime.datetime:
    """The naive wall time the create form opens on: the next quarter hour.

    Naive because that is what the datetime-local widget and
    convertToEventInfo both want - the zone comes from the form's separate
    timezone field, which defaults to the chapter's.

    Two things this is deliberately not. It is not ``datetime.now()``, which
    is what the create views used to pass: that seeded the picker with
    whatever minute the page happened to load on (":37"), and every event so
    created was a minute Action Network's picker cannot store. It is also not
    the SERVER's now - the box runs UTC, so ``datetime.now()`` was additionally
    five or six hours off the zone the form defaults to.

    Pass ``now`` to pin the clock in tests.
    """
    reference = (now if now is not None else _chapterNow()).replace(
        second=0, microsecond=0, tzinfo=None
    )
    overshoot = reference.minute % DURATION_STEP_MINUTES
    if overshoot == 0:
        return reference
    return reference + datetime.timedelta(minutes=DURATION_STEP_MINUTES - overshoot)
