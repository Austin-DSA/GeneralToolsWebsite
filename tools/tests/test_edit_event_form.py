"""EditEventForm (Full CRUD on Events plan §4.4): the edit form built on top
of NewEventForm.

Five deliberate differences from the create form are pinned here:

1. `owner` is deleted outright - "Never" editable per the plan, not a v1/v2
   scope question like eventType below.
2. `eventType` is disabled, not deleted - it must render (so the user can see
   what the event is) but a crafted POST must never be able to change it,
   because Django's disabled fields read from `initial`, not from POSTed
   data, regardless of what the client sends.
3. `ignoreResolveableConflics` (the live, deliberately-kept misspelling) is
   deleted - the edit preview never runs a conflict dry run in this phase, so
   offering to override a conflict we never checked for would be a lie.
4. startTime/endTime are snapped to 15-minute increments, because Action
   Network's date picker only ever selects :00/:15/:30/:45 and raises on
   anything else - and this must be done WITHOUT mutating NewEventForm's own
   class-level widgets, or the create form would silently change too.
5. `initialFromEvent` normalizes PostedEvents.timezone to one of the four
   aliases NewEventForm.timezone's ChoiceField actually offers (a stored row
   can legitimately hold the IANA spelling instead - see acceptedZoneFor).

The single most valuable test here is the round trip: submitting the edit
form completely unedited must produce an EventInfo that reports no changes at
all against the stored event (proven via tools.eventDiff, in
test_event_diff.py's companion round-trip test).
"""
import datetime

from django.test import TestCase

from tools.EventAutomation import ActionNetworkAutomation
from tools.forms import EditEventForm, NewEventForm, StaticTextWidget, acceptedZoneFor
from tools.models import PostedEvents


def makePostedEvent(**overrides):
    """Mirrors the _makeEvent/makePostedEvent factory convention used
    elsewhere in tools/tests/ (e.g. test_posted_event_identity.py,
    test_publish_jobs.py) - a plain local builder, no shared fixture."""
    start = datetime.datetime(2030, 7, 1, 23, 0, tzinfo=datetime.UTC)  # 18:00 America/Chicago
    end = datetime.datetime(2030, 7, 2, 0, 0, tzinfo=datetime.UTC)     # 19:00 America/Chicago
    fields = dict(
        title="Reading Group",
        start=start,
        end=end,
        timezone="America/Chicago",
        locationName="MonkeyWrench Books",
        streetAddress="110 N Loop Blvd E",
        city="Austin",
        state="TX",
        zip="78751",
        country="US",
        description="Chapter 4",
        instructions="Bring the book",
        dateCreated=start,
        datePublished=start,
        anManageLink="https://actionnetwork.org/events/reading-group/manage",
        anShareLink="https://actionnetwork.org/events/reading-group",
        gCalLink="https://www.google.com/calendar/event?eid=abc",
        zoomLink="https://us02web.zoom.us/j/1234567890",
        zoomAccount="events@austindsa.org",
        zoomRequired=True,
        eventType=ActionNetworkAutomation.ANTypes.HYBRID,
        reason="",
    )
    fields.update(overrides)
    return PostedEvents.objects.create(**fields)


def validEditPostData(event, **overrides):
    """A POST body for EditEventForm that matches `event` exactly - the
    "nothing edited" submission. Field names/values mirror
    EditEventForm.initialFromEvent(event) exactly, formatted the way the
    datetime-local widget expects."""
    data = {
        NewEventForm.Keys.TITLE: event.title,
        NewEventForm.Keys.DESCRIPTION: event.description,
        NewEventForm.Keys.EVENT_TYPE: str(event.eventType),
        NewEventForm.Keys.START_TIME: event.getStartLocalized().strftime("%Y-%m-%dT%H:%M"),
        NewEventForm.Keys.END_TIME: event.getEndLocalized().strftime("%Y-%m-%dT%H:%M"),
        NewEventForm.Keys.TIMEZONE: acceptedZoneFor(event.timezone),
        NewEventForm.Keys.INSTRUCTIONS: event.instructions,
        NewEventForm.Keys.LOCATION_NAME: event.locationName,
        NewEventForm.Keys.ADDRESS: event.streetAddress,
        NewEventForm.Keys.CITY: event.city,
        NewEventForm.Keys.STATE: event.state,
        NewEventForm.Keys.COUNTRY: event.country,
        NewEventForm.Keys.ZIP_CODE: event.zip,
    }
    data.update(overrides)
    return data


