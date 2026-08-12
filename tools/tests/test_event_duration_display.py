"""The published-events table shows a readable start plus a duration.

It used to show two machine-formatted timestamps ("2030-07-01 18:00 CDT" and
"2030-07-01 19:30 CDT") and leave the reader to subtract them. The pure
formatting helpers live in tools.utils so the interesting cases (zero-length
spans, whole hours, day rollover, DST) can be pinned without a database.
"""
import datetime

import pytz
from django.test import TestCase
from django.urls import reverse

from tools import utils
from tools.models import EventOwners, PostedEvents
from tools.tests.support import LoginClientMixin, UserFactory, fastHashing

FUTURE = datetime.datetime(2030, 1, 1, tzinfo=datetime.UTC)
CENTRAL = pytz.timezone("US/Central")


THIS_YEAR = CENTRAL.localize(datetime.datetime(2030, 6, 1, 12, 0))


class FormatEventDateTimeTests(TestCase):
    def test_reads_as_a_sentence_not_a_timestamp(self):
        localized = CENTRAL.localize(datetime.datetime(2030, 7, 1, 19, 0))
        self.assertEqual(
            utils.formatEventDateTime(localized, now=THIS_YEAR),
            "Mon, Jul 1 at 7:00 PM",
        )

    def test_no_leading_zero_on_the_hour_or_the_day(self):
        """The portable-strftime workaround this function exists for. A "%I"
        format would print "07:00 PM" and "%d" would print "05"."""
        localized = CENTRAL.localize(datetime.datetime(2030, 7, 5, 9, 5))
        rendered = utils.formatEventDateTime(localized, now=THIS_YEAR)
        self.assertEqual(rendered, "Fri, Jul 5 at 9:05 AM")

    def test_midnight_and_noon_are_12_not_0(self):
        midnight = CENTRAL.localize(datetime.datetime(2030, 7, 1, 0, 30))
        noon = CENTRAL.localize(datetime.datetime(2030, 7, 1, 12, 30))
        self.assertIn("12:30 AM", utils.formatEventDateTime(midnight, now=THIS_YEAR))
        self.assertIn("12:30 PM", utils.formatEventDateTime(noon, now=THIS_YEAR))

    # --- the year is dropped only when it carries no information ---

    def test_the_current_year_is_omitted(self):
        localized = CENTRAL.localize(datetime.datetime(2030, 7, 1, 19, 0))
        self.assertNotIn("2030", utils.formatEventDateTime(localized, now=THIS_YEAR))

    def test_a_future_year_is_kept(self):
        localized = CENTRAL.localize(datetime.datetime(2031, 1, 5, 19, 0))
        self.assertEqual(
            utils.formatEventDateTime(localized, now=THIS_YEAR),
            "Sun, Jan 5, 2031 at 7:00 PM",
        )

    def test_a_past_year_is_kept(self):
        """The dangerous case: without this, an event from last January reads
        "Jan 3" and is indistinguishable from one three weeks from now."""
        localized = CENTRAL.localize(datetime.datetime(2029, 1, 3, 19, 0))
        self.assertIn("2029", utils.formatEventDateTime(localized, now=THIS_YEAR))

    def test_the_year_boundary_is_a_year_number_not_a_365_day_window(self):
        """Dec 31 and Jan 1 are one day apart but different years."""
        newYearsEve = CENTRAL.localize(datetime.datetime(2030, 12, 31, 19, 0))
        newYearsDay = CENTRAL.localize(datetime.datetime(2031, 1, 1, 19, 0))
        self.assertNotIn("2030", utils.formatEventDateTime(newYearsEve, now=THIS_YEAR))
        self.assertIn("2031", utils.formatEventDateTime(newYearsDay, now=THIS_YEAR))

    # --- the zone is dropped only when it agrees with the chapter's ---

    def test_central_events_omit_the_zone_in_both_cst_and_cdt(self):
        """The reader is assumed to be in the chapter's zone, so CST/CDT on
        every row is noise. Dropping it must not depend on the season."""
        winter = CENTRAL.localize(datetime.datetime(2030, 1, 15, 19, 0))
        summer = CENTRAL.localize(datetime.datetime(2030, 7, 15, 19, 0))
        self.assertEqual(utils.formatEventDateTime(winter, now=THIS_YEAR), "Tue, Jan 15 at 7:00 PM")
        self.assertEqual(utils.formatEventDateTime(summer, now=THIS_YEAR), "Mon, Jul 15 at 7:00 PM")

    def test_a_non_central_event_keeps_its_zone(self):
        """The event form offers Eastern, Mountain and Pacific too, so the
        abbreviation is load-bearing on those rows."""
        for zoneName, expected in [
            ("US/Eastern", "EDT"), ("US/Mountain", "MDT"), ("US/Pacific", "PDT"),
        ]:
            with self.subTest(zone=zoneName):
                localized = pytz.timezone(zoneName).localize(datetime.datetime(2030, 7, 1, 19, 0))
                self.assertTrue(
                    utils.formatEventDateTime(localized, now=THIS_YEAR).endswith(expected))

    def test_the_iana_spelling_of_central_also_omits_the_zone(self):
        """PostedEvents.timezone is a free CharField, so a row can hold
        "America/Chicago" where the form would have written "US/Central".
        Same zone, two spellings - comparing abbreviations rather than zone
        names is what makes both drop the suffix."""
        localized = pytz.timezone("America/Chicago").localize(datetime.datetime(2030, 7, 1, 19, 0))
        self.assertEqual(utils.formatEventDateTime(localized, now=THIS_YEAR), "Mon, Jul 1 at 7:00 PM")


