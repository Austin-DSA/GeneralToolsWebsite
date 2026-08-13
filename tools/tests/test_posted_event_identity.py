"""PostedEvents carries what a later update or cancel needs.

Three things are pinned here, all of which were absent before this change:

1. eventType is stored. Without it the AN attendance-type dropdown cannot be
   re-selected on an edit, and PostedEvents.getEventInfo() could not be called
   at all (EventInfo requires eventType; the call omitted it, so any caller
   would have hit a TypeError - there simply were not any yet).
2. The Zoom meeting id and Google Calendar event id survive the publish. Both
   were produced by the integrations and then dropped, leaving only links.
3. A freshly published event is PUBLISHED, not cancelled.
"""
import datetime

from django.test import TestCase

from tools.EventAutomation import ActionNetworkAutomation
from tools.models import EventOwners, PostedEvents


def _makeEvent(**overrides) -> PostedEvents:
    now = datetime.datetime.now(datetime.UTC)
    fields = dict(
        title="Reading Group",
        start=now,
        end=now + datetime.timedelta(hours=1),
        timezone="America/Chicago",
        locationName="MonkeyWrench Books",
        streetAddress="110 N Loop Blvd E",
        city="Austin",
        state="TX",
        zip="78751",
        country="US",
        description="Chapter 4",
        instructions="Bring the book",
        dateCreated=now,
        datePublished=now,
        anManageLink="https://actionnetwork.org/events/reading-group/manage",
        anShareLink="https://actionnetwork.org/events/reading-group",
        gCalLink="https://www.google.com/calendar/event?eid=abc",
        zoomLink="https://us02web.zoom.us/j/1234567890",
        zoomAccount="events@austindsa.org",
        zoomRequired=True,
        reason="",
    )
    fields.update(overrides)
    return PostedEvents.objects.create(**fields)


class PostedEventIdentityTests(TestCase):
    def test_defaults_to_hybrid_and_published(self):
        event = _makeEvent()
        self.assertEqual(event.eventType, ActionNetworkAutomation.ANTypes.HYBRID)
        self.assertEqual(event.status, PostedEvents.Status.PUBLISHED)
        self.assertFalse(event.isCancelled())
        self.assertEqual(event.getStatusAsString(), "Published")

    def test_remote_ids_default_to_null_not_empty_string(self):
        # Null has to stay distinguishable from "" so the edit UI can tell
        # "we never captured this" from "there is genuinely no Zoom meeting".
        event = _makeEvent()
        self.assertIsNone(event.zoomMeetingId)
        self.assertIsNone(event.gCalEventId)

    def test_remote_ids_round_trip(self):
        event = _makeEvent(zoomMeetingId="1234567890", gCalEventId="abc123def456")
        event.refresh_from_db()
        self.assertEqual(event.zoomMeetingId, "1234567890")
        self.assertEqual(event.gCalEventId, "abc123def456")

    def test_cancelled_status_reads_back(self):
        event = _makeEvent(status=PostedEvents.Status.CANCELLED)
        self.assertTrue(event.isCancelled())
        self.assertEqual(event.getStatusAsString(), "Cancelled")

    def test_getEventInfo_no_longer_raises_and_carries_eventType(self):
        # Regression: getEventInfo() omitted the required eventType argument, so
        # calling it raised TypeError. It had no callers, which is the only
        # reason this was never hit.
        event = _makeEvent(eventType=ActionNetworkAutomation.ANTypes.IN_PERSON)
        eventInfo = event.getEventInfo()
        self.assertEqual(eventInfo.eventType, ActionNetworkAutomation.ANTypes.IN_PERSON)
        self.assertEqual(eventInfo.title, "Reading Group")
        self.assertEqual(eventInfo.zoomRequired, True)