class OwnerFieldAbsentTests(TestCase):
    def test_owner_is_not_a_field_on_the_edit_form(self):
        event = makePostedEvent()
        form = EditEventForm(event=event)
        self.assertNotIn(NewEventForm.Keys.OWNER, form.fields)

    def test_posting_an_owner_value_has_no_effect_and_is_not_an_error(self):
        # There is no field to reject the value, and no field to read it
        # either - it is simply ignored, exactly as if it had never been sent.
        event = makePostedEvent()
        data = validEditPostData(event)
        data["owner"] = "Some Other Committee"
        form = EditEventForm(data, event=event)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertNotIn(NewEventForm.Keys.OWNER, form.cleaned_data)


class EventTypeDisabledTests(TestCase):
    def test_event_type_field_is_disabled(self):
        event = makePostedEvent(eventType=ActionNetworkAutomation.ANTypes.IN_PERSON)
        form = EditEventForm(event=event)
        self.assertTrue(form.fields[NewEventForm.Keys.EVENT_TYPE].disabled)

    def test_event_type_still_renders_the_events_real_value(self):
        event = makePostedEvent(eventType=ActionNetworkAutomation.ANTypes.IN_PERSON)
        form = EditEventForm(event=event)
        self.assertEqual(
            form.initial[NewEventForm.Keys.EVENT_TYPE], ActionNetworkAutomation.ANTypes.IN_PERSON,
        )

    def test_posting_a_different_event_type_is_silently_ignored_not_applied(self):
        # THE security property: disabled fields read from `initial`, never
        # from POST data - a crafted POST naming a different eventType must
        # not change what convertToEventInfo() derives.
        event = makePostedEvent(eventType=ActionNetworkAutomation.ANTypes.IN_PERSON)
        data = validEditPostData(event, eventType=str(ActionNetworkAutomation.ANTypes.VIRTUAL))
        form = EditEventForm(data, event=event)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data[NewEventForm.Keys.EVENT_TYPE], ActionNetworkAutomation.ANTypes.IN_PERSON)

    def test_zoom_required_still_derives_correctly_from_the_true_disabled_value(self):
        event = makePostedEvent(eventType=ActionNetworkAutomation.ANTypes.IN_PERSON, zoomRequired=False)
        data = validEditPostData(event, eventType=str(ActionNetworkAutomation.ANTypes.VIRTUAL))
        form = EditEventForm(data, event=event)
        self.assertTrue(form.is_valid(), form.errors)
        eventInfo = form.convertToEventInfo()
        self.assertEqual(eventInfo.eventType, ActionNetworkAutomation.ANTypes.IN_PERSON)
        self.assertFalse(eventInfo.zoomRequired)


class IgnoreResolveableConflictsAbsentTests(TestCase):
    def test_field_is_not_on_the_edit_form(self):
        event = makePostedEvent()
        form = EditEventForm(event=event)
        self.assertNotIn(NewEventForm.Keys.IGNORE_RESOLVEABLE_CONFLICTS, form.fields)


class TimezoneWarningOverrideTests(TestCase):
    """NewEventForm.timezoneWarning's copy is written for someone creating a
    brand new event (its second half is create-time-only advice about hiding
    a secret address before first publish) - neither line is actionable on
    an edit, so EditEventForm overrides the field with edit-appropriate copy
    rather than either deleting it or leaving the create-time text in place."""

    def test_edit_form_warning_text_differs_from_the_create_forms(self):
        event = makePostedEvent()
        editForm = EditEventForm(event=event)
        createForm = NewEventForm()
        self.assertNotEqual(
            editForm.fields["timezoneWarning"].initial,
            createForm.fields["timezoneWarning"].initial,
        )

    def test_edit_form_warning_does_not_mention_creating_or_hiding_an_address(self):
        event = makePostedEvent()
        form = EditEventForm(event=event)
        warningText = form.fields["timezoneWarning"].initial.lower()
        self.assertNotIn("creating", warningText)
        self.assertNotIn("secret", warningText)

    def test_edit_form_warning_still_uses_a_static_text_widget_and_is_not_required(self):
        event = makePostedEvent()
        form = EditEventForm(event=event)
        field = form.fields["timezoneWarning"]
        self.assertIsInstance(field.widget, StaticTextWidget)
        self.assertFalse(field.required)

    def test_new_event_form_copy_is_unchanged(self):
        # The instruction was explicit: don't touch NewEventForm's own field.
        createForm = NewEventForm()
        self.assertIn("creating", createForm.fields["timezoneWarning"].initial.lower())