class FormatDurationTests(TestCase):
    def elapsed(self, **delta):
        start = CENTRAL.localize(datetime.datetime(2030, 7, 1, 19, 0))
        return utils.formatDuration(start, start + datetime.timedelta(**delta))

    def test_hours_and_minutes(self):
        self.assertEqual(self.elapsed(hours=1, minutes=30), "1h 30m")

    def test_whole_hours_omit_the_zero_minutes(self):
        self.assertEqual(self.elapsed(hours=2), "2h")

    def test_under_an_hour_is_minutes_only(self):
        self.assertEqual(self.elapsed(minutes=45), "45m")

    def test_a_span_of_a_day_or_more_leads_with_days(self):
        """Otherwise a weekend-long event reads "51h 30m"."""
        self.assertEqual(self.elapsed(days=2, hours=3, minutes=30), "2d 3h 30m")
        self.assertEqual(self.elapsed(days=1), "1d")

    def test_zero_length_is_blank_rather_than_0m(self):
        self.assertEqual(self.elapsed(minutes=0), "")

    def test_a_backwards_span_is_blank_rather_than_negative(self):
        """The create form has never validated end > start, so these rows can
        exist. Rendering "-2h" or a plausible "2h" would both be worse than
        showing nothing."""
        self.assertEqual(self.elapsed(hours=-2), "")

    def test_seconds_are_truncated_not_rounded_up_into_a_minute(self):
        self.assertEqual(self.elapsed(minutes=30, seconds=59), "30m")

    def test_a_span_crossing_the_dst_spring_forward_counts_elapsed_time(self):
        """2030-03-10 02:00 CST does not exist. A 1am-4am wall-clock event is
        two hours of real time, and the duration column should say so."""
        start = CENTRAL.localize(datetime.datetime(2030, 3, 10, 1, 0))
        end = CENTRAL.localize(datetime.datetime(2030, 3, 10, 4, 0))
        self.assertEqual(utils.formatDuration(start, end), "2h")


def _event(**overrides):
    fields = dict(
        title="Reading Group",
        timezone="US/Central",
        locationName="Little Walnut Creek Library",
        streetAddress="835 W Rundberg Ln",
        city="Austin", state="TX", zip="78758", country="US",
        description="Chapter reading group",
        instructions="Look for the red banner",
        zoomRequired=True, eventType=2, reason="",
        start=datetime.datetime(2030, 7, 2, 0, 0, tzinfo=datetime.UTC),
        end=datetime.datetime(2030, 7, 2, 1, 30, tzinfo=datetime.UTC),
        dateCreated=FUTURE, datePublished=FUTURE,
        anManageLink="", anShareLink="", gCalLink="", zoomLink="",
        zoomAccount="events@austindsa.org",
    )
    fields.update(overrides)
    return PostedEvents.objects.create(**fields)


