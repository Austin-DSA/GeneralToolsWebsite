"""Phase 2 job machinery for PublishJob.Kind.UPDATE / CANCEL:

- _revalidateJobAuthorization: per-kind authorization branches, including the
  requester-edit rule (plan §4.6) and the negative "unrelated user with the
  permission but no relationship to the event" case.
- The DEMO_MODE stub for UPDATE/CANCEL (the only end-to-end path until Phase 4
  ships the real AN Selenium driver calls).
- The pure persistence paths (_finishUpdate/_finishCancel) that MUTATE the
  existing PostedEvents row, fully testable ahead of the Phase 4 driver call
  that will eventually precede them.
- The honest NotImplementedError seam where Phase 4 picks up.
- The payload-version regression: a queued v2 PUBLISH job must still validate
  after payload versioning became per-kind.

EventAutomationDriver.publishEvent is never called for UPDATE/CANCEL in any of
these tests - there is no driver function for those kinds yet (Phase 4).
"""
import datetime
from unittest import mock

from django.test import TestCase

from tools import tasks
from tools.EventAutomation import EventAutomationDriver
from tools.eventViews import _buildEventPayload
from tools.models import EventOwners, PostedEvents, PublishJob
from tools.tests.support import UserFactory, fastHashing
from tools.timezones import DateTimeWithAcceptedTimeZone

FUTURE = datetime.datetime(2030, 1, 1, tzinfo=datetime.UTC)


def makeEventInfo(**overrides):
    fields = dict(
        title="Reading Group (rescheduled)",
        eventType=2,  # HYBRID
        start=DateTimeWithAcceptedTimeZone(wallTime=datetime.datetime(2030, 8, 1, 18, 0), zoneName="America/Chicago"),
        end=DateTimeWithAcceptedTimeZone(wallTime=datetime.datetime(2030, 8, 1, 19, 0), zoneName="America/Chicago"),
        locationName="Little Walnut Creek Library",
        streetAddress="835 W Rundberg Ln",
        city="Austin",
        state="TX",
        zip=78758,
        description="Chapter reading group",
        instructions="Look for the red banner",
        country="US",
        zoomRequired=True,
    )
    fields.update(overrides)
    return EventAutomationDriver.EventInfo(**fields)


def makeUpdatePayload(**overrides):
    eventInfo = makeEventInfo(**overrides)
    payload = _buildEventPayload(eventInfo, ignoreResolveableConflicts=False)
    payload["payloadVersion"] = PublishJob.UPDATE_PAYLOAD_VERSION
    return payload


def makeCancelPayload():
    return {"payloadVersion": PublishJob.CANCEL_PAYLOAD_VERSION, "reason": "Venue fell through"}


def makePostedEvent(**overrides):
    eventMoment = datetime.datetime(2030, 7, 1, 23, 0, tzinfo=datetime.UTC)
    fields = dict(
        title="Reading Group", start=eventMoment, end=eventMoment,
        timezone="America/Chicago",
        locationName="", streetAddress="", city="", state="", zip="", country="",
        description="", instructions="",
        dateCreated=eventMoment, datePublished=eventMoment,
        anManageLink="https://an.example/manage",
        anShareLink="https://an.example/share",
        gCalLink="https://gcal.example/event",
        zoomLink="https://zoom.example/j/123",
        zoomAccount="events@austindsa.org",
        zoomRequired=True,
        reason="",
    )
    fields.update(overrides)
    return PostedEvents.objects.create(**fields)


