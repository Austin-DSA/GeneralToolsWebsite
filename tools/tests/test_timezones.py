"""DateTimeWithAcceptedTimeZone: the value object that carries an event time as
an explicit (UTC instant, IANA zone name) pair instead of leaning on a
datetime's tzinfo.

The last block pins the EXACT tzinfo reads the three publish integrations do,
for both a summer (CDT) and a winter (CST) instant. Those call sites live in
Selenium/HTTP code that the task tests cannot reach, so this is where a
tzinfo-shape regression (issue #26) is caught.
"""
import datetime

import pytz
from django.test import TestCase

from tools import utils
from tools.EventAutomation.ActionNetworkAutomation import TimeZone
from tools.forms import NewEventForm
from tools.timezones import CHAPTER_ACCEPTED_ZONE, DateTimeWithAcceptedTimeZone, TZ_TO_AN_TZ


CHICAGO = pytz.timezone("America/Chicago")
SUMMER = CHICAGO.localize(datetime.datetime(2030, 7, 1, 18, 0))   # CDT, -05:00
WINTER = CHICAGO.localize(datetime.datetime(2030, 1, 15, 18, 0))  # CST, -06:00


class ValueObjectTests(TestCase):
    def test_serialized_form_is_the_literal_wall_time(self):
        dt = DateTimeWithAcceptedTimeZone.fromLocalized(SUMMER, "America/Chicago")
        # Stored exactly as the user entered it (18:00), naive, not converted.
        self.assertEqual(dt.wallIso(), "2030-07-01T18:00:00")
        self.assertNotIn("+", dt.wallIso())

    def test_utc_is_derived_on_demand(self):
        dt = DateTimeWithAcceptedTimeZone.fromLocalized(SUMMER, "America/Chicago")
        # 18:00 CDT == 23:00 UTC.
        self.assertEqual(
            dt.utc(), datetime.datetime(2030, 7, 1, 23, 0, tzinfo=datetime.timezone.utc)
        )

    def test_round_trip_preserves_wall_time_and_zone(self):
        original = DateTimeWithAcceptedTimeZone.fromLocalized(WINTER, "America/Chicago")
        restored = DateTimeWithAcceptedTimeZone.fromWallIso(
            original.wallIso(), "America/Chicago"
        )
        self.assertEqual(restored, original)
        self.assertEqual(restored.localized(), WINTER)

    def test_localized_is_pytz_named_zone(self):
        dt = DateTimeWithAcceptedTimeZone.fromLocalized(SUMMER, "America/Chicago")
        self.assertEqual(dt.localized().tzinfo.zone, "America/Chicago")

    def test_unknown_zone_fails_loud(self):
        with self.assertRaises(ValueError):
            DateTimeWithAcceptedTimeZone.fromLocalized(SUMMER, "Mars/Olympus_Mons")

    def test_aware_tzinfo_is_rejected_by_the_wall_time_constructor(self):
        with self.assertRaises(ValueError):
            DateTimeWithAcceptedTimeZone(SUMMER, "America/Chicago")

    def test_wall_time_round_trips_literally(self):
        dt = DateTimeWithAcceptedTimeZone.fromWallIso(
            "2030-07-01T18:00:00", "America/Chicago"
        )
        self.assertEqual(dt.localized(), SUMMER)


class IntegrationContractTests(TestCase):
    """The exact tzinfo reads GoogleCalendarAPI / ActionNetworkAutomation / Zoom
    perform on the rehydrated datetime."""

    def _localized(self, localMoment):
        return DateTimeWithAcceptedTimeZone.fromLocalized(
            localMoment, "America/Chicago"
        ).localized()

    def test_google_calendar_zone_read(self):
        # GoogleCalendarAPI.convertDatetimeToDict: date.tzinfo.zone
        self.assertEqual(self._localized(SUMMER).tzinfo.zone, "America/Chicago")
        self.assertEqual(self._localized(WINTER).tzinfo.zone, "America/Chicago")

    def test_action_network_offset_read(self):
        # ActionNetworkAutomation.createEvent: startTime.strftime('%z')[1:3]
        self.assertEqual(self._localized(SUMMER).strftime("%z")[1:3], "05")
        self.assertEqual(self._localized(WINTER).strftime("%z")[1:3], "06")

    def test_zoom_tzname_read(self):
        # ZoomAPI: start.tzinfo.tzname(start)
        summer = self._localized(SUMMER)
        winter = self._localized(WINTER)
        self.assertEqual(summer.tzinfo.tzname(summer), "CDT")
        self.assertEqual(winter.tzinfo.tzname(winter), "CST")


# The exact option strings Action Network renders in its event timezone
# <select>. Copied from the live AN form; ANAutomator picks one by substring
# match rather than by value, so these are the contract.
AN_TIMEZONE_OPTIONS = [
    "(GMT-06:00) Central Time (US & Canada)",
    "(GMT-05:00) Eastern Time (US & Canada)",
    "(GMT-07:00) Mountain Time (US & Canada)",
    "(GMT-07:00) Pacific Time (US & Canada)",
]


