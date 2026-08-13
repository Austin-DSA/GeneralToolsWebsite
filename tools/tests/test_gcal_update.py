"""GoogleCalendarAPI.updateEvent / deleteEvent: field-level PATCH semantics
and an idempotent delete.

Google's events().patch() already leaves omitted keys untouched server-side -
the risk lives entirely on our side of the call. A body assembled from
Event.toApiDict() (the create-body builder) would send every field on every
update, silently reverting whatever an organiser last changed directly in
Google Calendar since Echo last wrote this event. That is the exact trap
CLAUDE.md §4.5 calls out, and it is why updateEvent does NOT call
toApiDict() - every test in UpdateEventBodyTests is checking the same
property: the body sent to patch() contains exactly the fields the caller
passed, no more.

GoogleCalendarAPI.__init__ reads a service-key file off disk and refreshes
credentials over the network, so it is bypassed the same way
test_gcal_event_id.py does it: object.__new__ plus a mocked discovery
service.
"""
import datetime
from unittest.mock import MagicMock, patch

import googleapiclient.errors
from django.test import TestCase

from tools.EventAutomation.GoogleCalendarAPI import (
    Constants,
    GoogleCalendarAPI,
    GoogleCalendarConfig,
)
from tools.timezones import DateTimeWithAcceptedTimeZone


def _apiWithFakeService() -> tuple[GoogleCalendarAPI, MagicMock, MagicMock]:
    """A GoogleCalendarAPI whose discovery service is a MagicMock. Returns
    (api, service, build) - patch googleapiclient.discovery.build with
    `build`, then assert against calls recorded on `service`."""
    api = object.__new__(GoogleCalendarAPI)
    api.config = GoogleCalendarConfig(
        serviceKeyPath="unused",
        calendarId="cal@group.calendar.google.com",
        delegateAccount="events@austindsa.org",
    )
    api.delegatedCreds = MagicMock()

    service = MagicMock()
    build = MagicMock()
    build.return_value.__enter__.return_value = service
    build.return_value.__exit__.return_value = False
    return api, service, build


class UpdateEventBodyTests(TestCase):
    def test_no_args_sends_no_request_at_all(self):
        api, service, build = _apiWithFakeService()
        with patch("googleapiclient.discovery.build", build):
            api.updateEvent(eventId="evt1")
        service.events.return_value.patch.assert_not_called()

    def test_title_only_omits_every_other_field(self):
        api, service, build = _apiWithFakeService()
        with patch("googleapiclient.discovery.build", build):
            api.updateEvent(eventId="evt1", title="New Title")
        kwargs = service.events.return_value.patch.call_args.kwargs
        self.assertEqual(kwargs["body"], {Constants.EventKeys.TITLE: "New Title"})
        self.assertEqual(kwargs["eventId"], "evt1")
        self.assertEqual(kwargs["calendarId"], "cal@group.calendar.google.com")

    def test_start_and_end_only_omits_title_description_location(self):
        api, service, build = _apiWithFakeService()
        start = DateTimeWithAcceptedTimeZone(
            wallTime=datetime.datetime(2030, 7, 1, 18, 0), zoneName="America/Chicago"
        )
        end = DateTimeWithAcceptedTimeZone(
            wallTime=datetime.datetime(2030, 7, 1, 19, 0), zoneName="America/Chicago"
        )
        with patch("googleapiclient.discovery.build", build):
            api.updateEvent(eventId="evt1", start=start, end=end)
        body = service.events.return_value.patch.call_args.kwargs["body"]
        self.assertEqual(
            set(body.keys()), {Constants.EventKeys.START, Constants.EventKeys.END}
        )
        self.assertEqual(body[Constants.EventKeys.START]["dateTime"], start.wallIso())
        self.assertEqual(body[Constants.EventKeys.END]["dateTime"], end.wallIso())

    def test_clearing_description_sends_explicit_null_not_omission(self):
        # None is the deliberate "clear this field" value. It must be present
        # in the body as an explicit null, not merged with the "didn't
        # mention it" case - those two have to stay distinguishable or there
        # is no way to blank a description the caller actually wants blank.
        api, service, build = _apiWithFakeService()
        with patch("googleapiclient.discovery.build", build):
            api.updateEvent(eventId="evt1", description=None)
        body = service.events.return_value.patch.call_args.kwargs["body"]
        self.assertIn(Constants.EventKeys.DESCRIPTION, body)
        self.assertIsNone(body[Constants.EventKeys.DESCRIPTION])

    def test_leaving_description_unmentioned_omits_it_entirely(self):
        api, service, build = _apiWithFakeService()
        with patch("googleapiclient.discovery.build", build):
            api.updateEvent(eventId="evt1", title="Only Title")
        body = service.events.return_value.patch.call_args.kwargs["body"]
        self.assertNotIn(Constants.EventKeys.DESCRIPTION, body)

    def test_clearing_location_is_an_explicit_null_same_as_description(self):
        api, service, build = _apiWithFakeService()
        with patch("googleapiclient.discovery.build", build):
            api.updateEvent(eventId="evt1", location=None)
        body = service.events.return_value.patch.call_args.kwargs["body"]
        self.assertIn(Constants.EventKeys.LOCATION, body)
        self.assertIsNone(body[Constants.EventKeys.LOCATION])

    def test_setting_a_real_location_value_is_distinguishable_from_clearing(self):
        api, service, build = _apiWithFakeService()
        with patch("googleapiclient.discovery.build", build):
            api.updateEvent(eventId="evt1", location="110 N Loop Blvd E")
        body = service.events.return_value.patch.call_args.kwargs["body"]
        self.assertEqual(body[Constants.EventKeys.LOCATION], "110 N Loop Blvd E")

    def test_never_reuses_the_full_create_body_shape(self):
        # Regression guard for the exact trap CLAUDE.md §4.5 warns about:
        # Event.toApiDict() defaults description to "" and always includes
        # title/start/end. A single-field call must never produce a body
        # carrying those defaults, or a title-only edit would silently blank
        # the real description.
        api, service, build = _apiWithFakeService()
        with patch("googleapiclient.discovery.build", build):
            api.updateEvent(eventId="evt1", title="Only Title")
        body = service.events.return_value.patch.call_args.kwargs["body"]
        self.assertEqual(list(body.keys()), [Constants.EventKeys.TITLE])