class RequiredEventKwargTests(TestCase):
    def test_event_kwarg_is_required(self):
        with self.assertRaises(TypeError):
            EditEventForm()


class FifteenMinuteSnappingTests(TestCase):
    def test_widget_step_is_900_on_this_instance(self):
        event = makePostedEvent()
        form = EditEventForm(event=event)
        self.assertEqual(form.fields[NewEventForm.Keys.START_TIME].widget.attrs["step"], "900")
        self.assertEqual(form.fields[NewEventForm.Keys.END_TIME].widget.attrs["step"], "900")

    def test_new_event_form_widgets_are_not_mutated(self):
        # The regression this whole approach exists to prevent: NewEventForm's
        # startTime/endTime widget attrs are declared as CLASS attributes.
        # Instantiating EditEventForm (which sets step="900" on ITS fields)
        # must never leak onto NewEventForm - neither the shared base_fields
        # nor a brand new NewEventForm instance created afterward.
        event = makePostedEvent()
        EditEventForm(event=event)  # instantiate - this is the mutation risk
        self.assertEqual(NewEventForm.base_fields[NewEventForm.Keys.START_TIME].widget.attrs["step"], "60")
        self.assertEqual(NewEventForm.base_fields[NewEventForm.Keys.END_TIME].widget.attrs["step"], "60")
        freshCreateForm = NewEventForm()
        self.assertEqual(freshCreateForm.fields[NewEventForm.Keys.START_TIME].widget.attrs["step"], "60")
        self.assertEqual(freshCreateForm.fields[NewEventForm.Keys.END_TIME].widget.attrs["step"], "60")

    def test_rejects_a_start_time_seven_minutes_past_the_hour(self):
        event = makePostedEvent()
        data = validEditPostData(event, startTime="2030-07-01T18:07")
        form = EditEventForm(data, event=event)
        self.assertFalse(form.is_valid())
        self.assertIn(NewEventForm.Keys.START_TIME, form.errors)

    def test_accepts_a_start_time_on_a_fifteen_minute_boundary(self):
        event = makePostedEvent()
        data = validEditPostData(event, startTime="2030-07-01T18:15", endTime="2030-07-01T19:15")
        form = EditEventForm(data, event=event)
        self.assertTrue(form.is_valid(), form.errors)

    def test_rejects_an_end_time_off_the_boundary_too(self):
        event = makePostedEvent()
        data = validEditPostData(event, endTime="2030-07-01T19:14")
        form = EditEventForm(data, event=event)
        self.assertFalse(form.is_valid())
        self.assertIn(NewEventForm.Keys.END_TIME, form.errors)


class EndAfterStartTests(TestCase):
    def test_end_before_start_is_rejected(self):
        event = makePostedEvent()
        data = validEditPostData(event, startTime="2030-07-01T19:00", endTime="2030-07-01T18:00")
        form = EditEventForm(data, event=event)
        self.assertFalse(form.is_valid())

    def test_end_equal_to_start_is_rejected(self):
        event = makePostedEvent()
        data = validEditPostData(event, startTime="2030-07-01T18:00", endTime="2030-07-01T18:00")
        form = EditEventForm(data, event=event)
        self.assertFalse(form.is_valid())

    def test_end_after_start_is_accepted(self):
        event = makePostedEvent()
        data = validEditPostData(event)
        form = EditEventForm(data, event=event)
        self.assertTrue(form.is_valid(), form.errors)

    def test_new_event_form_itself_still_has_no_such_check(self):
        # Pin the "don't touch NewEventForm" boundary: the create form has no
        # end-after-start validation (confirmed by reading its clean* methods -
        # there is none), and this change must not add one there.
        data = {
            "title": "x", "description": "x", "eventType": "1", "timezone": "US/Central",
            "startTime": "2030-07-01T19:00", "endTime": "2030-07-01T18:00",
            "instructions": "x", "city": "Austin", "state": "TX", "country": "US",
        }
        form = NewEventForm(data)
        form.is_valid()
        self.assertNotIn("__all__", form.errors)
        self.assertNotIn(NewEventForm.Keys.START_TIME, form.errors)
        self.assertNotIn(NewEventForm.Keys.END_TIME, form.errors)


