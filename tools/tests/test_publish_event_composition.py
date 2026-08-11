"""EventAutomationDriver.publishEvent actually composing AN instructions and
gCal description through tools.EventAutomation.eventText.

test_publish_task.py (and everything else that reaches publishEventJob)
always patches EventAutomationDriver.publishEvent wholesale, so the
composition call sites inside publishEvent itself are never exercised
anywhere else in the suite - test_event_text.py proves the compose functions
are correct in isolation, but not that the driver actually calls them with
the right values. This module runs publishEvent for real; only the three
external clients (Zoom, Action Network, Google Calendar) are mocked, at the
class/classmethod bindings the driver imports.
"""
import datetime
from unittest import mock

from django.test import TestCase

from tools.EventAutomation import ActionNetworkAutomation, EventAutomationDriver, GoogleCalendarAPI, ZoomAPI, eventText
from tools.timezones import DateTimeWithAcceptedTimeZone

FUTURE_START = DateTimeWithAcceptedTimeZone(wallTime=datetime.datetime(2030, 7, 1, 18, 0), zoneName="America/Chicago")
FUTURE_END = DateTimeWithAcceptedTimeZone(wallTime=datetime.datetime(2030, 7, 1, 19, 0), zoneName="America/Chicago")


def makeEventInfo(**overrides):
    fields = dict(
        title="Reading Group",
        eventType=ActionNetworkAutomation.ANTypes.HYBRID,
        start=FUTURE_START,
        end=FUTURE_END,
        locationName="Little Walnut Creek Library",
        streetAddress="835 W Rundberg Ln",
        city="Austin",
        state="TX",
        zip="78758",
        description="Chapter reading group",
        instructions="Look for the red banner",
        country="US",
        zoomRequired=True,
    )
    fields.update(overrides)
    return EventAutomationDriver.EventInfo(**fields)


def makeConfig():
    return EventAutomationDriver.Config(
        zoomConfig=ZoomAPI.ZoomConfig(accountId="a", clientId="b", clientSecret="c"),
        anConfig=ActionNetworkAutomation.ANAutomatorConfig(email="e@austindsa.org", password="p"),
        gCalConfig=GoogleCalendarAPI.GoogleCalendarConfig(
            serviceKeyPath="key.json", calendarId="cal@group.calendar.google.com", delegateAccount="d@austindsa.org",
        ),
    )


class PublishEventComposesTextTests(TestCase):
    def setUp(self):
        self.zoomUser = ZoomAPI.ZoomUser(email="events@austindsa.org", id="u1", status="active")

    def runPublish(self, eventInfo, zoomLink="https://us02web.zoom.us/j/111", anShareLink="https://actionnetwork.org/events/x"):
        """Run the real publishEvent with only the three external clients
        stubbed, at the exact bindings EventAutomationDriver imports them
        through (ZoomAPI.ZoomAPI, GoogleCalendarAPI.GoogleCalendarAPI,
        ActionNetworkAutomation.ANAutomator.createEvent)."""
        with mock.patch("tools.EventAutomation.EventAutomationDriver.ZoomAPI.ZoomAPI") as MockZoomAPI, \
             mock.patch("tools.EventAutomation.EventAutomationDriver.GoogleCalendarAPI.GoogleCalendarAPI") as MockGCalAPI, \
             mock.patch("tools.EventAutomation.EventAutomationDriver.ActionNetworkAutomation.ANAutomator.createEvent") as createEvent:
            zoomApi = MockZoomAPI.return_value
            zoomApi.getAccountsAndAvailablilityForTime.return_value = [(self.zoomUser, [])]
            zoomApi.createMeeting.return_value = (zoomLink, 999)

            gCalApi = MockGCalAPI.return_value
            gCalApi.findConflicts.return_value = []
            gCalApi.createEvent.return_value = ("gcalEvt1", "https://calendar.google.com/x")

            createEvent.return_value = ActionNetworkAutomation.EventConfirmationInfo(
                manageLink="https://actionnetwork.org/events/x/manage",
                directLink=anShareLink,
            )

            result = EventAutomationDriver.publishEvent(eventInfo, makeConfig())
        return result, createEvent, gCalApi

    def test_an_instructions_get_the_zoom_link_the_driver_actually_used(self):
        eventInfo = makeEventInfo(instructions="Look for the red banner")
        result, createEvent, _ = self.runPublish(eventInfo, zoomLink="https://us02web.zoom.us/j/111")

        self.assertEqual(result.type, EventAutomationDriver.Result.ResultType.PUBLISHED)
        sentInstructions = createEvent.call_args.kwargs["eventInfo"].insturctions
        self.assertEqual(
            sentInstructions,
            eventText.composeInstructions("Look for the red banner", "https://us02web.zoom.us/j/111", True),
        )

    def test_gcal_description_gets_the_an_share_link_the_driver_actually_used(self):
        eventInfo = makeEventInfo(description="Chapter reading group")
        _, _, gCalApi = self.runPublish(eventInfo, anShareLink="https://actionnetwork.org/events/x")

        sentEvent = gCalApi.createEvent.call_args.args[0]
        self.assertEqual(
            sentEvent.description,
            eventText.composeDescription("Chapter reading group", "https://actionnetwork.org/events/x"),
        )

    def test_no_zoom_required_sends_the_raw_instructions_with_no_zoom_line_at_all(self):
        eventInfo = makeEventInfo(zoomRequired=False, instructions="Meet outside")
        result, createEvent, _ = self.runPublish(eventInfo)

        self.assertEqual(result.type, EventAutomationDriver.Result.ResultType.PUBLISHED)
        sentInstructions = createEvent.call_args.kwargs["eventInfo"].insturctions
        self.assertEqual(sentInstructions, "Meet outside")
        self.assertNotIn("Zoom:", sentInstructions)

    def test_reschedule_to_a_different_zoom_account_composes_the_new_link_never_a_stale_one(self):
        # S4.4b: a reschedule can move the meeting to a different Zoom account,
        # which changes the join URL. Two independent publishEvent runs (as if
        # the driver were invoked once at create time and once after a
        # reschedule) must each compose with whatever link THAT run's
        # createMeeting returned - proving there is no cached/stale link
        # leaking across calls.
        eventInfo = makeEventInfo(instructions="Same body both times")

        _, firstCreateEvent, _ = self.runPublish(eventInfo, zoomLink="https://us02web.zoom.us/j/111")
        firstInstructions = firstCreateEvent.call_args.kwargs["eventInfo"].insturctions

        _, secondCreateEvent, _ = self.runPublish(eventInfo, zoomLink="https://us02web.zoom.us/j/222")
        secondInstructions = secondCreateEvent.call_args.kwargs["eventInfo"].insturctions

        self.assertIn("https://us02web.zoom.us/j/111", firstInstructions)
        self.assertIn("https://us02web.zoom.us/j/222", secondInstructions)
        self.assertNotIn("https://us02web.zoom.us/j/111", secondInstructions)