class ActionNetworkTimeZoneSelectionTests(TestCase):
    """Which timezones the Selenium publish can actually drive on AN.

    All four are reachable from the form (NewEventForm.timezone), and all four
    can be stored on an existing row and republished by an edit, so this is four
    zones' worth of coverage rather than just the chapter's own.
    """

    def test_each_offered_zone_matches_exactly_one_an_option(self):
        """Ambiguity here would be silent - createEvent takes the FIRST match,
        so a zone matching two options would publish at a plausible wrong time.
        Note Mountain and Pacific share a GMT offset in this sample, which is
        why the matcher tests the name as well as the offset."""
        for zoneName, offset in [
            ("US/Central", "06"), ("US/Eastern", "05"),
            ("US/Mountain", "07"), ("US/Pacific", "07"),
        ]:
            with self.subTest(zone=zoneName):
                timezone = TimeZone(timezone=zoneName, hourOffsetStr=offset)
                matched = [o for o in AN_TIMEZONE_OPTIONS if timezone.matches(o)]
                self.assertEqual(len(matched), 1, matched)
                self.assertIn(TZ_TO_AN_TZ[zoneName], matched[0])

    def test_the_form_offers_exactly_the_zones_selenium_can_drive(self):
        """The form's choices and TZ_TO_AN_TZ must be the same set, in both
        directions. An offered zone AN cannot be driven to would KeyError inside
        Selenium mid-publish, after the Zoom meeting already existed; a drivable
        zone the form withholds is capability quietly lost - which is what
        happened when the field was deleted outright and every event was pinned
        to Central (reverted on review of PR #39)."""
        offered = {value for value, _ in NewEventForm.base_fields["timezone"].choices}
        self.assertEqual(offered, set(TZ_TO_AN_TZ))

    def test_the_default_is_actually_a_choice_value(self):
        """ChoiceField.initial must EQUAL one of the choice values or nothing
        renders `selected` and the browser silently falls back to the first
        <option>. This field's initial was "America/Chicago" for a long time,
        which matches no choice; it only ever looked right because 'US/Central'
        happens to be first in TZ_TO_AN_TZ, so the fallback landed on the
        intended value by luck. Reordering that dict would have exposed it.

        This is the specific regression Garrigan's "default it to Central Time"
        asks for, so it is pinned as a value equality and not just membership.
        """
        field = NewEventForm.base_fields["timezone"]
        offered = {value for value, _ in field.choices}
        self.assertIn(field.initial, offered)
        self.assertEqual(field.initial, CHAPTER_ACCEPTED_ZONE)
        self.assertEqual(TZ_TO_AN_TZ[field.initial], "Central")

    def test_timezone_is_declared_immediately_after_start_time(self):
        """The three event templates render the two as ONE row: their field loops
        catch `startTime`, include tools/common/startTimeRow.html, and skip
        `timezone` because the partial already drew it.

        Separate them in declaration order and the page still renders, with no
        error and no missing input - the zone select just draws somewhere else
        entirely, wherever `timezone` now falls in the loop, while the start-time
        row keeps its own copy. Two selects for one field, in two places. Pinned
        here because the failure is silent and lives in a template, which no
        assertion about forms.py alone would catch.
        """
        names = list(NewEventForm.base_fields)
        self.assertEqual(
            names[names.index("startTime") + 1], "timezone",
            "startTimeRow.html requires these two to be adjacent - see its comment",
        )

    def test_the_chapter_zone_is_drivable_on_action_network(self):
        """CHAPTER_ACCEPTED_ZONE is what a new event publishes in unless the
        organiser picks another, so it has to be a key TZ_TO_AN_TZ can resolve.
        Spelling it "America/Chicago" - the trap utils.CHAPTER_TIMEZONE sits in -
        would KeyError mid-publish, after the Zoom meeting already existed."""
        self.assertIn(CHAPTER_ACCEPTED_ZONE, TZ_TO_AN_TZ)
        timezone = TimeZone(timezone=CHAPTER_ACCEPTED_ZONE, hourOffsetStr="06")
        matched = [o for o in AN_TIMEZONE_OPTIONS if timezone.matches(o)]
        self.assertEqual(len(matched), 1, matched)

    def test_the_chapter_zone_is_not_the_iana_constant(self):
        """utils.CHAPTER_TIMEZONE and timezones.CHAPTER_ACCEPTED_ZONE name the
        same real zone and are NOT interchangeable in code. Collapsing them is
        the mistake this pair exists to make visible."""
        self.assertEqual(CHAPTER_ACCEPTED_ZONE, "US/Central")
        self.assertEqual(utils.CHAPTER_TIMEZONE, "America/Chicago")
        self.assertNotIn(utils.CHAPTER_TIMEZONE, TZ_TO_AN_TZ)

    def test_the_iana_spelling_is_not_drivable_and_fails_loudly(self):
        """"America/Chicago" and "US/Central" are the same zone under two
        names, but TZ_TO_AN_TZ is keyed only on the alias. Pinned as a KeyError
        rather than fixed: the guards that keep such rows away from Selenium
        (the form's ChoiceField, and acceptedZoneFor on the edit path) are the
        real protection, and a silent fallback here would hide their removal."""
        timezone = TimeZone(timezone="America/Chicago", hourOffsetStr="05")
        with self.assertRaises(KeyError):
            timezone.matches(AN_TIMEZONE_OPTIONS[0])
