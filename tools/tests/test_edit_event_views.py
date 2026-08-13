"""The edit-a-published-event flow: detail-page affordance -> edit form ->
change preview -> confirmed UPDATE job -> result page.

Two properties are load-bearing here and most of this file exists to pin them:

1. **Only the confirm route creates a job.** Rendering the form or the preview
   must never enqueue anything, so a refresh or a back-button cannot publish.
2. **Authorization is two-layered and re-checked.** Holding editEvent is not
   enough - the viewer must also be the event's creator or one of its owner's
   authorizers, and eventViews asks tasks._userCanActOnPostedEvent (the same
   function the worker re-runs) rather than keeping its own copy of the rule.

DEMO_MODE is forced on throughout, because eventViews.EDITING_REQUIRES_DEMO_MODE
gates the whole flow until Phase 4 (the Action Network Selenium update) lands.
The one suite that does NOT force it asserts exactly that gate.
"""
import datetime
from unittest import mock

from django.template.loader import get_template
from django.test import TestCase
from django.urls import reverse

from tools import eventViews
from tools.forms import EditEventForm
from tools.models import EventOwners, PostedEvents, PublishJob
from tools.tests.support import LoginClientMixin, UserFactory, fastHashing

FUTURE = datetime.datetime(2030, 1, 1, tzinfo=datetime.UTC)
EVENT_START = datetime.datetime(2030, 7, 1, 23, 0, tzinfo=datetime.UTC)  # 18:00 US/Central
EVENT_END = datetime.datetime(2030, 7, 2, 0, 0, tzinfo=datetime.UTC)     # 19:00 US/Central


def demoMode():
    """The house idiom (see test_publish_task.py): override_settings does NOT
    work here, because this codebase reads the settings MODULE directly
    (`import settings`) rather than django.conf.settings, and override_settings
    only patches the lazy django.conf wrapper."""
    return mock.patch.object(eventViews.settings, "DEMO_MODE", True)


def makePostedEvent(**overrides):
    """A fully editable row: every remote identifier present, published, and a
    timezone spelled the way the form's allowlist spells it."""
    fields = dict(
        title="Reading Group",
        start=EVENT_START, end=EVENT_END,
        timezone="US/Central",
        locationName="Little Walnut Creek Library",
        streetAddress="835 W Rundberg Ln",
        city="Austin", state="TX", zip="78758", country="US",
        description="Chapter reading group",
        instructions="Look for the red banner",
        dateCreated=EVENT_START, datePublished=EVENT_START,
        anManageLink="https://an.example/manage",
        anShareLink="https://an.example/share",
        gCalLink="https://gcal.example/event",
        zoomLink="https://zoom.example/j/123",
        zoomAccount="events@austindsa.org",
        zoomRequired=True,
        eventType=2,  # HYBRID
        zoomMeetingId="123",
        gCalEventId="gcal-abc",
        status=PostedEvents.Status.PUBLISHED,
        reason="",
    )
    fields.update(overrides)
    return PostedEvents.objects.create(**fields)


def editFormData(**overrides):
    """A valid EditEventForm POST. No owner and no ignoreResolveableConflics -
    EditEventForm removes both. eventType is included deliberately: the field is
    disabled, so Django must ignore whatever is posted here."""
    data = {
        "title": "Reading Group",
        "description": "Chapter reading group",
        "eventType": "2",
        # Matches makePostedEvent's stored zone, because this is the "nothing
        # changed" body: EditEventForm pre-selects the row's own zone, so an
        # untouched form posts it straight back. Overriding this key is how a
        # test moves an event to another clock deliberately.
        "timezone": "US/Central",
        "startTime": "2030-07-01T18:00",
        # Length is two inputs; the form derives the end from their sum.
        "durationHours": "1",
        "durationMinutes": "0",
        "instructions": "Look for the red banner",
        "locationName": "Little Walnut Creek Library",
        "address": "835 W Rundberg Ln",
        "city": "Austin",
        "state": "TX",
        "country": "US",
        "zipcode": "78758",
    }
    data.update(overrides)
    return data