class UpdateEventRejectsNaiveDatetimeTests(TestCase):
    def test_naive_datetime_start_is_rejected_not_coerced(self):
        api, service, build = _apiWithFakeService()
        naiveStart = datetime.datetime(2030, 7, 1, 18, 0)
        with patch("googleapiclient.discovery.build", build):
            with self.assertRaises(TypeError):
                api.updateEvent(eventId="evt1", start=naiveStart)
        service.events.return_value.patch.assert_not_called()

    def test_naive_datetime_end_is_rejected_not_coerced(self):
        api, service, build = _apiWithFakeService()
        naiveEnd = datetime.datetime(2030, 7, 1, 19, 0)
        with patch("googleapiclient.discovery.build", build):
            with self.assertRaises(TypeError):
                api.updateEvent(eventId="evt1", end=naiveEnd)
        service.events.return_value.patch.assert_not_called()


def _httpError(status: int) -> googleapiclient.errors.HttpError:
    response = MagicMock()
    response.status = status
    response.reason = "error"
    return googleapiclient.errors.HttpError(
        resp=response, content=b'{"error": {"message": "error"}}'
    )


class DeleteEventTests(TestCase):
    def test_delete_calls_through_with_calendar_and_event_id(self):
        api, service, build = _apiWithFakeService()
        service.events.return_value.delete.return_value.execute.return_value = {}
        with patch("googleapiclient.discovery.build", build):
            api.deleteEvent(eventId="evt1")
        kwargs = service.events.return_value.delete.call_args.kwargs
        self.assertEqual(kwargs["eventId"], "evt1")
        self.assertEqual(kwargs["calendarId"], "cal@group.calendar.google.com")

    def test_delete_of_already_gone_event_does_not_raise_410(self):
        # A previous retried cancel, or an organiser deleting it directly in
        # gCal, already removed this event. The caller's goal - "this should
        # not exist on the calendar" - is already true, so this degrades to
        # a no-op instead of surfacing an error nobody can act on.
        api, service, build = _apiWithFakeService()
        service.events.return_value.delete.return_value.execute.side_effect = _httpError(410)
        with patch("googleapiclient.discovery.build", build):
            api.deleteEvent(eventId="evt1")  # must not raise

    def test_delete_of_already_gone_event_does_not_raise_404(self):
        api, service, build = _apiWithFakeService()
        service.events.return_value.delete.return_value.execute.side_effect = _httpError(404)
        with patch("googleapiclient.discovery.build", build):
            api.deleteEvent(eventId="evt1")  # must not raise

    def test_other_http_errors_still_propagate(self):
        # A 403 (permission) or 500 is a real failure the caller needs to
        # see - only "already gone" is safe to swallow.
        api, service, build = _apiWithFakeService()
        service.events.return_value.delete.return_value.execute.side_effect = _httpError(403)
        with patch("googleapiclient.discovery.build", build):
            with self.assertRaises(googleapiclient.errors.HttpError):
                api.deleteEvent(eventId="evt1")
