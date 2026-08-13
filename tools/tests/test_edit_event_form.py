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
4. A legacy row's own duration is added to the duration dropdown's choices
   when it is not one of the standard 15-minute steps, so an event published
   before that field existed can still be edited without its end time being
   silently moved - and this must be done WITHOUT mutating NewEventForm's own
   class-level choices, or the create form would offer it too.
   (The 15-minute rule itself now lives on NewEventForm, since the create
   form can no longer produce an off-boundary time either.)
5. `initialFromEvent` PRE-SELECTS the row's own zone in NewEventForm.timezone's
   ChoiceField, normalized to one of the four aliases the field actually offers
   (a stored row can legitimately hold the IANA spelling instead - see
   acceptedZoneFor). That pre-selection is what makes an untouched save a fixed
   point: the control posts the stored zone back, so the event does not move to
   Central as a side effect of editing something else. An organiser who changes
   the control deliberately still wins - see defaultZoneName vs eventZoneName.

The single most valuable test here is the round trip: submitting the edit
form completely unedited must produce an EventInfo that reports no changes at
all against the stored event (proven via tools.eventDiff, in
test_event_diff.py's companion round-trip test).
"""
import datetime

from django.test import TestCase

from tools import utils
from tools.EventAutomation import ActionNetworkAutomation
from tools.forms import EditEventForm, NewEventForm, StaticTextWidget, acceptedZoneFor
from tools.models import EventOwners, PostedEvents, User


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


def _eventDurationParts(event) -> tuple[int, int]:
    """(hours, minutes) for an event's stored span - what the two length
    inputs hold when nothing has been edited.

    Delegates to the production helper on purpose: a "nothing edited" POST is
    by definition whatever the form pre-filled, so re-deriving it here with
    different arithmetic would test the test rather than the form. The
    round-trip assertions then compare that submission against the stored
    times, which is the property that actually matters.
    """
    return utils.splitDuration(EditEventForm.storedDurationMinutes(event))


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
        NewEventForm.Keys.DURATION_HOURS: str(_eventDurationParts(event)[0]),
        NewEventForm.Keys.DURATION_MINUTES: str(_eventDurationParts(event)[1]),
        # The row's OWN zone, normalized the same way initialFromEvent does -
        # this is the "nothing edited" body, so it must carry back exactly what
        # the form pre-selected. Sending the raw column instead would fail
        # validation for any row stored under the IANA spelling, and hardcoding
        # US/Central would make every non-Central round-trip test pass for the
        # wrong reason.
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
    """The timezone notice, on both forms.

    Its ORIGINAL copy said Action Network "will deduce the timezone by the
    physical location you enter, so make sure the timezone field matches" -
    which reads as though the timezone field feeds AN. It does not: for an In
    Person event ActionNetworkAutomation never touches AN's timezone dropdown
    (the guard at ActionNetworkAutomation.py:542 runs only for VIRTUAL and
    HYBRID). The advice was right and the stated reason was wrong; what
    actually breaks is Zoom and Google Calendar, which DO read the field,
    disagreeing with the time AN derived from the address.

    EditEventForm still overrides the copy because the create version carries
    create-only advice (hiding a secret address before first publish).
    """

    def test_edit_form_warning_text_differs_from_the_create_forms(self):
        event = makePostedEvent()
        editForm = EditEventForm(event=event)
        createForm = NewEventForm()
        self.assertNotEqual(
            editForm.fields["timezoneWarning"].initial,
            createForm.fields["timezoneWarning"].initial,
        )

    def test_edit_form_warning_does_not_mention_hiding_an_address(self):
        event = makePostedEvent()
        form = EditEventForm(event=event)
        warningText = form.fields["timezoneWarning"].initial.lower()
        self.assertNotIn("secret", warningText)

    def test_edit_form_warning_still_uses_a_static_text_widget_and_is_not_required(self):
        event = makePostedEvent()
        form = EditEventForm(event=event)
        field = form.fields["timezoneWarning"]
        self.assertIsInstance(field.widget, StaticTextWidget)
        self.assertFalse(field.required)

    def test_both_copies_name_the_systems_that_actually_disagree(self):
        """The whole point of the notice. Naming only Action Network - as the
        original did - leaves the reader with no idea what goes wrong."""
        event = makePostedEvent()
        for label, text in [
            ("create", NewEventForm().fields["timezoneWarning"].initial),
            ("edit", EditEventForm(event=event).fields["timezoneWarning"].initial),
        ]:
            with self.subTest(form=label):
                lowered = text.lower()
                self.assertIn("zoom", lowered)
                self.assertIn("google calendar", lowered)
                self.assertIn("action network", lowered)

    def test_neither_copy_claims_the_zone_control_feeds_action_network(self):
        """The zone control governs Zoom and Google Calendar. It does NOT reach
        Action Network for an In Person event - ActionNetworkAutomation never
        touches AN's timezone dropdown there (the guard at
        ActionNetworkAutomation.py:542 runs only for VIRTUAL and HYBRID), and AN
        derives the time from the address instead. Telling the reader to make the
        timezone "match" the location implies the opposite: that the control is
        the lever. It is not, and that is what the original copy got wrong.

        Note this is NOT a ban on mentioning the control - the picker exists
        again, and the copy has to name it to explain the split. What is banned
        is presenting it as the fix for Action Network.

        Asserted positively as well, because it is easy to delete a banned
        phrase and still leave the reader with no idea which lever moves AN.
        """
        event = makePostedEvent()
        for label, text in [
            ("create", NewEventForm().fields["timezoneWarning"].initial),
            ("edit", EditEventForm(event=event).fields["timezoneWarning"].initial),
        ]:
            with self.subTest(form=label):
                lowered = " ".join(text.lower().split())
                for phrase in ("make sure the timezone field matches",
                               "timezone field matches",
                               "pick the timezone that matches",
                               "choose the timezone that matches"):
                    self.assertNotIn(phrase, lowered)
                # The lever that actually does move Action Network.
                self.assertIn("address", lowered)

    def test_the_zone_control_names_the_clock_in_readable_words(self):
        """For the window when there was no picker, this notice had to say
        "Central" itself, because nothing else on the form named the clock. The
        control does that again now, so the copy no longer has to - but that only
        works if the control is READABLE. The US/* aliases are lookup keys for
        TZ_TO_AN_TZ, not something to show an organiser.
        """
        labels = [label for _, label in NewEventForm().fields["timezone"].choices]
        self.assertIn("Central", labels)
        for label in labels:
            with self.subTest(choice=label):
                self.assertNotIn("/", label)

    def test_the_label_no_longer_names_only_the_timezone(self):
        """The create copy's second paragraph is address advice, so a label
        reading "Time Zone Warning" is why the notice scanned as a
        non-sequitur."""
        self.assertEqual(NewEventForm().fields["timezoneWarning"].label,
                         "Timezone and location")


class RequiredEventKwargTests(TestCase):
    def test_event_kwarg_is_required(self):
        with self.assertRaises(TypeError):
            EditEventForm()


def makeActiveOwner(name="Reading Group Committee"):
    """An owner NewEventForm's dropdown will actually offer: permanent, and
    with at least one authorizer (see forms._activeOwnerQueryset)."""
    owner = EventOwners.objects.create(
        name=name,
        expiration=datetime.datetime(2030, 1, 1, tzinfo=datetime.UTC),
        isPermanent=True,
    )
    owner.authorizers.add(User.objects.create_user(username=f"auth-{name}", password="x"))
    return owner


def validCreatePostData(owner, **overrides):
    """A minimal valid NewEventForm POST body (virtual event, so the location
    fields can stay empty)."""
    data = {
        "owner": owner.name, "title": "x", "description": "x",
        "eventType": "1",
        # The chapter zone, matching what the form pre-selects.
        NewEventForm.Keys.TIMEZONE: "US/Central",
        "startTime": "2030-07-01T19:00",
        "durationHours": "1", "durationMinutes": "0",
        "instructions": "x", "city": "Austin", "state": "TX", "country": "US",
    }
    data.update(overrides)
    return data


class FifteenMinuteSnappingTests(TestCase):
    """The rule now lives on NewEventForm, so BOTH forms enforce it.

    It used to be edit-only, on the reasoning that the create flow's behaviour
    was pinned and should not move. That left the create form able to accept
    6:37 PM and then raise inside Selenium mid-publish - after the Zoom
    meeting already existed. With the end time replaced by a duration
    dropdown, a quarter-hour start is also the only thing keeping the DERIVED
    end on the grid, so the check belongs on the base form.
    """

    def test_widget_step_is_900_on_both_forms(self):
        event = makePostedEvent()
        self.assertEqual(
            EditEventForm(event=event).fields[NewEventForm.Keys.START_TIME].widget.attrs["step"],
            "900",
        )
        self.assertEqual(
            NewEventForm().fields[NewEventForm.Keys.START_TIME].widget.attrs["step"], "900",
        )

    def test_the_edit_form_does_not_mutate_the_create_forms_minute_choices(self):
        # The regression this approach exists to prevent, now that the
        # instance-level mutation is the minutes choice list rather than a
        # widget attr: EditEventForm adds a legacy row's own remainder to ITS
        # choices, and that must never leak onto NewEventForm - neither the
        # shared base_fields nor a NewEventForm built afterward.
        standard = set(dict(utils.durationMinuteChoices()))
        event = makePostedEvent(
            start=datetime.datetime(2030, 7, 1, 23, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2030, 7, 1, 23, 50, tzinfo=datetime.UTC),  # 50 minutes
        )
        editForm = EditEventForm(event=event)
        self.assertIn(
            50, {int(v) for v, _ in editForm.fields[NewEventForm.Keys.DURATION_MINUTES].choices}
        )
        self.assertEqual(
            {int(v) for v, _ in NewEventForm.base_fields[NewEventForm.Keys.DURATION_MINUTES].choices},
            standard,
        )
        self.assertEqual(
            {int(v) for v, _ in NewEventForm().fields[NewEventForm.Keys.DURATION_MINUTES].choices},
            standard,
        )

    def test_rejects_a_start_time_seven_minutes_past_the_hour(self):
        event = makePostedEvent()
        data = validEditPostData(event, startTime="2030-07-01T18:07")
        form = EditEventForm(data, event=event)
        self.assertFalse(form.is_valid())
        self.assertIn(NewEventForm.Keys.START_TIME, form.errors)

    def test_accepts_a_start_time_on_a_fifteen_minute_boundary(self):
        event = makePostedEvent()
        data = validEditPostData(event, startTime="2030-07-01T18:15")
        form = EditEventForm(data, event=event)
        self.assertTrue(form.is_valid(), form.errors)

    def test_the_create_form_rejects_an_off_boundary_start_too(self):
        data = validCreatePostData(makeActiveOwner(), startTime="2030-07-01T19:07")
        form = NewEventForm(data)
        self.assertFalse(form.is_valid())
        self.assertIn(NewEventForm.Keys.START_TIME, form.errors)

    def test_the_create_form_accepts_an_on_boundary_start(self):
        data = validCreatePostData(makeActiveOwner(), startTime="2030-07-01T19:45")
        form = NewEventForm(data)
        self.assertTrue(form.is_valid(), form.errors)


class DurationReplacesEndTimeTests(TestCase):
    """The end time is derived, not entered, so the three ways the old pair
    could disagree are now unrepresentable rather than validated against."""

    def test_there_is_no_end_time_field_on_either_form(self):
        event = makePostedEvent()
        self.assertNotIn("endTime", NewEventForm().fields)
        self.assertNotIn("endTime", EditEventForm(event=event).fields)

    def test_every_minute_choice_keeps_a_quarter_hour_start_on_the_grid(self):
        # The derived end only lands on :00/:15/:30/:45 because every offered
        # remainder is itself a multiple of 15 (and whole hours cannot move it
        # off the grid). If a 20-minute option were ever added, AN would start
        # refusing end times again.
        #
        # This holds for durationMinuteChoices() - the choices a NEW event can
        # pick from. It is deliberately NOT true of an EditEventForm built on a
        # legacy row: that instance gets the row's own off-grid remainder added
        # to its dropdown, precisely so an unrelated edit cannot move the end.
        # See the Phase 4 note on eventViews.EDITING_REQUIRES_DEMO_MODE for why
        # that is safe today and what has to happen before it ships.
        for minutes, _ in utils.durationMinuteChoices():
            self.assertEqual(minutes % 15, 0, f"{minutes} is not a multiple of 15")

    def test_the_minute_dropdown_offers_exactly_the_four_quarters(self):
        self.assertEqual(
            [minutes for minutes, _ in utils.durationMinuteChoices()], [0, 15, 30, 45]
        )

    def test_the_derived_end_is_start_plus_hours_and_minutes(self):
        data = validCreatePostData(
            makeActiveOwner(),
            startTime="2030-07-01T19:00",
            durationHours="1",
            durationMinutes="30",
        )
        form = NewEventForm(data)
        self.assertTrue(form.is_valid(), form.errors)
        info = form.convertToEventInfo()
        self.assertEqual(info.end.wallTime, datetime.datetime(2030, 7, 1, 20, 30))
        self.assertEqual(info.start.wallTime, datetime.datetime(2030, 7, 1, 19, 0))

    def test_hours_alone_is_a_complete_length(self):
        """0m is a real choice, so a whole-hour event needs no minutes."""
        data = validCreatePostData(
            makeActiveOwner(),
            startTime="2030-07-01T19:00",
            durationHours="2",
            durationMinutes="0",
        )
        form = NewEventForm(data)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.convertToEventInfo().end.wallTime, datetime.datetime(2030, 7, 1, 21, 0)
        )

    def test_minutes_alone_is_a_complete_length(self):
        """0 hours is valid - a 45-minute event is 0h 45m, which is why the
        hours field is min_value=0 and not 1."""
        data = validCreatePostData(
            makeActiveOwner(),
            startTime="2030-07-01T19:00",
            durationHours="0",
            durationMinutes="45",
        )
        form = NewEventForm(data)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.convertToEventInfo().end.wallTime, datetime.datetime(2030, 7, 1, 19, 45)
        )

    def test_a_zero_length_event_is_rejected(self):
        """The one bad length the split inputs can express that the old single
        dropdown could not - it had no zero choice."""
        form = NewEventForm(
            validCreatePostData(makeActiveOwner(), durationHours="0", durationMinutes="0")
        )
        self.assertFalse(form.is_valid())
        self.assertIn("has to last some time", str(form.errors))

    def test_negative_hours_are_rejected(self):
        form = NewEventForm(validCreatePostData(makeActiveOwner(), durationHours="-1"))
        self.assertFalse(form.is_valid())
        self.assertIn(NewEventForm.Keys.DURATION_HOURS, form.errors)

    def test_fractional_hours_are_rejected(self):
        """The hours input is whole numbers only - 1.5 has to be 1h 30m, or
        the derived end lands off the 15-minute grid."""
        form = NewEventForm(validCreatePostData(makeActiveOwner(), durationHours="1.5"))
        self.assertFalse(form.is_valid())
        self.assertIn(NewEventForm.Keys.DURATION_HOURS, form.errors)

    def test_minutes_off_the_quarter_hour_grid_are_rejected(self):
        form = NewEventForm(validCreatePostData(makeActiveOwner(), durationMinutes="37"))
        self.assertFalse(form.is_valid())
        self.assertIn(NewEventForm.Keys.DURATION_MINUTES, form.errors)

    def test_there_is_no_upper_bound_on_hours(self):
        """The old single dropdown capped at 12h, which made a weekend-long
        event uncreatable. Nothing replaces that cap."""
        data = validCreatePostData(
            makeActiveOwner(),
            startTime="2030-07-01T09:00",
            durationHours="60",
            durationMinutes="0",
        )
        form = NewEventForm(data)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.convertToEventInfo().end.wallTime, datetime.datetime(2030, 7, 3, 21, 0)
        )

    def test_a_two_hour_event_across_the_dst_boundary_stays_two_wall_clock_hours(self):
        # 2030-03-10 is US spring forward. "2h" from 1:00 AM means the clock
        # reads 3:00 AM at the end, not 4:00 - the duration is added to the
        # WALL time before any zone is attached. Getting this backwards would
        # move the end by an hour on two days a year.
        data = validCreatePostData(
            makeActiveOwner(),
            startTime="2030-03-10T01:00",
            durationHours="2",
            durationMinutes="0",
        )
        form = NewEventForm(data)
        self.assertTrue(form.is_valid(), form.errors)
        info = form.convertToEventInfo()
        self.assertEqual(info.end.wallTime, datetime.datetime(2030, 3, 10, 3, 0))

    def test_a_legacy_duration_is_offered_so_an_unrelated_edit_does_not_move_it(self):
        event = makePostedEvent(
            start=datetime.datetime(2030, 7, 1, 23, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2030, 7, 2, 2, 20, tzinfo=datetime.UTC),  # 3h 20m
        )
        form = EditEventForm(validEditPostData(event), event=event)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.totalDurationMinutes(), 200)

    def test_a_legacy_duration_longer_than_the_old_cap_still_round_trips(self):
        event = makePostedEvent(
            start=datetime.datetime(2030, 7, 1, 23, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2030, 7, 3, 23, 0, tzinfo=datetime.UTC),  # two days
        )
        form = EditEventForm(validEditPostData(event), event=event)
        self.assertTrue(form.is_valid(), form.errors)
        # 48h, not "2d" - the hours input has no day component beside it.
        self.assertEqual(form.cleaned_data[NewEventForm.Keys.DURATION_HOURS], 48)
        self.assertEqual(form.totalDurationMinutes(), 2 * 24 * 60)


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
        # The end is seeded as a LENGTH split across two inputs, not a second
        # datetime.
        self.assertEqual(initial[NewEventForm.Keys.DURATION_HOURS], 1)
        self.assertEqual(initial[NewEventForm.Keys.DURATION_MINUTES], 0)

    def test_the_zone_is_seeded_with_the_rows_own_zone(self):
        """Not the chapter default. This pre-selection is the whole mechanism
        that keeps an untouched save from moving the event: the control posts
        back what it was seeded with."""
        initial = EditEventForm.initialFromEvent(makePostedEvent(timezone="US/Pacific"))
        self.assertEqual(initial[NewEventForm.Keys.TIMEZONE], "US/Pacific")

    def test_the_seeded_zone_is_always_a_value_the_control_offers(self):
        """The found-and-fixed bug this normalization exists for. A row stored
        under the IANA spelling seeded the ChoiceField with a value it does not
        offer, so nothing rendered selected and every submit failed "Select a
        valid choice" - for a reason the user had no way to act on."""
        event = makePostedEvent(timezone="America/Chicago")
        initial = EditEventForm.initialFromEvent(event)
        offered = {value for value, _ in EditEventForm(event=event).fields[
            NewEventForm.Keys.TIMEZONE].choices}
        self.assertEqual(initial[NewEventForm.Keys.TIMEZONE], "US/Central")
        self.assertIn(initial[NewEventForm.Keys.TIMEZONE], offered)

    def test_an_iana_spelling_normalizes_to_the_accepted_alias_for_publishing(self):
        # Same normalization seen from the publish side: whatever the column
        # holds, the zone handed to TZ_TO_AN_TZ has to be an alias.
        event = makePostedEvent(timezone="America/Chicago")
        self.assertEqual(EditEventForm(event=event).eventZoneName(), "US/Central")

    def test_an_accepted_alias_passes_through_unchanged(self):
        event = makePostedEvent(timezone="US/Eastern")
        self.assertEqual(EditEventForm(event=event).eventZoneName(), "US/Eastern")

    def test_editing_a_non_central_row_does_not_drag_it_to_the_chapter_zone(self):
        """The reason defaultZoneName is a hook and not a constant. An edit that
        never touched the time must not move the event by an hour."""
        event = makePostedEvent(timezone="US/Pacific")
        form = EditEventForm(validEditPostData(event), event=event)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.convertToEventInfo().start.zoneName, "US/Pacific")

    def test_a_deliberate_zone_change_on_an_edit_is_honoured(self):
        """The other half of the same rule. "Never move the event as a SIDE
        EFFECT" must not harden into "the zone is unchangeable" - Echo is
        deployable by other chapters, and an event can legitimately be moved to
        another clock. Deliberate is different from incidental, and this one
        surfaces on the confirmation screen as a Time change (test_event_diff)."""
        event = makePostedEvent(timezone="US/Central")
        form = EditEventForm(
            validEditPostData(event, **{NewEventForm.Keys.TIMEZONE: "US/Eastern"}),
            event=event,
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.convertToEventInfo().start.zoneName, "US/Eastern")

    def test_the_start_label_does_not_name_a_zone_on_either_form(self):
        """It named one only while there was no control to name it. Now the
        control does, on both forms - and a static label beside a control that
        can change it is worse than no label: it invites the reader to "correct"
        a time that was right. Pinned so the old override is not reinstated."""
        event = makePostedEvent(timezone="US/Eastern")
        for label, form in [
            ("create", NewEventForm()),
            ("edit", EditEventForm(event=event)),
        ]:
            with self.subTest(form=label):
                text = form.fields[NewEventForm.Keys.START_TIME].label
                self.assertEqual(text, "Start time")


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
            NewEventForm.Keys.DURATION_HOURS: str(initial[NewEventForm.Keys.DURATION_HOURS]),
            NewEventForm.Keys.DURATION_MINUTES: str(initial[NewEventForm.Keys.DURATION_MINUTES]),
            # Taken from `initial` like every other key here rather than
            # hardcoded, which is what makes this a real round trip of the
            # pre-selected zone rather than a coincidence about Central.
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
        self.assertEqual(eventInfo.start.zoneName, acceptedZoneFor(event.timezone))


class DstRoundTripTests(TestCase):
    """A row whose span crosses a DST transition must still be a fixed point.

    The form's length is WALL-CLOCK minutes: convertToEventInfo adds it to the
    naive wall time before any zone is attached. But getStartLocalized() and
    getEndLocalized() come back as pytz datetimes with *different* fixed-offset
    tzinfo objects either side of a transition, so subtracting them aware gives
    ELAPSED time. Deriving the initial one way and rebuilding the end the other
    made an untouched edit move the event by an hour on all three systems.
    """

    @staticmethod
    def _fallBackEvent():
        # 2030-11-03, fall back at 2 AM Central. 1:00 CDT -> 3:00 CST is two
        # hours on the wall clock and three elapsed.
        return makePostedEvent(
            start=datetime.datetime(2030, 11, 3, 6, 0, tzinfo=datetime.UTC),   # 01:00 CDT
            end=datetime.datetime(2030, 11, 3, 9, 0, tzinfo=datetime.UTC),     # 03:00 CST
            timezone="US/Central",
        )

    def test_the_stored_length_is_read_on_the_wall_clock_not_as_elapsed_time(self):
        event = self._fallBackEvent()
        self.assertEqual(EditEventForm.storedDurationMinutes(event), 120)
        # The aware reading, which is what this used to do.
        self.assertEqual(
            utils.durationMinutes(event.getStartLocalized(), event.getEndLocalized()), 180
        )

    def test_the_form_prefills_the_wall_clock_length(self):
        initial = EditEventForm.initialFromEvent(self._fallBackEvent())
        self.assertEqual(initial[NewEventForm.Keys.DURATION_HOURS], 2)
        self.assertEqual(initial[NewEventForm.Keys.DURATION_MINUTES], 0)

    def test_submitting_it_untouched_does_not_move_the_end(self):
        event = self._fallBackEvent()
        form = EditEventForm(validEditPostData(event), event=event)
        self.assertTrue(form.is_valid(), form.errors)
        eventInfo = form.convertToEventInfo()
        self.assertEqual(
            eventInfo.end.wallTime,
            event.getEndLocalized().replace(tzinfo=None),
            "an unrelated edit moved the event's end across the DST boundary",
        )

    def test_an_ordinary_row_is_unaffected_by_the_wall_clock_reading(self):
        """The fix must not change the 363 days a year that have no transition."""
        event = makePostedEvent()
        self.assertEqual(
            EditEventForm.storedDurationMinutes(event),
            utils.durationMinutes(event.getStartLocalized(), event.getEndLocalized()),
        )


class DurationCannotOverflowTheCalendarTests(TestCase):
    """durationHours has no maximum on purpose, but datetime does.

    convertToEventInfo derives the end as start + the span, and that raises
    OverflowError past year 9999 - outside any try in all three views, so it
    was a 500 rather than a form error. One digit too many in a number input
    was enough, from anyone holding the publish permission.
    """

    def test_an_absurd_hour_count_is_a_form_error_not_a_crash(self):
        data = validCreatePostData(makeActiveOwner(), durationHours="100000000")
        form = NewEventForm(data)
        self.assertFalse(form.is_valid())
        self.assertIn("runs off the end of the calendar", str(form.errors))

    def test_a_number_too_big_for_timedelta_is_also_a_form_error(self):
        """The other failure mode: OverflowError from the C conversion itself
        rather than from the date arithmetic."""
        data = validCreatePostData(makeActiveOwner(), durationHours="99999999999")
        form = NewEventForm(data)
        self.assertFalse(form.is_valid())
        self.assertIn("runs off the end of the calendar", str(form.errors))

    def test_convertToEventInfo_does_not_raise_for_a_rejected_length(self):
        """The guard is only worth anything if it fires before the arithmetic
        the view will do - convertToEventInfo returns None for an invalid
        form, and must not blow up reaching that conclusion."""
        data = validCreatePostData(makeActiveOwner(), durationHours="100000000")
        form = NewEventForm(data)
        self.assertIsNone(form.convertToEventInfo())

    def test_a_genuinely_long_event_is_still_allowed(self):
        """'No maximum' has to keep meaning no policy ceiling. A month-long
        event is unusual, not invalid."""
        data = validCreatePostData(
            makeActiveOwner(), startTime="2030-07-01T19:00", durationHours="720",
            durationMinutes="0",
        )
        form = NewEventForm(data)
        self.assertTrue(form.is_valid(), form.errors)
        info = form.convertToEventInfo()
        self.assertEqual(info.end.wallTime, datetime.datetime(2030, 7, 31, 19, 0))


class LegacyZipTests(TestCase):
    """zip is a CharField(max_length=10), which fits ZIP+4 exactly, while the
    form field is an IntegerField. int("78704-1234") raises during form
    construction, so one hyphenated row took the edit page down with a 500 on
    both GET and POST."""

    def test_a_zip_plus_four_row_still_loads_the_edit_form(self):
        event = makePostedEvent(zip="78704-1234")
        form = EditEventForm(event=event)  # must not raise
        self.assertEqual(form.initial[NewEventForm.Keys.ZIP_CODE], 78704)

    def test_a_non_numeric_zip_degrades_to_blank_rather_than_raising(self):
        event = makePostedEvent(zip="ABCDE")
        self.assertIsNone(
            EditEventForm.initialFromEvent(event)[NewEventForm.Keys.ZIP_CODE]
        )

    def test_an_ordinary_zip_is_untouched(self):
        event = makePostedEvent(zip="78751")
        self.assertEqual(
            EditEventForm.initialFromEvent(event)[NewEventForm.Keys.ZIP_CODE], 78751
        )

    def test_an_empty_zip_is_still_none(self):
        event = makePostedEvent(zip="")
        self.assertIsNone(
            EditEventForm.initialFromEvent(event)[NewEventForm.Keys.ZIP_CODE]
        )
