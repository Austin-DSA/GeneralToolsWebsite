"""PublishJob.Kind.UPDATE/CANCEL: payload versioning per kind (plan §5.2) and
the per-system outcome storage (plan §4.3).

Payload versioning is deliberately per-KIND, not one shared counter - the
worker (tasks.publishEventJob) hard-rejects a mismatched version, so a
blanket bump to PAYLOAD_VERSION would strand any DIRECT/DELEGATED job already
queued at deploy time. This file pins that UPDATE/CANCEL got their OWN
version constants and that a queued v2 PUBLISH job is unaffected.
"""
from django.test import TestCase

from tools.models import PublishJob


class ExpectedPayloadVersionTests(TestCase):
    def test_direct_and_delegated_use_the_shared_publish_version(self):
        self.assertEqual(
            PublishJob.expectedPayloadVersion(PublishJob.Kind.DIRECT), PublishJob.PAYLOAD_VERSION,
        )
        self.assertEqual(
            PublishJob.expectedPayloadVersion(PublishJob.Kind.DELEGATED), PublishJob.PAYLOAD_VERSION,
        )

    def test_update_and_cancel_have_their_own_version_counters(self):
        self.assertEqual(
            PublishJob.expectedPayloadVersion(PublishJob.Kind.UPDATE), PublishJob.UPDATE_PAYLOAD_VERSION,
        )
        self.assertEqual(
            PublishJob.expectedPayloadVersion(PublishJob.Kind.CANCEL), PublishJob.CANCEL_PAYLOAD_VERSION,
        )

    def test_update_and_cancel_versions_are_independent_of_publish(self):
        # The regression this whole scheme exists to prevent: bumping one
        # kind's version must never require touching another's.
        self.assertNotEqual(PublishJob.UPDATE_PAYLOAD_VERSION, PublishJob.PAYLOAD_VERSION)
        self.assertNotEqual(PublishJob.CANCEL_PAYLOAD_VERSION, PublishJob.PAYLOAD_VERSION)


class KindLabelTests(TestCase):
    def test_update_and_cancel_kind_strings(self):
        self.assertEqual(PublishJob(kind=PublishJob.Kind.UPDATE, payload={}).getKindAsString(), "Update")
        self.assertEqual(PublishJob(kind=PublishJob.Kind.CANCEL, payload={}).getKindAsString(), "Cancel")


class SystemOutcomeStorageTests(TestCase):
    def test_unset_system_defaults_to_pending_with_no_error(self):
        job = PublishJob(kind=PublishJob.Kind.UPDATE, payload={})
        outcome = job.getSystemOutcome(PublishJob.SYSTEM_ZOOM)
        self.assertEqual(outcome, {"status": PublishJob.SystemOutcomeStatus.PENDING, "error": ""})

    def test_set_then_get_round_trips(self):
        job = PublishJob(kind=PublishJob.Kind.UPDATE, payload={})
        job.setSystemOutcome(PublishJob.SYSTEM_ACTION_NETWORK, PublishJob.SystemOutcomeStatus.FAILED, "boom")
        outcome = job.getSystemOutcome(PublishJob.SYSTEM_ACTION_NETWORK)
        self.assertEqual(outcome, {"status": PublishJob.SystemOutcomeStatus.FAILED, "error": "boom"})

    def test_setting_one_system_does_not_disturb_another(self):
        job = PublishJob(kind=PublishJob.Kind.UPDATE, payload={})
        job.setSystemOutcome(PublishJob.SYSTEM_ZOOM, PublishJob.SystemOutcomeStatus.OK)
        job.setSystemOutcome(PublishJob.SYSTEM_ACTION_NETWORK, PublishJob.SystemOutcomeStatus.FAILED, "no browser")
        self.assertEqual(job.getSystemOutcome(PublishJob.SYSTEM_ZOOM)["status"], PublishJob.SystemOutcomeStatus.OK)
        self.assertEqual(job.getSystemOutcome(PublishJob.SYSTEM_ACTION_NETWORK)["status"], PublishJob.SystemOutcomeStatus.FAILED)
        self.assertEqual(job.getSystemOutcome(PublishJob.SYSTEM_GOOGLE_CALENDAR)["status"], PublishJob.SystemOutcomeStatus.PENDING)

    def test_persists_through_save_and_refresh(self):
        job = PublishJob.objects.create(kind=PublishJob.Kind.UPDATE, payload={})
        job.setSystemOutcome(PublishJob.SYSTEM_ZOOM, PublishJob.SystemOutcomeStatus.OK)
        job.save()
        job.refresh_from_db()
        self.assertEqual(job.getSystemOutcome(PublishJob.SYSTEM_ZOOM)["status"], PublishJob.SystemOutcomeStatus.OK)


class ResultContextSystemOutcomesTests(TestCase):
    def test_published_update_context_includes_system_outcomes(self):
        job = PublishJob(kind=PublishJob.Kind.UPDATE, status=PublishJob.Status.PUBLISHED, payload={})
        job.setSystemOutcome(PublishJob.SYSTEM_ZOOM, PublishJob.SystemOutcomeStatus.OK)
        job.setSystemOutcome(PublishJob.SYSTEM_ACTION_NETWORK, PublishJob.SystemOutcomeStatus.FAILED, "no browser")
        context = job.getResultContext()
        self.assertEqual(context["systemOutcomes"][PublishJob.SYSTEM_ZOOM]["status"], PublishJob.SystemOutcomeStatus.OK)
        self.assertEqual(context["systemOutcomes"][PublishJob.SYSTEM_ACTION_NETWORK]["status"], PublishJob.SystemOutcomeStatus.FAILED)
        # Untouched systems still show up as PENDING, not missing entirely -
        # the status page can render all three badges unconditionally.
        self.assertEqual(
            context["systemOutcomes"][PublishJob.SYSTEM_GOOGLE_CALENDAR]["status"],
            PublishJob.SystemOutcomeStatus.PENDING,
        )

    def test_published_cancel_context_includes_system_outcomes(self):
        job = PublishJob(kind=PublishJob.Kind.CANCEL, status=PublishJob.Status.PUBLISHED, payload={})
        context = job.getResultContext()
        self.assertIn("systemOutcomes", context)

    def test_published_direct_context_has_no_system_outcomes_key(self):
        # Only meaningful for kinds that can partially apply - DIRECT/
        # DELEGATED publish still gets exactly the same context as before.
        job = PublishJob(kind=PublishJob.Kind.DIRECT, status=PublishJob.Status.PUBLISHED, payload={})
        context = job.getResultContext()
        self.assertNotIn("systemOutcomes", context)