@fastHashing
class PostedEventDurationColumnTests(LoginClientMixin, TestCase):
    def setUp(self):
        self.owner = EventOwners.objects.create(
            name="Education Committee", isPermanent=True, expiration=FUTURE,
        )
        self.loginAs(UserFactory.make("viewer", perms=("viewPublishedEventList",)))
        self.url = reverse("event-list")

    def test_the_table_has_a_duration_column_and_no_end_column(self):
        _event(owner=self.owner)
        body = self.client.get(self.url).content.decode()
        self.assertIn("<th>Duration</th>", body)
        self.assertNotIn("<th>End</th>", body)

    def test_the_row_shows_the_readable_start_and_the_duration(self):
        _event(owner=self.owner)
        body = self.client.get(self.url).content.decode()
        self.assertIn("Mon, Jul 1, 2030 at 7:00 PM", body)
        self.assertIn("1h 30m", body)

    def test_a_central_row_carries_no_zone_suffix(self):
        _event(owner=self.owner)
        body = self.client.get(self.url).content.decode()
        self.assertNotIn("7:00 PM CDT", body)

    def test_the_raw_timestamp_format_is_gone_from_this_table(self):
        """Guards against a future edit reinstating getStartLocalizedStr here.
        The detail page still uses it, which is why it is not deleted."""
        _event(owner=self.owner)
        body = self.client.get(self.url).content.decode()
        self.assertNotIn("2030-07-01 19:00", body)

    def test_a_zero_length_event_renders_a_dash_not_an_empty_cell(self):
        start = datetime.datetime(2030, 7, 2, 0, 0, tzinfo=datetime.UTC)
        _event(owner=self.owner, start=start, end=start)
        body = self.client.get(self.url).content.decode()
        self.assertIn("—", body)

    def test_duration_is_computed_in_the_events_own_timezone_row_by_row(self):
        """Two events, same UTC span, different stored zones - the duration is
        the same but the start is not, so neither column may be derived from
        the server timezone."""
        start = datetime.datetime(2030, 7, 2, 0, 0, tzinfo=datetime.UTC)
        end = start + datetime.timedelta(hours=1)
        central = _event(owner=self.owner, start=start, end=end, timezone="US/Central")
        eastern = _event(owner=self.owner, start=start, end=end, timezone="US/Eastern")
        self.assertEqual(central.getDurationStr(), "1h")
        self.assertEqual(eastern.getDurationStr(), "1h")
        self.assertIn("7:00 PM", central.getStartReadableStr())
        self.assertIn("8:00 PM EDT", eastern.getStartReadableStr())


@fastHashing
class EventDetailCardTests(LoginClientMixin, TestCase):
    """commonEventDetails.html is shared by the posted- and delegated-event
    detail pages, so both models need the readable helpers."""

    def setUp(self):
        self.owner = EventOwners.objects.create(
            name="Education Committee", isPermanent=True, expiration=FUTURE,
        )
        self.loginAs(UserFactory.make("viewer", perms=("viewPublishedEventList",)))

    def test_the_card_uses_the_readable_format_and_shows_a_duration(self):
        event = _event(owner=self.owner)
        body = self.client.get(event.getUrl()).content.decode()
        self.assertIn("Mon, Jul 1, 2030 at 7:00 PM", body)
        self.assertIn("<dt>Duration</dt>", body)
        self.assertIn("1h 30m", body)

    def test_the_card_keeps_an_explicit_end_time(self):
        """Unlike the list, a detail page has room for it and readers want it."""
        event = _event(owner=self.owner)
        body = self.client.get(event.getUrl()).content.decode()
        self.assertIn("<dt>End</dt>", body)
        self.assertIn("8:30 PM", body)

    def test_the_card_no_longer_shows_the_raw_timestamp_format(self):
        event = _event(owner=self.owner)
        body = self.client.get(event.getUrl()).content.decode()
        self.assertNotIn("2030-07-01 19:00", body)


