"""Recovering Zoom / Google Calendar ids from the links stored on PostedEvents.

These parsers back the 0012 backfill, which is the only chance old rows get to
become editable. The property that matters most is not "it parses the happy
path" but "it returns None rather than a wrong id" - a plausible-but-wrong id
would point a later update or cancel at somebody else's remote object.
"""
import base64

from django.test import TestCase

from tools.remoteIds import gCalEventIdFromHtmlLink, zoomMeetingIdFromJoinUrl


def _eid(eventId: str, calendarId: str) -> str:
    """Build an eid the way Google does: base64url of "<eventId> <calendarId>",
    with the padding stripped."""
    raw = f"{eventId} {calendarId}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


class ZoomMeetingIdTests(TestCase):
    def test_extracts_id_from_plain_join_url(self):
        self.assertEqual(
            zoomMeetingIdFromJoinUrl("https://zoom.us/j/1234567890"),
            "1234567890",
        )

    def test_extracts_id_from_vanity_subdomain_with_password(self):
        self.assertEqual(
            zoomMeetingIdFromJoinUrl("https://us02web.zoom.us/j/89227431105?pwd=Zm9vYmFy"),
            "89227431105",
        )

    def test_returns_none_for_empty_or_missing_link(self):
        # zoomRequired=False rows store "" - a null id is the truth there, not a gap.
        self.assertIsNone(zoomMeetingIdFromJoinUrl(""))
        self.assertIsNone(zoomMeetingIdFromJoinUrl(None))

    def test_returns_none_for_personal_room_and_start_urls(self):
        # /my/ and /s/ carry no usable numeric meeting id. Refusing beats guessing.
        self.assertIsNone(zoomMeetingIdFromJoinUrl("https://zoom.us/my/austindsa"))
        self.assertIsNone(zoomMeetingIdFromJoinUrl("https://zoom.us/s/austindsa"))

    def test_returns_none_for_unrelated_url(self):
        self.assertIsNone(zoomMeetingIdFromJoinUrl("https://actionnetwork.org/events/x"))


class GCalEventIdTests(TestCase):
    def test_extracts_event_id_from_real_shaped_eid(self):
        eid = _eid("abc123def456", "austindsa.org_9f8@group.calendar.google.com")
        link = f"https://www.google.com/calendar/event?eid={eid}"
        self.assertEqual(gCalEventIdFromHtmlLink(link), "abc123def456")

    def test_handles_every_padding_length(self):
        # Google strips the "=" padding; ids vary in length so all three
        # re-padding cases have to work, not just the one a sample happened to hit.
        for eventId in ("a", "ab", "abc", "abcd", "abcde"):
            with self.subTest(eventId=eventId):
                eid = _eid(eventId, "cal@group.calendar.google.com")
                link = f"https://www.google.com/calendar/event?eid={eid}"
                self.assertEqual(gCalEventIdFromHtmlLink(link), eventId)

    def test_ignores_other_query_parameters(self):
        eid = _eid("evt42", "cal@group.calendar.google.com")
        link = f"https://www.google.com/calendar/event?ctz=America/Chicago&eid={eid}&pli=1"
        self.assertEqual(gCalEventIdFromHtmlLink(link), "evt42")

    def test_returns_none_when_there_is_no_eid(self):
        # What the DEMO_MODE stub writes - a bare calendar URL with nothing to parse.
        self.assertIsNone(
            gCalEventIdFromHtmlLink("https://calendar.google.com/calendar/u/0/r/eventedit")
        )

    def test_returns_none_for_empty_or_missing_link(self):
        self.assertIsNone(gCalEventIdFromHtmlLink(""))
        self.assertIsNone(gCalEventIdFromHtmlLink(None))

    def test_returns_none_for_eid_that_is_not_base64(self):
        # Seeded demo rows carry eid=demo0 and friends. These must NOT parse into
        # something that looks like a usable id.
        for junk in ("demo0", "demo1", "!!!!", "a b c"):
            with self.subTest(eid=junk):
                self.assertIsNone(
                    gCalEventIdFromHtmlLink(f"https://calendar.google.com/calendar/event?eid={junk}")
                )

    def test_returns_none_when_decoded_event_id_is_empty(self):
        eid = base64.urlsafe_b64encode(b" cal@group.calendar.google.com").decode().rstrip("=")
        self.assertIsNone(
            gCalEventIdFromHtmlLink(f"https://calendar.google.com/calendar/event?eid={eid}")
        )