@fastHashing
class RevalidateJobAuthorizationTests(TestCase):
    def setUp(self):
        self.owner = EventOwners.objects.create(
            name="Education Committee", isPermanent=True, expiration=FUTURE,
        )
        self.authorizer = UserFactory.make("authorizer", perms=("editEvent", "cancelEvent"))
        self.owner.authorizers.add(self.authorizer)
        self.requester = UserFactory.make("requester", perms=("editEvent", "cancelEvent"))
        self.bystander = UserFactory.make("bystander", perms=("editEvent", "cancelEvent"))
        self.event = makePostedEvent(owner=self.owner, creator=self.requester, authorizer=self.authorizer)

    def test_update_authorized_for_owner_authorizer(self):
        job = PublishJob(kind=PublishJob.Kind.UPDATE, payload={}, creator=self.authorizer, postedEvent=self.event)
        self.assertTrue(tasks._revalidateJobAuthorization(job))

    def test_update_authorized_for_the_original_requester(self):
        # The requester-edit rule (§4.6, decided): the requester may edit
        # their own event after approval, even without being an authorizer.
        job = PublishJob(kind=PublishJob.Kind.UPDATE, payload={}, creator=self.requester, postedEvent=self.event)
        self.assertTrue(tasks._revalidateJobAuthorization(job))

    def test_update_refused_for_unrelated_user_who_holds_the_permission(self):
        # THE negative case: holding editEvent is not enough on its own -
        # you must be the requester or an owner authorizer for THIS event.
        job = PublishJob(kind=PublishJob.Kind.UPDATE, payload={}, creator=self.bystander, postedEvent=self.event)
        self.assertFalse(tasks._revalidateJobAuthorization(job))

    def test_update_refused_without_the_permission_even_if_related(self):
        noPerm = UserFactory.make("noperm")
        self.owner.authorizers.add(noPerm)
        job = PublishJob(kind=PublishJob.Kind.UPDATE, payload={}, creator=noPerm, postedEvent=self.event)
        self.assertFalse(tasks._revalidateJobAuthorization(job))

    def test_update_refused_with_no_posted_event(self):
        job = PublishJob(kind=PublishJob.Kind.UPDATE, payload={}, creator=self.authorizer, postedEvent=None)
        self.assertFalse(tasks._revalidateJobAuthorization(job))

    def test_cancel_authorized_for_owner_authorizer(self):
        job = PublishJob(kind=PublishJob.Kind.CANCEL, payload={}, creator=self.authorizer, postedEvent=self.event)
        self.assertTrue(tasks._revalidateJobAuthorization(job))

    def test_cancel_authorized_for_the_original_requester(self):
        job = PublishJob(kind=PublishJob.Kind.CANCEL, payload={}, creator=self.requester, postedEvent=self.event)
        self.assertTrue(tasks._revalidateJobAuthorization(job))

    def test_cancel_refused_for_unrelated_user_who_holds_the_permission(self):
        job = PublishJob(kind=PublishJob.Kind.CANCEL, payload={}, creator=self.bystander, postedEvent=self.event)
        self.assertFalse(tasks._revalidateJobAuthorization(job))

    def test_refused_when_job_has_no_creator(self):
        job = PublishJob(kind=PublishJob.Kind.UPDATE, payload={}, creator=None, postedEvent=self.event)
        self.assertFalse(tasks._revalidateJobAuthorization(job))

    def test_delegated_authorized_for_approver_who_is_an_owner_authorizer(self):
        approver = UserFactory.make("approver", perms=("approveDelegatedEvent",))
        self.owner.authorizers.add(approver)
        job = PublishJob(kind=PublishJob.Kind.DELEGATED, payload={}, creator=approver, owner=self.owner)
        self.assertTrue(tasks._revalidateJobAuthorization(job))

    def test_delegated_refused_without_the_approve_permission(self):
        notAnApprover = UserFactory.make("notapprover")
        self.owner.authorizers.add(notAnApprover)
        job = PublishJob(kind=PublishJob.Kind.DELEGATED, payload={}, creator=notAnApprover, owner=self.owner)
        self.assertFalse(tasks._revalidateJobAuthorization(job))

    def test_delegated_refused_without_owner_authorizer_membership(self):
        approver = UserFactory.make("looseapprover", perms=("approveDelegatedEvent",))
        job = PublishJob(kind=PublishJob.Kind.DELEGATED, payload={}, creator=approver, owner=self.owner)
        self.assertFalse(tasks._revalidateJobAuthorization(job))

    def test_direct_authorized_for_publisher_who_is_an_owner_authorizer(self):
        publisher = UserFactory.make("publisher", perms=("publishEvent",))
        self.owner.authorizers.add(publisher)
        job = PublishJob(kind=PublishJob.Kind.DIRECT, payload={}, creator=publisher, owner=self.owner)
        self.assertTrue(tasks._revalidateJobAuthorization(job))

    def test_direct_refused_without_the_publish_permission(self):
        noPerm = UserFactory.make("nopublishperm")
        self.owner.authorizers.add(noPerm)
        job = PublishJob(kind=PublishJob.Kind.DIRECT, payload={}, creator=noPerm, owner=self.owner)
        self.assertFalse(tasks._revalidateJobAuthorization(job))