class InitialFromEventTests(TestCase):
    def test_maps_the_three_renamed_fields_correctly(self):
        # The three places the model's field name differs from the form's:
        # streetAddress -> address, zip -> zipcode (plus an int conversion),
        # and start/end (UTC, model) -> startTime/endTime (naive local, form).
        event = makePostedEvent(streetAddress="835 W Rundberg Ln", zip="78758")
        initial = EditEventForm.initialFromEvent(event)
        self.assertEqual(initial[NewEventForm.Keys.ADDRESS], "835 W Rundberg Ln")
        self.assertEqual(initial[NewEventForm.Keys.ZIP_CODE], 78758)
        self.assertIsInstance(initial[NewEventForm.Keys.ZIP_CODE], int)
        self.assertEqual(
            initial[NewEventForm.Keys.START_TIME], event.getStartLocalized().replace(tzinfo=None),
        )
        self.assertIsNone(initial[NewEventForm.Keys.START_TIME].tzinfo)

    def test_empty_zip_becomes_none_not_a_raise(self):
        event = makePostedEvent(zip="")
        initial = EditEventForm.initialFromEvent(event)
        self.assertIsNone(initial[NewEventForm.Keys.ZIP_CODE])

    def test_maps_the_remaining_fields(self):
        event = makePostedEvent()
        initial = EditEventForm.initialFromEvent(event)
        self.assertEqual(initial[NewEventForm.Keys.TITLE], event.title)
        self.assertEqual(initial[NewEventForm.Keys.DESCRIPTION], event.description)
        self.assertEqual(initial[NewEventForm.Keys.INSTRUCTIONS], event.instructions)
        self.assertEqual(initial[NewEventForm.Keys.LOCATION_NAME], event.locationName)
        self.assertEqual(initial[NewEventForm.Keys.CITY], event.city)
        self.assertEqual(initial[NewEventForm.Keys.STATE], event.state)
        self.assertEqual(initial[NewEventForm.Keys.COUNTRY], event.country)
        self.assertEqual(initial[NewEventForm.Keys.EVENT_TYPE], event.eventType)
        self.assertEqual(
            initial[NewEventForm.Keys.START_TIME], event.getStartLocalized().replace(tzinfo=None),
        )
        self.assertEqual(
            initial[NewEventForm.Keys.END_TIME], event.getEndLocalized().replace(tzinfo=None),
        )

    def test_timezone_normalizes_iana_spelling_to_the_accepted_alias(self):
        # The found-and-fixed bug: a row stored with the IANA spelling used to
        # produce an initial value the ChoiceField doesn't offer at all.
        event = makePostedEvent(timezone="America/Chicago")
        initial = EditEventForm.initialFromEvent(event)
        self.assertEqual(initial[NewEventForm.Keys.TIMEZONE], "US/Central")

    def test_timezone_already_an_accepted_alias_passes_through_unchanged(self):
        event = makePostedEvent(timezone="US/Eastern")
        initial = EditEventForm.initialFromEvent(event)
        self.assertEqual(initial[NewEventForm.Keys.TIMEZONE], "US/Eastern")