class DefaultEventStartTests(TestCase):
    """The create form's seed value.

    The views used to pass datetime.datetime.now() for both start and end,
    which produced a zero-length event starting on whatever arbitrary minute
    the page happened to load on - a minute Action Network's date picker
    cannot store, so the form's own clean_startTime would now reject its own
    default. It also read the SERVER's clock, which is UTC in production.
    """

    def test_rounds_a_ragged_minute_up_to_the_next_quarter(self):
        now = CENTRAL.localize(datetime.datetime(2030, 6, 1, 14, 37, 12))
        self.assertEqual(
            utils.defaultEventStart(now=now), datetime.datetime(2030, 6, 1, 14, 45),
        )

    def test_a_time_already_on_a_boundary_is_left_alone(self):
        now = CENTRAL.localize(datetime.datetime(2030, 6, 1, 14, 30, 0))
        self.assertEqual(
            utils.defaultEventStart(now=now), datetime.datetime(2030, 6, 1, 14, 30),
        )

    def test_rounding_up_past_the_hour_rolls_the_hour(self):
        now = CENTRAL.localize(datetime.datetime(2030, 6, 1, 14, 52))
        self.assertEqual(
            utils.defaultEventStart(now=now), datetime.datetime(2030, 6, 1, 15, 0),
        )

    def test_rounding_up_past_midnight_rolls_the_date(self):
        now = CENTRAL.localize(datetime.datetime(2030, 6, 1, 23, 58))
        self.assertEqual(
            utils.defaultEventStart(now=now), datetime.datetime(2030, 6, 2, 0, 0),
        )

    def test_the_result_is_naive_because_the_widget_and_the_form_both_want_wall_time(self):
        self.assertIsNone(utils.defaultEventStart().tzinfo)

    def test_seconds_and_microseconds_are_dropped(self):
        now = CENTRAL.localize(datetime.datetime(2030, 6, 1, 14, 30, 44, 123456))
        result = utils.defaultEventStart(now=now)
        self.assertEqual(result.second, 0)
        self.assertEqual(result.microsecond, 0)

    def test_the_default_is_a_value_the_form_would_itself_accept(self):
        # The seed and clean_startTime must agree, or the create page opens
        # pre-populated with a value it will refuse on submit.
        from tools.forms import _QUARTER_HOUR_MINUTES
        self.assertIn(utils.defaultEventStart().minute, _QUARTER_HOUR_MINUTES)


class DurationMinuteChoiceTests(TestCase):
    def test_covers_one_hour_in_fifteen_minute_steps_starting_at_zero(self):
        values = [minutes for minutes, _ in utils.durationMinuteChoices()]
        self.assertEqual(values, [0, 15, 30, 45])

    def test_never_offers_sixty(self):
        """60m is an hour, and the hours input already expresses it. Offering
        both would make 1h 60m enterable, which reads as 2h but is not what
        the user said."""
        values = [minutes for minutes, _ in utils.durationMinuteChoices()]
        self.assertNotIn(60, values)

    def test_labels_carry_no_unit_because_the_row_already_says_minutes(self):
        """"45m" inside the dropdown renders as "45m minutes" next to the
        row's own unit label."""
        labels = dict(utils.durationMinuteChoices())
        self.assertEqual(labels[0], "0")
        self.assertEqual(labels[45], "45")

    def test_the_default_minutes_value_is_one_of_the_choices(self):
        self.assertIn(
            utils.DEFAULT_DURATION_MINUTES_PART, dict(utils.durationMinuteChoices()),
        )


class SplitDurationTests(TestCase):
    def test_splits_a_plain_span(self):
        self.assertEqual(utils.splitDuration(90), (1, 30))
        self.assertEqual(utils.splitDuration(60), (1, 0))
        self.assertEqual(utils.splitDuration(45), (0, 45))

    def test_does_not_wrap_hours_at_a_day(self):
        """A two-day event is 48h. The hours input has no day component beside
        it, so a (2, 0, 0) style split would silently become two hours."""
        self.assertEqual(utils.splitDuration(2 * 24 * 60), (48, 0))
        self.assertEqual(utils.splitDuration(51 * 60 + 30), (51, 30))

    def test_keeps_a_legacy_off_grid_remainder_intact(self):
        """Rounding here would move an existing event's end time during an
        edit that never touched it."""
        self.assertEqual(utils.splitDuration(200), (3, 20))

    def test_a_non_positive_span_is_zero_zero_not_negative(self):
        self.assertEqual(utils.splitDuration(0), (0, 0))
        self.assertEqual(utils.splitDuration(-30), (0, 0))

    def test_round_trips_against_formatMinutes_for_normal_spans(self):
        for total in (15, 45, 60, 90, 200, 720, 2880):
            hours, minutes = utils.splitDuration(total)
            self.assertEqual(hours * 60 + minutes, total, f"{total} did not round-trip")