class FinishUpdateAndCancelPersistenceTests(TestCase):
    """Pure Django persistence paths - fully testable even though the Phase 4
    driver call that precedes them in a real run doesn't exist yet."""

    def test_finish_update_mutates_the_existing_row_in_place(self):
        event = makePostedEvent()
        originalId = event.id
        payload = makeUpdatePayload()
        job = PublishJob(kind=PublishJob.Kind.UPDATE, payload=payload, postedEvent=event)
        eventInfo = tasks._rehydrateEventInfo(payload)

        tasks._finishUpdate(job, event, eventInfo)

        self.assertEqual(PostedEvents.objects.count(), 1)  # never creates a new row
        event.refresh_from_db()
        self.assertEqual(event.id, originalId)
        self.assertEqual(event.title, "Reading Group (rescheduled)")
        self.assertEqual(event.start.isoformat(), eventInfo.start.utc().isoformat())
        self.assertEqual(event.timezone, "America/Chicago")
        self.assertEqual(job.postedEvent, event)

    def test_finish_update_bumps_updated_at(self):
        event = makePostedEvent()
        beforeSave = event.updatedAt
        payload = makeUpdatePayload()
        eventInfo = tasks._rehydrateEventInfo(payload)
        job = PublishJob(kind=PublishJob.Kind.UPDATE, payload=payload, postedEvent=event)

        tasks._finishUpdate(job, event, eventInfo)

        event.refresh_from_db()
        self.assertIsNotNone(event.updatedAt)
        if beforeSave is not None:
            self.assertGreater(event.updatedAt, beforeSave)

    def test_finish_update_does_not_touch_status(self):
        event = makePostedEvent()
        payload = makeUpdatePayload()
        eventInfo = tasks._rehydrateEventInfo(payload)
        job = PublishJob(kind=PublishJob.Kind.UPDATE, payload=payload, postedEvent=event)

        tasks._finishUpdate(job, event, eventInfo)

        event.refresh_from_db()
        self.assertEqual(event.status, PostedEvents.Status.PUBLISHED)

    def test_finish_cancel_flips_status_and_leaves_other_fields_alone(self):
        event = makePostedEvent(title="Untouched Title")
        job = PublishJob(kind=PublishJob.Kind.CANCEL, payload=makeCancelPayload(), postedEvent=event)

        tasks._finishCancel(job, event)

        self.assertEqual(PostedEvents.objects.count(), 1)  # never creates a new row
        event.refresh_from_db()
        self.assertEqual(event.status, PostedEvents.Status.CANCELLED)
        self.assertTrue(event.isCancelled())
        self.assertEqual(event.title, "Untouched Title")
        self.assertEqual(job.postedEvent, event)


