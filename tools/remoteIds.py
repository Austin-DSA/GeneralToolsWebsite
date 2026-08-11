"""Recovering stable remote identifiers from the links we already stored.

Until now the publish path kept only human-facing links (a Zoom join URL, a
Google Calendar htmlLink). Those are enough to show someone an event but not to
update or cancel it, which needs the underlying object id.

Going forward the ids are captured at publish time straight from the API
responses. These parsers exist for the rows published before that, and are kept
as importable functions rather than inlined into the backfill migration so they
can be tested against the shapes real rows actually hold.

Every parser is total: anything unrecognised returns None rather than raising or
guessing. A null id means "we could not recover this", which the edit UI must
surface as "this event cannot be edited" instead of acting on a wrong target.
"""

import base64
import binascii
import logging
import re
import urllib.parse

logger = logging.getLogger(__name__)


# Zoom join URLs are https://<vanity>.zoom.us/j/<meetingId>[?pwd=...]. The
# meeting id is all-digits; the /j/ segment is what distinguishes a join URL
# from the /s/ (start, host-only) and /my/ (personal room) forms, neither of
# which carries a numeric meeting id we could use.
_ZOOM_JOIN_URL = re.compile(r"/j/(\d+)")


def zoomMeetingIdFromJoinUrl(joinUrl: str | None) -> str | None:
    """Pull the numeric meeting id out of a stored Zoom join URL."""
    if not joinUrl:
        return None
    match = _ZOOM_JOIN_URL.search(joinUrl)
    if match is None:
        logger.info("remoteIds: no /j/<id> segment in Zoom link, cannot recover id")
        return None
    return match.group(1)


def gCalEventIdFromHtmlLink(htmlLink: str | None) -> str | None:
    """Pull the event id out of a stored Google Calendar htmlLink.

    The htmlLink carries an ``eid`` query parameter: base64url of the string
    ``"<eventId> <calendarId>"``. Google omits the ``=`` padding, so it has to be
    re-added before decoding. Only the first space-separated token is the event
    id; the remainder is the calendar it lives on, which we already know from
    config and deliberately ignore here.
    """
    if not htmlLink:
        return None

    query = urllib.parse.urlparse(htmlLink).query
    eid = urllib.parse.parse_qs(query).get("eid", [None])[0]
    if not eid:
        logger.info("remoteIds: no eid parameter on gCal link, cannot recover id")
        return None

    # base64url with padding stripped - restore it to a multiple of 4.
    padded = eid + "=" * (-len(eid) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded).decode("utf-8", "strict")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        logger.info("remoteIds: gCal eid did not decode as base64url utf-8")
        return None

    eventId = decoded.split(" ", 1)[0].strip()
    if not eventId:
        logger.info("remoteIds: gCal eid decoded to an empty event id")
        return None
    return eventId