class EditEventFixtureMixin(LoginClientMixin):
    def buildCast(self):
        self.owner = EventOwners.objects.create(
            name="Education Committee", isPermanent=True, expiration=FUTURE,
        )
        self.authorizer = UserFactory.make(
            "authorizer", perms=("editEvent", "viewPublishedEventList"),
        )
        self.owner.authorizers.add(self.authorizer)
        # Holds the permission but has no relationship to this event - the
        # single most important negative case.
        self.bystander = UserFactory.make(
            "bystander", perms=("editEvent", "viewPublishedEventList"),
        )
        # The original delegated requester: allowed to edit their own event
        # after approval, without being an authorizer (plan §4.6).
        self.requester = UserFactory.make(
            "requester", perms=("editEvent", "viewPublishedEventList"),
        )
        self.viewer = UserFactory.make("viewer", perms=("viewPublishedEventList",))
        self.event = makePostedEvent(owner=self.owner, creator=self.requester)

    def editUrl(self, event=None):
        return reverse("event-edit", kwargs={"pk": (event or self.event).id})

    def confirmUrl(self, event=None):
        return reverse("event-edit-confirm", kwargs={"pk": (event or self.event).id})


@fastHashing
class EditEventAuthorizationTests(EditEventFixtureMixin, TestCase):
    def setUp(self):
        self.buildCast()

    def test_owner_authorizer_may_open_the_form(self):
        self.loginAs(self.authorizer)
        with demoMode():
            response = self.client.get(self.editUrl())
        self.assertEqual(response.status_code, 200)

    def test_original_requester_may_open_the_form(self):
        self.loginAs(self.requester)
        with demoMode():
            response = self.client.get(self.editUrl())
        self.assertEqual(response.status_code, 200)

    def test_permission_holder_with_no_relationship_is_refused(self):
        self.loginAs(self.bystander)
        with demoMode():
            response = self.client.get(self.editUrl())
        self.assertEqual(response.status_code, 403)

    def test_viewer_without_the_permission_is_refused(self):
        self.loginAs(self.viewer)
        with demoMode():
            response = self.client.get(self.editUrl())
        # permission_required sends them to login rather than 403 - either way
        # they never reach the form.
        self.assertNotEqual(response.status_code, 200)

    def test_confirm_is_refused_for_an_unrelated_permission_holder(self):
        self.loginAs(self.bystander)
        with demoMode():
            response = self.client.post(self.confirmUrl(), editFormData(title="Hijacked"))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(PublishJob.objects.count(), 0)
        self.event.refresh_from_db()
        self.assertEqual(self.event.title, "Reading Group")

    def test_confirm_rejects_a_GET(self):
        self.loginAs(self.authorizer)
        with demoMode():
            response = self.client.get(self.confirmUrl())
        self.assertEqual(response.status_code, 405)
        self.assertEqual(PublishJob.objects.count(), 0)


@fastHashing
class EditEventUneditableRowTests(EditEventFixtureMixin, TestCase):
    """Rows Echo must refuse to edit, each for a different honest reason."""

    def setUp(self):
        self.buildCast()

    def assertRefusedSaying(self, event, fragment):
        self.loginAs(self.authorizer)
        with demoMode():
            response = self.client.get(self.editUrl(event))
        self.assertEqual(response.status_code, 403)
        self.assertIn(fragment, response.content.decode())

    def test_cancelled_event_cannot_be_edited(self):
        event = makePostedEvent(owner=self.owner, status=PostedEvents.Status.CANCELLED)
        self.assertRefusedSaying(event, "cancelled")

    def test_missing_gcal_identifier_names_google_calendar(self):
        event = makePostedEvent(owner=self.owner, gCalEventId=None)
        self.assertRefusedSaying(event, "Google Calendar")

    def test_missing_zoom_identifier_names_zoom_when_zoom_is_required(self):
        event = makePostedEvent(owner=self.owner, zoomMeetingId=None, zoomRequired=True)
        self.assertRefusedSaying(event, "Zoom")

    def test_an_iana_timezone_spelling_is_still_editable(self):
        # "America/Chicago" is the same zone as the allowlisted "US/Central",
        # just spelled the other way. It must normalize, not block.
        event = makePostedEvent(owner=self.owner, timezone="America/Chicago")
        self.loginAs(self.authorizer)
        with demoMode():
            response = self.client.get(self.editUrl(event))
        self.assertEqual(response.status_code, 200)
        # The zone is no longer an initial value - it is not a field. What has
        # to normalize is the zone the form will publish the edit in.
        self.assertEqual(response.context["form"].eventZoneName(), "US/Central")

    def test_a_timezone_the_form_cannot_offer_is_refused_with_the_real_reason(self):
        # Not "select a valid choice" from a form the user can't fix - the
        # event genuinely cannot be expressed in this form's four zones.
        event = makePostedEvent(owner=self.owner, timezone="Europe/Berlin")
        self.assertRefusedSaying(event, "Europe/Berlin")

    def test_missing_zoom_identifier_is_fine_when_the_event_has_no_zoom(self):
        # An in-person event legitimately has no meeting; a null id there is
        # the truth, not a gap, and must not block editing.
        event = makePostedEvent(owner=self.owner, zoomMeetingId=None,
                                zoomRequired=False, eventType=0)
        self.loginAs(self.authorizer)
        with demoMode():
            response = self.client.get(self.editUrl(event))
        self.assertEqual(response.status_code, 200)