class AcceptedZoneForTests(TestCase):
    def test_iana_name_maps_to_its_accepted_alias(self):
        self.assertEqual(acceptedZoneFor("America/Chicago"), "US/Central")
        self.assertEqual(acceptedZoneFor("America/New_York"), "US/Eastern")
        self.assertEqual(acceptedZoneFor("America/Denver"), "US/Mountain")
        self.assertEqual(acceptedZoneFor("America/Los_Angeles"), "US/Pacific")

    def test_accepted_alias_passes_through_unchanged(self):
        self.assertEqual(acceptedZoneFor("US/Central"), "US/Central")

    def test_unmappable_zone_returns_none_not_a_default(self):
        self.assertIsNone(acceptedZoneFor("Europe/Berlin"))


class RoundTripUneditedSubmitTests(TestCase):
    """The single most valuable test in this module: an unedited submit must
    produce an EventInfo that matches the stored event field-by-field (modulo
    the zip int-vs-string and timezone-alias-vs-IANA quirks that are the
    documented job of tools.eventDiff to absorb, not of this form)."""

    def test_form_is_valid_when_seeded_from_initialFromEvent_and_touched_nothing(self):
        event = makePostedEvent()
        data = validEditPostData(event)
        form = EditEventForm(data, event=event)
        self.assertTrue(form.is_valid(), form.errors)

    def test_unedited_eventinfo_matches_the_stored_event_field_by_field(self):
        event = makePostedEvent()
        form = EditEventForm(validEditPostData(event), event=event)
        self.assertTrue(form.is_valid(), form.errors)
        eventInfo = form.convertToEventInfo()

        self.assertEqual(eventInfo.title, event.title)
        self.assertEqual(eventInfo.description, event.description)
        self.assertEqual(eventInfo.instructions, event.instructions)
        self.assertEqual(eventInfo.locationName, event.locationName)
        self.assertEqual(eventInfo.streetAddress, event.streetAddress)
        self.assertEqual(eventInfo.city, event.city)
        self.assertEqual(eventInfo.state, event.state)
        self.assertEqual(str(eventInfo.zip), str(event.zip))
        self.assertEqual(eventInfo.country, event.country)
        self.assertEqual(eventInfo.eventType, event.eventType)
        self.assertEqual(eventInfo.start.utc(), event.getStartLocalized())
        self.assertEqual(eventInfo.end.utc(), event.getEndLocalized())

    def test_seeding_from_initialFromEvent_directly_also_round_trips(self):
        # Same proof, but going through initialFromEvent's actual return value
        # (formatted for the datetime-local widget) rather than the test's own
        # hand-built POST body, in case the two ever drift apart.
        event = makePostedEvent()
        initial = EditEventForm.initialFromEvent(event)
        data = {
            NewEventForm.Keys.TITLE: initial[NewEventForm.Keys.TITLE],
            NewEventForm.Keys.DESCRIPTION: initial[NewEventForm.Keys.DESCRIPTION],
            NewEventForm.Keys.EVENT_TYPE: str(initial[NewEventForm.Keys.EVENT_TYPE]),
            NewEventForm.Keys.START_TIME: initial[NewEventForm.Keys.START_TIME].strftime("%Y-%m-%dT%H:%M"),
            NewEventForm.Keys.END_TIME: initial[NewEventForm.Keys.END_TIME].strftime("%Y-%m-%dT%H:%M"),
            NewEventForm.Keys.TIMEZONE: initial[NewEventForm.Keys.TIMEZONE],
            NewEventForm.Keys.INSTRUCTIONS: initial[NewEventForm.Keys.INSTRUCTIONS],
            NewEventForm.Keys.LOCATION_NAME: initial[NewEventForm.Keys.LOCATION_NAME],
            NewEventForm.Keys.ADDRESS: initial[NewEventForm.Keys.ADDRESS],
            NewEventForm.Keys.CITY: initial[NewEventForm.Keys.CITY],
            NewEventForm.Keys.STATE: initial[NewEventForm.Keys.STATE],
            NewEventForm.Keys.COUNTRY: initial[NewEventForm.Keys.COUNTRY],
            NewEventForm.Keys.ZIP_CODE: initial[NewEventForm.Keys.ZIP_CODE],
        }
        form = EditEventForm(data, event=event)
        self.assertTrue(form.is_valid(), form.errors)
        eventInfo = form.convertToEventInfo()
        self.assertEqual(eventInfo.title, event.title)
        self.assertEqual(eventInfo.start.utc(), event.getStartLocalized())
