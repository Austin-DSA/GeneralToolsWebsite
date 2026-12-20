import datetime

import pytz
from django.test import TestCase
from django.urls import reverse

from tools import tasks
from tools.EventAutomation import EventAutomationDriver
from tools.models import PostedEvents, PublishJob, EventInfo
from tools.timezones import DateTimeWithAcceptedTimeZone

CHICAGO = pytz.timezone("America/Chicago")


def makeEventInfo(**overrides):
    """An EventInfo the way the form builds one: naive local times localized
    to the form timezone (pytz), zip still an int from the form's clean."""
    fields = dict(
        title="Reading Group",
        eventType=2,  # HYBRID
        start=DateTimeWithAcceptedTimeZone(wallTime=datetime.datetime(2030, 7, 1, 18, 0), zoneName="America/Chicago"),
        end=DateTimeWithAcceptedTimeZone(wallTime=datetime.datetime(2030, 7, 1, 19, 0), zoneName="America/Chicago"),
        locationName="Little Walnut Creek Library",
        streetAddress="835 W Rundberg Ln",
        city="Austin",
        state="TX",
        zip=78758,
        descriptionHTML="Chapter reading group",
        instructions="Look for the red banner",
        country="US"
    )
    fields.update(overrides)
    return EventAutomationDriver.ANEventInfo(**fields)


def makePostedEvent(**overrides):
    eventMoment = datetime.datetime(2030, 7, 1, 23, 0, tzinfo=datetime.UTC)
    eventInfo = EventInfo.objects.create(
        title="Reading Group", start=eventMoment, end=eventMoment,
        timezone="America/Chicago",
        locationName="", streetAddress="", city="", state="", zip="", country="",
        description="", instructions="",
        )
    fields = dict(
        eventInfo=eventInfo,
        dateCreated=eventMoment, datePublished=eventMoment,
        manageLink="https://an.example/manage",
        shareLink="https://an.example/share",
        gCalLink="https://gcal.example/event",
        zoomLink="https://zoom.example/j/123",
        zoomAccount="events@austindsa.org",
        reason="",
    )
    fields.update(overrides)
    return PostedEvents.objects.create(**fields)

class StatusHelperTests(TestCase):
    STATUS_TABLE = (
        (PublishJob.Status.PENDING, "Pending", False),
        (PublishJob.Status.RUNNING, "Running", False),
        (PublishJob.Status.PUBLISHED, "Published", True),
        (PublishJob.Status.CONFLICT, "Conflict", True),
        (PublishJob.Status.UNRESOLVEABLE, "Unresolveable Conflict", True),
        (PublishJob.Status.FAILED, "Failed", True),
    )

    def test_status_string_and_terminality_per_status(self):
        for status, label, terminal in self.STATUS_TABLE:
            with self.subTest(status=status):
                job = PublishJob(kind=PublishJob.Kind.DIRECT, status=status)
                self.assertEqual(job.getStatusAsString(), label)
                self.assertEqual(job.isTerminal(), terminal)

    def test_unknown_status_is_labeled(self):
        job = PublishJob(kind=PublishJob.Kind.DIRECT, status=99)
        self.assertEqual(job.getStatusAsString(), "Unknown 99")
        self.assertFalse(job.isTerminal())

    def test_kind_strings(self):
        self.assertEqual(PublishJob(kind=PublishJob.Kind.DIRECT).getKindAsString(), "Direct")
        self.assertEqual(PublishJob(kind=PublishJob.Kind.DELEGATED).getKindAsString(), "Delegated")

    def test_status_url_points_at_the_status_page(self):
        job = PublishJob.objects.create(kind=PublishJob.Kind.DIRECT)
        self.assertEqual(job.getStatusUrl(), reverse("publish-status", kwargs={"jobId": job.id}))


class ResultContextTests(TestCase):
    def test_published_context_has_the_five_link_keys(self):
        event = makePostedEvent()
        job = PublishJob.objects.create(
            kind=PublishJob.Kind.DIRECT, status=PublishJob.Status.PUBLISHED, postedEvent=event,
        )
        self.assertEqual(job.getResultContext(), {
            "shareLink": "https://an.example/share",
            "manageLink": "https://an.example/manage",
            "gCalLink": "https://gcal.example/event",
            "zoomLink": "https://zoom.example/j/123",
            "zoomAccount": "events@austindsa.org",
        })

    def test_published_context_survives_a_deleted_posted_event(self):
        # postedEvent is SET_NULL - the page should degrade, not crash.
        job = PublishJob(kind=PublishJob.Kind.DIRECT, status=PublishJob.Status.PUBLISHED)
        self.assertEqual(job.getResultContext()["shareLink"], "")

    def test_conflict_context_round_trips_the_localize_then_strip(self):
        conflictStart = DateTimeWithAcceptedTimeZone(wallTime=datetime.datetime(2030, 7, 1, 23, 0),zoneName="UTC")
        conflictEnd = DateTimeWithAcceptedTimeZone(wallTime=datetime.datetime(2030, 7, 2, 0, 30),zoneName="UTC")
        conflict = EventAutomationDriver.Conflict(
            type=EventAutomationDriver.Conflict.ConflictType.GCAL,
            title="Tenant union mixer",
            start=conflictStart, end=conflictEnd, zoomUser=None,
        )
        job = PublishJob(
            kind=PublishJob.Kind.DIRECT, status=PublishJob.Status.CONFLICT,
            conflicts=tasks._serializeConflicts([conflict]),
        )
        rendered = job.getResultContext()["conflicts"][0]
        self.assertEqual(rendered["start"], conflictStart)
        self.assertEqual(rendered["end"], conflictEnd)
        self.assertEqual(rendered["type"], EventAutomationDriver.Conflict.ConflictType.GCAL)
        self.assertEqual(rendered["title"], "Tenant union mixer")
        self.assertIsNone(rendered["zoomUser"])

    def test_unresolveable_context_uses_the_same_conflict_shape(self):
        conflict = EventAutomationDriver.Conflict(
            type=EventAutomationDriver.Conflict.ConflictType.ZOOM,
            title="Standing meeting",
            start=DateTimeWithAcceptedTimeZone(wallTime=datetime.datetime(2030, 7, 1, 23, 0),zoneName="UTC"),
            end=DateTimeWithAcceptedTimeZone(wallTime=datetime.datetime(2030, 7, 2, 0, 0),zoneName="UTC"),
            zoomUser="busy@austindsa.org",
        )
        job = PublishJob(
            kind=PublishJob.Kind.DIRECT, status=PublishJob.Status.UNRESOLVEABLE,
            conflicts=tasks._serializeConflicts([conflict]),
        )
        rendered = job.getResultContext()["conflicts"][0]
        self.assertEqual(rendered["type"], EventAutomationDriver.Conflict.ConflictType.ZOOM)
        self.assertEqual(rendered["zoomUser"], "busy@austindsa.org")

    def test_failed_context_carries_the_error(self):
        job = PublishJob(
            kind=PublishJob.Kind.DIRECT, status=PublishJob.Status.FAILED,
            errorMessage="Traceback: kaboom",
        )
        self.assertEqual(job.getResultContext(), {"errorStr": "Traceback: kaboom"})

    def test_non_terminal_context_is_empty(self):
        for status in (PublishJob.Status.PENDING, PublishJob.Status.RUNNING):
            with self.subTest(status=status):
                job = PublishJob(kind=PublishJob.Kind.DIRECT, status=status)
                self.assertEqual(job.getResultContext(), {})