@fastHashing
class RunEditOrCancelDemoModeTests(TestCase):
    """The DEMO_MODE stub for UPDATE/CANCEL - given Phase 4 is blocked, this
    is currently the only path that runs either kind end to end."""

    def setUp(self):
        self.owner = EventOwners.objects.create(
            name="Education Committee", isPermanent=True, expiration=FUTURE,
        )
        self.editor = UserFactory.make("editor", perms=("editEvent", "cancelEvent"))
        self.owner.authorizers.add(self.editor)

    def runDemoJob(self, job):
        with mock.patch.object(tasks.settings, "DEMO_MODE", True), \
             mock.patch("tools.tasks.time.sleep") as sleep, \
             mock.patch("tools.tasks.EventAutomationDriver.publishEvent") as publishEvent:
            tasks.publishEventJob.call_local(job.id)
        job.refresh_from_db()
        return publishEvent, sleep

    def test_update_demo_mutates_the_row_and_marks_systems_ok(self):
        event = makePostedEvent(owner=self.owner, title="Original Title")
        job = PublishJob.objects.create(
            kind=PublishJob.Kind.UPDATE, payload=makeUpdatePayload(),
            creator=self.editor, owner=self.owner, postedEvent=event,
        )
        publishEvent, sleep = self.runDemoJob(job)

        publishEvent.assert_not_called()
        sleep.assert_called_once_with(2)
        self.assertEqual(job.status, PublishJob.Status.PUBLISHED)
        event.refresh_from_db()
        self.assertEqual(event.title, "Reading Group (rescheduled)")
        self.assertEqual(job.getSystemOutcome(PublishJob.SYSTEM_ZOOM)["status"], PublishJob.SystemOutcomeStatus.OK)
        self.assertEqual(job.getSystemOutcome(PublishJob.SYSTEM_ACTION_NETWORK)["status"], PublishJob.SystemOutcomeStatus.OK)
        self.assertEqual(job.getSystemOutcome(PublishJob.SYSTEM_GOOGLE_CALENDAR)["status"], PublishJob.SystemOutcomeStatus.OK)

    def test_update_demo_skips_zoom_when_not_required(self):
        event = makePostedEvent(owner=self.owner, zoomRequired=False, zoomLink="", zoomAccount="")
        job = PublishJob.objects.create(
            kind=PublishJob.Kind.UPDATE, payload=makeUpdatePayload(zoomRequired=False),
            creator=self.editor, owner=self.owner, postedEvent=event,
        )
        self.runDemoJob(job)
        self.assertEqual(job.getSystemOutcome(PublishJob.SYSTEM_ZOOM)["status"], PublishJob.SystemOutcomeStatus.SKIPPED)
        self.assertEqual(job.getSystemOutcome(PublishJob.SYSTEM_ACTION_NETWORK)["status"], PublishJob.SystemOutcomeStatus.OK)

    def test_cancel_demo_flips_status_and_marks_systems_ok(self):
        event = makePostedEvent(owner=self.owner, title="Farmers Market Table")
        job = PublishJob.objects.create(
            kind=PublishJob.Kind.CANCEL, payload=makeCancelPayload(),
            creator=self.editor, owner=self.owner, postedEvent=event,
        )
        publishEvent, sleep = self.runDemoJob(job)

        publishEvent.assert_not_called()
        sleep.assert_called_once_with(2)
        self.assertEqual(job.status, PublishJob.Status.PUBLISHED)
        event.refresh_from_db()
        self.assertEqual(event.status, PostedEvents.Status.CANCELLED)
        self.assertEqual(event.title, "Farmers Market Table")  # cancel isn't an edit
        self.assertEqual(job.getSystemOutcome(PublishJob.SYSTEM_ZOOM)["status"], PublishJob.SystemOutcomeStatus.OK)

    def test_unauthorized_creator_never_reaches_demo_stub_or_mutates_the_row(self):
        stranger = UserFactory.make("stranger", perms=("editEvent",))  # not related to the event
        event = makePostedEvent(owner=self.owner, title="Do Not Touch")
        job = PublishJob.objects.create(
            kind=PublishJob.Kind.UPDATE, payload=makeUpdatePayload(),
            creator=stranger, owner=self.owner, postedEvent=event,
        )
        _, sleep = self.runDemoJob(job)

        sleep.assert_not_called()
        self.assertEqual(job.status, PublishJob.Status.FAILED)
        self.assertIn("Authorization", job.errorMessage)
        event.refresh_from_db()
        self.assertEqual(event.title, "Do Not Touch")


@fastHashing
class RunEditOrCancelRealModeTests(TestCase):
    """Off the demo box (DEMO_MODE False), UPDATE/CANCEL must stop cleanly
    with an honest NotImplementedError naming Phase 4 - never invent a fake
    driver call, and never silently do nothing without recording a failure."""

    def setUp(self):
        self.owner = EventOwners.objects.create(
            name="Education Committee", isPermanent=True, expiration=FUTURE,
        )
        self.editor = UserFactory.make("editor", perms=("editEvent", "cancelEvent"))
        self.owner.authorizers.add(self.editor)

    def test_update_not_implemented_yet_fails_the_job_with_a_traceback(self):
        event = makePostedEvent(owner=self.owner)
        job = PublishJob.objects.create(
            kind=PublishJob.Kind.UPDATE, payload=makeUpdatePayload(),
            creator=self.editor, owner=self.owner, postedEvent=event,
        )
        with mock.patch("tools.tasks.EventAutomationDriver.publishEvent") as publishEvent:
            tasks.publishEventJob.call_local(job.id)
        publishEvent.assert_not_called()
        job.refresh_from_db()
        self.assertEqual(job.status, PublishJob.Status.FAILED)
        self.assertIn("NotImplementedError", job.errorMessage)
        self.assertIn("Phase 4", job.errorMessage)
        event.refresh_from_db()
        self.assertEqual(event.title, "Reading Group")  # untouched

    def test_cancel_not_implemented_yet_fails_the_job_with_a_traceback(self):
        event = makePostedEvent(owner=self.owner)
        job = PublishJob.objects.create(
            kind=PublishJob.Kind.CANCEL, payload=makeCancelPayload(),
            creator=self.editor, owner=self.owner, postedEvent=event,
        )
        tasks.publishEventJob.call_local(job.id)
        job.refresh_from_db()
        self.assertEqual(job.status, PublishJob.Status.FAILED)
        self.assertIn("NotImplementedError", job.errorMessage)
        self.assertIn("Phase 4", job.errorMessage)
        event.refresh_from_db()
        self.assertEqual(event.status, PostedEvents.Status.PUBLISHED)  # untouched

    def test_unauthorized_creator_fails_before_reaching_not_implemented(self):
        # Authorization is re-checked BEFORE the Phase 4 seam, so an
        # unauthorized job fails with a clear permission error, not a
        # confusing "not implemented" message.
        stranger = UserFactory.make("stranger", perms=("editEvent",))
        event = makePostedEvent(owner=self.owner)
        job = PublishJob.objects.create(
            kind=PublishJob.Kind.UPDATE, payload=makeUpdatePayload(),
            creator=stranger, owner=self.owner, postedEvent=event,
        )
        tasks.publishEventJob.call_local(job.id)
        job.refresh_from_db()
        self.assertEqual(job.status, PublishJob.Status.FAILED)
        self.assertIn("Authorization", job.errorMessage)
        self.assertNotIn("NotImplementedError", job.errorMessage)


