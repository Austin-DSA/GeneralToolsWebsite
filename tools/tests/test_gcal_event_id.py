"""GoogleCalendarAPI hands back the created event's id, not just its link.

createEvent used to return only htmlLink, so the id Google had already sent was
discarded at the client boundary and nothing downstream could update or delete
the calendar entry. The rest of the suite patches publishEvent wholesale and
never reaches this client, so without these tests the change is unexercised.

GoogleCalendarAPI.__init__ reads a service-key file off disk and refreshes
credentials over the network, so it is bypassed here rather than faked - these
tests are about the request/response mapping, not about auth.
"""
import datetime
from unittest.mock import MagicMock, patch

from django.test import TestCase

from tools.EventAutomation.GoogleCalendarAPI import (
    Constants,
    Event,
    GoogleCalendarAPI,
    GoogleCalendarConfig,
)
from tools.timezones import DateTimeWithAcceptedTimeZone


def _event() -> Event:
    start = DateTimeWithAcceptedTimeZone(
        wallTime=datetime.datetime(2030, 7, 1, 18, 0), zoneName="America/Chicago"
    )
    end = DateTimeWithAcceptedTimeZone(
        wallTime=datetime.datetime(2030, 7, 1, 19, 0), zoneName="America/Chicago"
    )
    return Event(
        title="Reading Group",
        start=start,
        end=end,
        description="Chapter 4",
        location="110 N Loop Blvd E, Austin, TX 78751",
    )


def _apiWithFakeService(response: dict) -> tuple[GoogleCalendarAPI, MagicMock]:
    """A GoogleCalendarAPI whose discovery service is a mock returning `response`."""
    api = object.__new__(GoogleCalendarAPI)
    api.config = GoogleCalendarConfig(
        serviceKeyPath="unused", calendarId="cal@group.calendar.google.com",
        delegateAccount="events@austindsa.org",
    )
    api.delegatedCreds = MagicMock()

    service = MagicMock()
    service.events.return_value.insert.return_value.execute.return_value = response
    build = MagicMock()
    build.return_value.__enter__.return_value = service
    build.return_value.__exit__.return_value = False
    return api, build


class FromApiDictTests(TestCase):
    def test_reads_the_id_when_present(self):
        parsed = Event.fromApiDict({
            Constants.EventKeys.TITLE: "Reading Group",
            Constants.EventKeys.START: {"dateTime": "2030-07-01T18:00:00", "timeZone": "America/Chicago"},
            Constants.EventKeys.END: {"dateTime": "2030-07-01T19:00:00", "timeZone": "America/Chicago"},
            Constants.EventKeys.LINK: "https://www.google.com/calendar/event?eid=abc",
            Constants.EventKeys.ID: "evt123",
        })
        self.assertEqual(parsed.id, "evt123")
        self.assertEqual(parsed.link, "https://www.google.com/calendar/event?eid=abc")

    def test_id_is_none_when_absent(self):
        parsed = Event.fromApiDict({
            Constants.EventKeys.TITLE: "Reading Group",
            Constants.EventKeys.START: {"dateTime": "2030-07-01T18:00:00", "timeZone": "America/Chicago"},
            Constants.EventKeys.END: {"dateTime": "2030-07-01T19:00:00", "timeZone": "America/Chicago"},
        })
        self.assertIsNone(parsed.id)

    def test_id_is_not_sent_back_to_the_api(self):
        # id is system-generated and read-only; including it in a create body
        # would be rejected.
        body = _event().toApiDict()
        self.assertNotIn(Constants.EventKeys.ID, body)


class CreateEventTests(TestCase):
    def test_returns_id_and_link(self):
        api, build = _apiWithFakeService({
            Constants.EventKeys.TITLE: "Reading Group",
            Constants.EventKeys.START: {"dateTime": "2030-07-01T18:00:00", "timeZone": "America/Chicago"},
            Constants.EventKeys.END: {"dateTime": "2030-07-01T19:00:00", "timeZone": "America/Chicago"},
            Constants.EventKeys.LINK: "https://www.google.com/calendar/event?eid=abc",
            Constants.EventKeys.ID: "evt123",
        })
        with patch("googleapiclient.discovery.build", build):
            eventId, link = api.createEvent(_event())

        self.assertEqual(eventId, "evt123")
        self.assertEqual(link, "https://www.google.com/calendar/event?eid=abc")

    def test_returns_none_id_when_google_omits_it(self):
        # Degrade to "we could not capture this" rather than raising - the row
        # is still worth writing, it just will not be editable.
        api, build = _apiWithFakeService({
            Constants.EventKeys.TITLE: "Reading Group",
            Constants.EventKeys.START: {"dateTime": "2030-07-01T18:00:00", "timeZone": "America/Chicago"},
            Constants.EventKeys.END: {"dateTime": "2030-07-01T19:00:00", "timeZone": "America/Chicago"},
            Constants.EventKeys.LINK: "https://www.google.com/calendar/event?eid=abc",
        })
        with patch("googleapiclient.discovery.build", build):
            eventId, link = api.createEvent(_event())

        self.assertIsNone(eventId)
        self.assertEqual(link, "https://www.google.com/calendar/event?eid=abc")