@fastHashing
class EditEventLockedFieldRenderingTests(EditEventFixtureMixin, TestCase):
    """Fields that cannot be changed must LOOK unchangeable and say why.

    The server-side guarantees are pinned elsewhere (owner is deleted from the
    form; eventType is disabled, so Django ignores what is POSTed - see
    test_event_type_cannot_be_changed_by_posting_a_different_value). This suite
    covers the other half: a locked control that renders identically to an
    editable one reads as a broken page, and a user who cannot see WHY a field
    is locked has no way to find the operation that does what they wanted.
    """

    def setUp(self):
        self.buildCast()
        self.loginAs(self.authorizer)

    def getForm(self):
        with demoMode():
            return self.client.get(self.editUrl())

    def test_owner_is_shown_read_only_rather_than_omitted(self):
        """EditEventForm deletes owner outright, so there is no widget to
        disable - the template renders it as static text instead. Dropping it
        silently would leave the edit form unable to answer "who owns this",
        which is the very thing that decides who may edit it."""
        response = self.getForm()
        self.assertNotIn("owner", response.context["form"].fields)
        self.assertContains(response, 'data-field="owner"')
        self.assertContains(response, self.owner.name)
        self.assertContains(response, "form-field-static")

    def test_owner_row_has_no_input_to_post(self):
        """Read-only here means "no form control at all", not "an input the
        server happens to ignore"."""
        response = self.getForm()
        ownerRow = response.content.decode().split('data-field="owner"')[1].split("</div>")[0]
        self.assertNotIn("<input", ownerRow)
        self.assertNotIn("<select", ownerRow)

    def test_locked_fields_carry_the_locked_styling_and_badge(self):
        response = self.getForm()
        self.assertContains(response, "form-row-locked")
        self.assertContains(response, "badge-locked")
        # Owner and eventType, and nothing else, are locked on this form.
        self.assertEqual(response.content.decode().count("badge-locked"), 2)

    def test_event_type_renders_as_a_disabled_control(self):
        """disabled=True is the security property; this asserts the browser is
        actually told about it, which is what makes .form-field:disabled apply
        and stop the control looking editable."""
        response = self.getForm()
        self.assertTrue(response.context["form"].fields["eventType"].disabled)
        eventTypeRow = response.content.decode().split('data-field="eventType"')[1].split("</select>")[0]
        self.assertIn("disabled", eventTypeRow)
        self.assertIn("form-row-locked", response.content.decode().split('data-field="eventType"')[0][-120:])

    def test_the_timezone_picker_preselects_this_rows_own_zone(self):
        """Not the chapter default. The pre-selection IS the mechanism that keeps
        an untouched save from moving the event - the control posts back whatever
        it was seeded with - so it has to be verified on the rendered page and not
        just in `initial`: an unselected <option> set makes the browser fall back
        to the first one, which is Central, silently dragging every non-Central
        event to the chapter zone on any edit at all.
        """
        event = makePostedEvent(owner=self.owner, timezone="US/Pacific")
        with demoMode():
            body = self.client.get(self.editUrl(event)).content.decode()
        self.assertIn('<option value="US/Pacific" selected>Pacific</option>', body)
        self.assertNotIn('<option value="US/Central" selected>', body)

    def test_the_timezone_picker_preselects_an_iana_stored_zone_too(self):
        """PostedEvents.timezone is a free CharField and may hold the IANA
        spelling, which the control does not offer as a value. initialFromEvent
        normalizes it - without that the control renders with nothing selected
        and every submit fails "Select a valid choice"."""
        event = makePostedEvent(owner=self.owner, timezone="America/New_York")
        with demoMode():
            body = self.client.get(self.editUrl(event)).content.decode()
        self.assertIn('<option value="US/Eastern" selected>Eastern</option>', body)

    def test_each_locked_field_explains_why_it_is_locked(self):
        response = self.getForm()
        self.assertContains(response, "The owner cannot be changed after an event is published")
        self.assertContains(response, "The event type (In Person / Virtual / Hybrid) cannot be changed here")

    def test_the_locked_treatment_follows_the_disabled_flag_not_a_field_name(self):
        """The template branches on field.field.disabled, so disabling a
        different field in forms.py later cannot leave it rendering as though
        it were still editable."""
        response = self.getForm()
        body = response.content.decode()
        for name, field in response.context["form"].fields.items():
            if field.disabled:
                marker = f'data-field="{name}"'
                self.assertIn(marker, body)
                rowStart = body.index(marker)
                self.assertIn("form-row-locked", body[max(0, rowStart - 120):rowStart])

    def templateSource(self, name):
        with open(get_template(name).origin.name, encoding="utf-8") as handle:
            return handle.read()

    def hiddenFor(self, eventType):
        event = makePostedEvent(owner=self.owner, eventType=eventType)
        with demoMode():
            response = self.client.get(self.editUrl(event))
        return response, response.context["form"].irrelevantFieldNames

    def assertRowHidden(self, body, name, hidden=True):
        marker = f'data-field="{name}"'
        self.assertIn(marker, body)
        rowStart = body.index(marker)
        rowTag = body[rowStart:rowStart + 80]
        if hidden:
            self.assertIn("display: none", rowTag)
        else:
            self.assertNotIn("display: none", rowTag)

    def test_an_in_person_event_shows_the_address_block_and_the_timezone_notice(self):
        """The only type where the notice is true: for In Person,
        ActionNetworkAutomation never touches AN's timezone dropdown, so AN
        reads the time as local to the address instead."""
        response, hidden = self.hiddenFor(0)
        self.assertEqual(hidden, ())
        self.assertNotContains(response, 'style="display: none"')

    def test_a_hybrid_event_keeps_its_address_but_hides_the_timezone_notice(self):
        """The notice says Echo does not send the timezone to Action Network.
        That is true for In Person only - for Hybrid the automation DOES set
        AN's timezone dropdown, so showing it here would be flatly wrong. But
        a hybrid event has a real location, so the address block stays."""
        response, hidden = self.hiddenFor(2)
        self.assertEqual(hidden, ("timezoneWarning",))
        body = response.content.decode()
        self.assertRowHidden(body, "timezoneWarning")
        for name in ("locationName", "address", "city", "zipcode"):
            with self.subTest(field=name):
                self.assertRowHidden(body, name, hidden=False)

    def test_a_virtual_event_hides_the_address_block_and_the_timezone_notice(self):
        """A virtual event has no physical location, so the address fields are
        dead space and the notice describes reconciling the zone with an
        address that does not exist."""
        response, hidden = self.hiddenFor(1)
        body = response.content.decode()
        for name in ("locationName", "address", "city", "state", "country",
                     "zipcode", "timezoneWarning"):
            with self.subTest(field=name):
                self.assertIn(name, hidden)
                self.assertRowHidden(body, name)

    def test_the_edit_form_agrees_with_the_create_forms_javascript(self):
        """Both forms decide the same two things - address block hidden for
        Virtual, timezone notice shown only for In Person. They are
        implemented differently (JS there, server-side here) and drifting
        apart would mean the same event type explains itself two ways."""
        template = (self.templateSource("tools/new-event/new.html")
                    + self.templateSource("tools/new-delegated-event/new.html"))
        for name in EditEventForm.LOCATION_FIELDS:
            self.assertIn(f'"{name}"', template)
        self.assertIn(f'"{EditEventForm.TIMEZONE_NOTICE_FIELD}"', template)
        # Virtual is 1 and In Person is 0 in both places.
        self.assertIn('newVal == "1"', template)
        self.assertIn('newVal == "0"', template)

    def test_the_hidden_rows_still_render_their_inputs_so_they_survive_a_save(self):
        """Hidden, not skipped. convertToEventInfo() reads every one of these
        fields on submit - an unrendered input posts nothing, which would blank
        the stored values on the first edit of a virtual event."""
        event = makePostedEvent(owner=self.owner, eventType=1)
        with demoMode():
            response = self.client.get(self.editUrl(event))
        body = response.content.decode()
        for name in ("locationName", "city", "zipcode"):
            with self.subTest(field=name):
                self.assertIn(f'name="{name}"', body)
                self.assertIn(name, response.context["form"].fields)

    def test_the_time_fields_are_never_hidden_on_a_virtual_event(self):
        """Guards the hidden set against creeping past the address block -
        a virtual event still has a start and a length."""
        event = makePostedEvent(owner=self.owner, eventType=1)
        with demoMode():
            response = self.client.get(self.editUrl(event))
        hidden = response.context["form"].irrelevantFieldNames
        for name in ("startTime", "durationHours", "durationMinutes", "title", "description"):
            self.assertNotIn(name, hidden)

    def test_the_fifteen_minute_time_constraint_is_stated_before_it_is_enforced(self):
        """clean_startTime rejects off-boundary times. Without help text the
        first time a user learns that is a validation error on save."""
        response = self.getForm()
        self.assertContains(response, "Must land on a 15-minute mark")
        self.assertContains(response, 'step="900"')

    def test_editable_fields_are_not_marked_locked(self):
        response = self.getForm()
        body = response.content.decode()
        for name in ("title", "description", "locationName", "startTime", "durationHours"):
            marker = f'data-field="{name}"'
            self.assertIn(marker, body)
            rowStart = body.index(marker)
            self.assertNotIn("form-row-locked", body[max(0, rowStart - 120):rowStart])