@fastHashing
class UpdateCancelPayloadVersionTests(TestCase):
    def setUp(self):
        self.owner = EventOwners.objects.create(
            name="Education Committee", isPermanent=True, expiration=FUTURE,
        )
        self.editor = UserFactory.make("editor", perms=("editEvent", "cancelEvent"))
        self.owner.authorizers.add(self.editor)

    def test_update_job_with_wrong_version_fails_without_running(self):
        event = makePostedEvent(owner=self.owner)
        payload = {**makeUpdatePayload(), "payloadVersion": 99}
        job = PublishJob.objects.create(
            kind=PublishJob.Kind.UPDATE, payload=payload,
            creator=self.editor, owner=self.owner, postedEvent=event,
        )
        with mock.patch.object(tasks.settings, "DEMO_MODE", True), \
             mock.patch("tools.tasks.time.sleep") as sleep:
            tasks.publishEventJob.call_local(job.id)
        sleep.assert_not_called()  # never reached the demo stub
        job.refresh_from_db()
        self.assertEqual(job.status, PublishJob.Status.FAILED)
        self.assertIn("payload version", job.errorMessage)
        event.refresh_from_db()
        self.assertEqual(event.title, "Reading Group")  # untouched

    def test_cancel_job_with_wrong_version_fails_without_running(self):
        event = makePostedEvent(owner=self.owner)
        payload = {**makeCancelPayload(), "payloadVersion": 99}
        job = PublishJob.objects.create(
            kind=PublishJob.Kind.CANCEL, payload=payload,
            creator=self.editor, owner=self.owner, postedEvent=event,
        )
        tasks.publishEventJob.call_local(job.id)
        job.refresh_from_db()
        self.assertEqual(job.status, PublishJob.Status.FAILED)
        self.assertIn("payload version", job.errorMessage)


@fastHashing
class DirectPublishStillValidatesAfterPerKindVersioningTests(TestCase):
    """The explicit regression the plan calls for: a queued v2 PUBLISH
    (DIRECT/DELEGATED) job must still validate exactly as before now that
    payload versioning is per-kind."""

    def test_queued_v2_direct_job_still_validates_and_runs(self):
        owner = EventOwners.objects.create(
            name="Education Committee", isPermanent=True, expiration=FUTURE,
        )
        creator = UserFactory.make("publisher")
        eventInfo = makeEventInfo()
        payload = _buildEventPayload(eventInfo, ignoreResolveableConflicts=False)
        self.assertEqual(payload["payloadVersion"], 2)
        job = PublishJob.objects.create(
            kind=PublishJob.Kind.DIRECT, payload=payload, creator=creator, owner=owner,
        )
        result = EventAutomationDriver.Result(
            type=EventAutomationDriver.Result.ResultType.PUBLISHED,
            anManageLink="https://an.example/manage", anShareLink="https://an.example/share",
            gCalLink="https://gcal.example/event", zoomLink="https://zoom.example/j/123",
            zoomAccount="events@austindsa.org",
        )
        with mock.patch("tools.tasks.EventAutomationDriver.publishEvent", return_value=result) as publishEvent, \
             mock.patch("tools.tasks.EmailApi.sendEmailFromWebsiteAccount"):
            tasks.publishEventJob.call_local(job.id)
        publishEvent.assert_called_once()
        job.refresh_from_db()
        self.assertEqual(job.status, PublishJob.Status.PUBLISHED)
