"""ZoomAPI.updateMeeting: field-level PATCH semantics.

Zoom's PATCH endpoint already ignores keys it wasn't sent - the only way this
method can go wrong is on our side, by building a body that mentions a field
the caller never touched. That is exactly the failure mode CLAUDE.md §4.5
calls out: a full-object write silently reverting a direct edit someone made
in the Zoom UI. Every test below is really checking one property - the body
handed to requests.patch() contains exactly the keys the caller passed, no
more, no fewer.

ZoomAPI.__init__ does not touch the network (only _refreshAccessToken does,
lazily, on first authenticated call), so the client can be constructed for
real and just handed a pre-seeded, non-expired access token to skip that
refresh.
"""
import datetime
from unittest.mock import MagicMock, patch

import pytz
from django.test import TestCase

from tools.EventAutomation.ZoomAPI import (
    AccessToken,
    Constants,
    ZoomAPI,
    ZoomConfig,
)
from tools.timezones import DateTimeWithAcceptedTimeZone


def _api() -> ZoomAPI:
    api = ZoomAPI(ZoomConfig(accountId="acct", clientId="id", clientSecret="secret"))
    api._accessToken = AccessToken(
        token="test-token",
        tokenType="bearer",
        expiresInSec=3600,
        scope="meeting:write",
        apiUrl="https://api.zoom.us",
    )
    return api


def _mockPatch() -> MagicMock:
    response = MagicMock()
    response.raise_for_status.return_value = None
    return MagicMock(return_value=response)


class UpdateMeetingBodyTests(TestCase):
    def test_no_args_sends_no_request_at_all(self):
        # Nothing changed, so there is nothing to PATCH - and nothing to get
        # wrong. Skipping the call entirely also means an accidental
        # no-op edit never counts as a "sync" for retry/backoff purposes.
        api = _api()
        with patch("tools.EventAutomation.ZoomAPI.requests.patch") as mockPatch:
            api.updateMeeting(id=42)
        mockPatch.assert_not_called()

    def test_title_only_omits_start_and_duration(self):
        api = _api()
        mockPatch = _mockPatch()
        with patch("tools.EventAutomation.ZoomAPI.requests.patch", mockPatch):
            api.updateMeeting(id=42, title="New Topic")
        body = mockPatch.call_args.kwargs["json"]
        self.assertEqual(body, {Constants.Meetings.CREATE_TOPIC: "New Topic"})

    def test_start_only_sends_start_and_timezone_but_not_title_or_duration(self):
        api = _api()
        start = DateTimeWithAcceptedTimeZone(
            wallTime=datetime.datetime(2030, 7, 1, 18, 0), zoneName="US/Central"
        )
        mockPatch = _mockPatch()
        with patch("tools.EventAutomation.ZoomAPI.requests.patch", mockPatch):
            api.updateMeeting(id=42, start=start)
        body = mockPatch.call_args.kwargs["json"]
        self.assertNotIn(Constants.Meetings.CREATE_TOPIC, body)
        self.assertNotIn(Constants.Meetings.CREATE_DURATION, body)
        self.assertEqual(body[Constants.Meetings.CREATE_START_TIME], start.wallIso())
        self.assertIn(Constants.Meetings.CREATE_START_TIMEZONE, body)

    def test_duration_only_omits_title_and_start(self):
        api = _api()
        mockPatch = _mockPatch()
        with patch("tools.EventAutomation.ZoomAPI.requests.patch", mockPatch):
            api.updateMeeting(id=42, duration=datetime.timedelta(minutes=90))
        body = mockPatch.call_args.kwargs["json"]
        self.assertEqual(body, {Constants.Meetings.CREATE_DURATION: 90})

    def test_all_three_together(self):
        api = _api()
        start = DateTimeWithAcceptedTimeZone(
            wallTime=datetime.datetime(2030, 7, 1, 18, 0), zoneName="US/Central"
        )
        mockPatch = _mockPatch()
        with patch("tools.EventAutomation.ZoomAPI.requests.patch", mockPatch):
            api.updateMeeting(
                id=42, title="New Topic", start=start, duration=datetime.timedelta(minutes=45)
            )
        body = mockPatch.call_args.kwargs["json"]
        self.assertEqual(
            set(body.keys()),
            {
                Constants.Meetings.CREATE_TOPIC,
                Constants.Meetings.CREATE_START_TIME,
                Constants.Meetings.CREATE_START_TIMEZONE,
                Constants.Meetings.CREATE_DURATION,
            },
        )

    def test_hits_the_meeting_by_id_endpoint(self):
        api = _api()
        mockPatch = _mockPatch()
        with patch("tools.EventAutomation.ZoomAPI.requests.patch", mockPatch):
            api.updateMeeting(id=42, title="X")
        url = mockPatch.call_args.args[0]
        self.assertEqual(url, "https://api.zoom.us/v2/meetings/42")


class UpdateMeetingRejectsNaiveDatetimeTests(TestCase):
    def test_naive_datetime_start_is_rejected_not_coerced(self):
        # A plain datetime.datetime carries no validated IANA zone name -
        # accepting one would mean guessing (or silently assuming UTC), which
        # is exactly the kind of tzinfo-shape bug tools/timezones.py exists to
        # rule out (see its module docstring, GitHub issue #26).
        api = _api()
        naiveStart = datetime.datetime(2030, 7, 1, 18, 0)
        with patch("tools.EventAutomation.ZoomAPI.requests.patch") as mockPatch:
            with self.assertRaises(TypeError):
                api.updateMeeting(id=42, start=naiveStart)
        mockPatch.assert_not_called()

    def test_aware_plain_datetime_is_also_rejected(self):
        # Even a tz-aware stdlib datetime doesn't carry a zone *name*
        # (pytz/zoneinfo tzinfo can't round-trip one reliably) - only
        # DateTimeWithAcceptedTimeZone is accepted here.
        api = _api()
        awareStart = pytz.timezone("US/Central").localize(
            datetime.datetime(2030, 7, 1, 18, 0)
        )
        with patch("tools.EventAutomation.ZoomAPI.requests.patch") as mockPatch:
            with self.assertRaises(TypeError):
                api.updateMeeting(id=42, start=awareStart)
        mockPatch.assert_not_called()


class UpdateMeetingPropagatesHttpErrorsTests(TestCase):
    def test_non_2xx_response_raises(self):
        api = _api()
        response = MagicMock()
        response.raise_for_status.side_effect = Exception("boom")
        mockPatch = MagicMock(return_value=response)
        with patch("tools.EventAutomation.ZoomAPI.requests.patch", mockPatch):
            with self.assertRaises(Exception):
                api.updateMeeting(id=42, title="X")