@fastHashing
class EditEventPreviewTests(EditEventFixtureMixin, TestCase):
    def setUp(self):
        self.buildCast()
        self.loginAs(self.authorizer)

    def test_posting_the_form_previews_without_enqueueing_anything(self):
        with demoMode():
            response = self.client.post(self.editUrl(), editFormData(title="Reading Group v2"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PublishJob.objects.count(), 0,
                         "the preview screen must never create a job")
        self.event.refresh_from_db()
        self.assertEqual(self.event.title, "Reading Group")

    def test_preview_lists_the_changed_field_and_its_systems(self):
        with demoMode():
            response = self.client.post(self.editUrl(), editFormData(title="Reading Group v2"))
        changes = response.context["changes"]
        self.assertEqual([change.label for change in changes], ["Title"])
        self.assertEqual(response.context["systemsTouched"],
                         ["Action Network", "Zoom", "Google Calendar"])

    def test_preview_of_an_untouched_form_shows_no_changes(self):
        with demoMode():
            response = self.client.post(self.editUrl(), editFormData())
        self.assertEqual(response.context["changes"], [])

    def test_invalid_form_returns_to_the_edit_screen(self):
        with demoMode():
            response = self.client.post(self.editUrl(), editFormData(startTime="2030-07-01T18:07"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        self.assertEqual(PublishJob.objects.count(), 0)


@fastHashing
class EditEventConfirmTests(EditEventFixtureMixin, TestCase):
    def setUp(self):
        self.buildCast()
        self.loginAs(self.authorizer)

    def postConfirm(self, **overrides):
        # Patch the task so these tests assert on the job ROW, not on what the
        # worker then does with it (that is test_update_cancel_jobs.py's job).
        with demoMode(), mock.patch.object(eventViews, "publishEventJob") as enqueue:
            response = self.client.post(self.confirmUrl(), editFormData(**overrides))
        return response, enqueue

    def test_confirm_creates_one_update_job_and_enqueues_it(self):
        response, enqueue = self.postConfirm(title="Reading Group v2")
        job = PublishJob.objects.get()
        self.assertEqual(job.kind, PublishJob.Kind.UPDATE)
        self.assertEqual(job.postedEvent_id, self.event.id)
        self.assertEqual(job.creator_id, self.authorizer.id)
        self.assertEqual(job.owner_id, self.owner.id)
        enqueue.assert_called_once_with(job.id)
        self.assertRedirects(response, reverse("publish-status", kwargs={"jobId": job.id}),
                             fetch_redirect_response=False)

    def test_payload_carries_updates_own_version_not_publishes(self):
        self.postConfirm(title="Reading Group v2")
        payload = PublishJob.objects.get().payload
        self.assertEqual(payload["payloadVersion"], PublishJob.UPDATE_PAYLOAD_VERSION)
        # An override for a conflict check that never ran would be a lie.
        self.assertNotIn("ignoreResolveableConflicts", payload)

    def test_payload_round_trips_through_the_worker_rehydrator(self):
        # The payload is only useful if tasks._rehydrateEventInfo can read it;
        # asserting the dict's keys in isolation would pass while the contract
        # between the two silently broke.
        from tools import tasks
        # Only the start moves now - the end follows it, because the form
        # carries a length rather than a second datetime. The old version of
        # this test had to move both to avoid a zero-length event.
        self.postConfirm(title="Reading Group v2", startTime="2030-07-01T19:00")
        eventInfo = tasks._rehydrateEventInfo(PublishJob.objects.get().payload)
        self.assertEqual(eventInfo.title, "Reading Group v2")
        self.assertEqual(eventInfo.start.wallTime.hour, 19)
        self.assertEqual(eventInfo.start.zoneName, "US/Central")

    def test_event_type_cannot_be_changed_by_posting_a_different_value(self):
        # eventType is a disabled field: Django ignores POSTed values and uses
        # initial. Changing it is a create/delete wearing an edit's clothing
        # (plan §4.4), so this is a real guarantee, not a UI hint.
        self.postConfirm(eventType="0", title="Reading Group v2")
        self.assertEqual(PublishJob.objects.get().payload["eventType"], 2)

    def test_confirming_an_unchanged_form_creates_no_job(self):
        response, enqueue = self.postConfirm()
        self.assertEqual(PublishJob.objects.count(), 0)
        enqueue.assert_not_called()
        self.assertRedirects(response, reverse("event-detail", kwargs={"pk": self.event.id}),
                             fetch_redirect_response=False)

    def test_a_second_confirm_joins_the_in_flight_job_instead_of_starting_another(self):
        self.postConfirm(title="Reading Group v2")
        firstJob = PublishJob.objects.get()
        self.assertEqual(firstJob.status, PublishJob.Status.PENDING)
        response, enqueue = self.postConfirm(title="Reading Group v3")
        self.assertEqual(PublishJob.objects.count(), 1,
                         "two edits of one event must not race through the single worker")
        enqueue.assert_not_called()
        self.assertRedirects(response, reverse("publish-status", kwargs={"jobId": firstJob.id}),
                             fetch_redirect_response=False)

    def test_a_finished_job_does_not_block_a_later_edit(self):
        self.postConfirm(title="Reading Group v2")
        finished = PublishJob.objects.get()
        finished.status = PublishJob.Status.PUBLISHED
        finished.save()
        self.postConfirm(title="Reading Group v3")
        self.assertEqual(PublishJob.objects.count(), 2)


@fastHashing
class EditingDisabledOffTheDemoBoxTests(EditEventFixtureMixin, TestCase):
    """EDITING_REQUIRES_DEMO_MODE: the real update path still raises
    NotImplementedError (Phase 4), so the UI refuses before a job row exists
    rather than handing the user a traceback on the status page."""

    def setUp(self):
        self.buildCast()
        self.loginAs(self.authorizer)

    def test_form_is_unavailable(self):
        with mock.patch.object(eventViews.settings, "DEMO_MODE", False):
            response = self.client.get(self.editUrl())
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "tools/edit-event/unavailable.html")

    def test_confirm_creates_no_job(self):
        with mock.patch.object(eventViews.settings, "DEMO_MODE", False):
            response = self.client.post(self.confirmUrl(), editFormData(title="Reading Group v2"))
        self.assertTemplateUsed(response, "tools/edit-event/unavailable.html")
        self.assertEqual(PublishJob.objects.count(), 0)

    def test_the_gate_is_a_single_flag_that_phase_4_removes(self):
        # If this constant is gone, Phase 4 has landed and this whole suite
        # should be deleted along with it.
        self.assertTrue(eventViews.EDITING_REQUIRES_DEMO_MODE)


@fastHashing
class EventDetailAndListAffordanceTests(EditEventFixtureMixin, TestCase):
    def setUp(self):
        self.buildCast()

    def detailContext(self, user):
        self.loginAs(user)
        return self.client.get(reverse("event-detail", kwargs={"pk": self.event.id})).context

    def test_authorizer_sees_the_edit_affordance(self):
        self.assertTrue(self.detailContext(self.authorizer)["canEdit"])

    def test_permission_holder_with_no_relationship_is_told_why_not(self):
        context = self.detailContext(self.bystander)
        self.assertFalse(context["canEdit"])
        self.assertIn("Education Committee", context["cannotEditReason"])

    def test_plain_viewer_is_told_nothing(self):
        # Someone without editEvent should not see a control they could never
        # use, nor an explanation of a feature that isn't theirs.
        context = self.detailContext(self.viewer)
        self.assertFalse(context["canEdit"])
        self.assertEqual(context["cannotEditReason"], "")

    def test_list_marks_each_row_for_the_viewer(self):
        self.loginAs(self.authorizer)
        response = self.client.get(reverse("event-list"))
        rows = list(response.context["object_list"])
        self.assertTrue(all(row.viewerCanEdit for row in rows))

    def test_list_marks_nothing_editable_for_a_plain_viewer(self):
        self.loginAs(self.viewer)
        response = self.client.get(reverse("event-list"))
        rows = list(response.context["object_list"])
        self.assertFalse(any(row.viewerCanEdit for row in rows))


@fastHashing
class UpdateJobResultPageTests(EditEventFixtureMixin, TestCase):
    """A terminal UPDATE job lands on the three-badge result page, not on the
    publish success page - an update can half-apply across three systems and
    the page has to be able to say so."""

    def setUp(self):
        self.buildCast()
        self.loginAs(self.authorizer)

    def makeTerminalJob(self, **outcomes):
        job = PublishJob.objects.create(
            kind=PublishJob.Kind.UPDATE, payload={}, creator=self.authorizer,
            owner=self.owner, postedEvent=self.event,
            status=PublishJob.Status.PUBLISHED,
        )
        for system, status in outcomes.items():
            job.setSystemOutcome(getattr(PublishJob, system), status)
        job.save()
        return job

    def test_renders_the_update_result_template_with_three_labelled_rows(self):
        job = self.makeTerminalJob(
            SYSTEM_ACTION_NETWORK="OK", SYSTEM_ZOOM="OK", SYSTEM_GOOGLE_CALENDAR="OK",
        )
        response = self.client.get(reverse("publish-status", kwargs={"jobId": job.id}))
        self.assertTemplateUsed(response, "tools/edit-event/updated.html")
        self.assertEqual([row["label"] for row in response.context["systemOutcomes"]],
                         ["Action Network", "Zoom", "Google Calendar"])

    def test_a_partial_failure_is_visible_rather_than_collapsed(self):
        job = self.makeTerminalJob(
            SYSTEM_ACTION_NETWORK="OK", SYSTEM_ZOOM="FAILED", SYSTEM_GOOGLE_CALENDAR="SKIPPED",
        )
        response = self.client.get(reverse("publish-status", kwargs={"jobId": job.id}))
        statuses = {row["label"]: row["status"] for row in response.context["systemOutcomes"]}
        self.assertEqual(statuses,
                         {"Action Network": "OK", "Zoom": "FAILED", "Google Calendar": "SKIPPED"})

    def test_a_partial_failure_does_not_claim_the_event_was_updated(self):
        # The job status is PUBLISHED either way; only the per-system outcomes
        # know the change half-landed, and the headline must follow them.
        job = self.makeTerminalJob(SYSTEM_ACTION_NETWORK="OK", SYSTEM_ZOOM="FAILED")
        response = self.client.get(reverse("publish-status", kwargs={"jobId": job.id}))
        self.assertTrue(response.context["anySystemFailed"])
        self.assertContains(response, "Event partly updated")

    def test_a_clean_run_says_the_event_was_updated(self):
        job = self.makeTerminalJob(
            SYSTEM_ACTION_NETWORK="OK", SYSTEM_ZOOM="OK", SYSTEM_GOOGLE_CALENDAR="SKIPPED",
        )
        response = self.client.get(reverse("publish-status", kwargs={"jobId": job.id}))
        self.assertFalse(response.context["anySystemFailed"])

    def test_a_system_nothing_wrote_reads_as_pending_not_as_success(self):
        job = self.makeTerminalJob(SYSTEM_ACTION_NETWORK="OK")
        response = self.client.get(reverse("publish-status", kwargs={"jobId": job.id}))
        statuses = {row["label"]: row["status"] for row in response.context["systemOutcomes"]}
        self.assertEqual(statuses["Zoom"], "PENDING")
