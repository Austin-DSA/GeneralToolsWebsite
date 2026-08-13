"""tools.eventDiff: field-level diff between a stored PostedEvents row and a
freshly submitted EventInfo, plus the field -> system mapping the edit
preview screen uses to show which of Action Network / Zoom / Google Calendar
each change will touch.

Pure module - no DB writes, no network. The mapping itself is checked
field-by-field against EventAutomationDriver.publishEvent's actual call
sites (see tools/eventDiff.py's own citations); the two mappings most likely
to be wrong - instructions and locationName both touching Action Network
ONLY - get their own tests below.
"""
import datetime

from django.test import TestCase

from tools import eventDiff
from tools.EventAutomation import ActionNetworkAutomation, EventAutomationDriver
from tools.forms import acceptedZoneFor
from tools.models import PostedEvents
from tools.timezones import DateTimeWithAcceptedTimeZone


def makePostedEvent(**overrides):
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


def makeEventInfoFromEvent(event, **overrides):
    """An EventInfo that matches `event` exactly, i.e. what an unedited edit
    submission would produce - the baseline every test below starts from and
    overrides one field at a time.

    zoneName is built through acceptedZoneFor, NOT event.timezone directly:
    a real submitted form can only ever produce one of the four accepted
    aliases (NewEventForm.timezone's ChoiceField offers nothing else), so an
    EventInfo carrying the model's raw stored zone (which may be the IANA
    spelling, e.g. "America/Chicago") is not a realistic "nothing changed"
    baseline - it would trip the very alias-vs-IANA phantom-diff bug these
    tests exist to catch.
    """
    zoneName = acceptedZoneFor(event.timezone) or event.timezone
    fields = dict(
        title=event.title,
        eventType=event.eventType,
        start=DateTimeWithAcceptedTimeZone(
            wallTime=event.getStartLocalized().replace(tzinfo=None), zoneName=zoneName,
        ),
        end=DateTimeWithAcceptedTimeZone(
            wallTime=event.getEndLocalized().replace(tzinfo=None), zoneName=zoneName,
        ),
        locationName=event.locationName,
        streetAddress=event.streetAddress,
        city=event.city,
        state=event.state,
        zip=event.zip,
        description=event.description,
        instructions=event.instructions,
        country=event.country,
        zoomRequired=event.zoomRequired,
    )
    fields.update(overrides)
    return EventAutomationDriver.EventInfo(**fields)


class NoChangeTests(TestCase):
    def test_identical_eventinfo_produces_no_changes(self):
        event = makePostedEvent()
        eventInfo = makeEventInfoFromEvent(event)
        self.assertEqual(eventDiff.diffEvent(event, eventInfo), [])

    def test_zip_int_vs_string_is_not_a_phantom_change(self):
        # PostedEvents.zip is a CharField ("78751"); NewEventForm's zipcode is
        # an IntegerField, so an unedited submit round-trips as an int
        # (78751). Same zip, different type - must not diff.
        event = makePostedEvent(zip="78751")
        eventInfo = makeEventInfoFromEvent(event, zip=78751)
        self.assertEqual(eventDiff.diffEvent(event, eventInfo), [])

    def test_none_vs_empty_string_is_not_a_phantom_change(self):
        event = makePostedEvent(locationName="")
        eventInfo = makeEventInfoFromEvent(event, locationName=None)
        self.assertEqual(eventDiff.diffEvent(event, eventInfo), [])

    def test_timezone_stored_as_iana_name_is_not_a_phantom_time_change(self):
        # The found-and-fixed bug's other half: America/Chicago (stored) and
        # US/Central (what the form always submits) are the same zone. An
        # untouched event must not report "Time changed" just because the
        # stored spelling differs from the form's accepted alias - that would
        # push a pointless write to all three systems on every edit of an
        # old-style row.
        event = makePostedEvent(timezone="America/Chicago")
        eventInfo = makeEventInfoFromEvent(
            event,
            start=DateTimeWithAcceptedTimeZone(
                wallTime=event.getStartLocalized().replace(tzinfo=None), zoneName="US/Central",
            ),
            end=DateTimeWithAcceptedTimeZone(
                wallTime=event.getEndLocalized().replace(tzinfo=None), zoneName="US/Central",
            ),
        )
        self.assertEqual(eventDiff.diffEvent(event, eventInfo), [])


class TimeChangeTests(TestCase):
    def test_reschedule_produces_exactly_one_time_change_touching_all_three_systems(self):
        event = makePostedEvent()
        newStart = DateTimeWithAcceptedTimeZone(
            wallTime=event.getStartLocalized().replace(tzinfo=None) + datetime.timedelta(hours=1),
            zoneName="US/Central",
        )
        newEnd = DateTimeWithAcceptedTimeZone(
            wallTime=event.getEndLocalized().replace(tzinfo=None) + datetime.timedelta(hours=1),
            zoneName="US/Central",
        )
        eventInfo = makeEventInfoFromEvent(event, start=newStart, end=newEnd)

        changes = eventDiff.diffEvent(event, eventInfo)

        self.assertEqual(len(changes), 1)
        change = changes[0]
        self.assertEqual(change.label, "Time")
        self.assertEqual(set(change.systems), {"Action Network", "Zoom", "Google Calendar"})

    def test_zone_only_change_is_still_a_time_change(self):
        """Same wall time, different clock - a real reschedule for every attendee,
        even though the digits on the form did not move.

        This is now reachable from the UI: the edit form carries a timezone
        control again (reinstated on review of PR #39), so an organiser really can
        submit this. It is what makes a deliberate zone change visible on the
        confirmation screen instead of silent, which is the whole reason a
        deliberate change is acceptable where an incidental one is not - see
        EditEventForm.defaultZoneName.
        """
        event = makePostedEvent(timezone="US/Central")
        eventInfo = makeEventInfoFromEvent(
            event,
            start=DateTimeWithAcceptedTimeZone(
                wallTime=event.getStartLocalized().replace(tzinfo=None), zoneName="US/Eastern",
            ),
            end=DateTimeWithAcceptedTimeZone(
                wallTime=event.getEndLocalized().replace(tzinfo=None), zoneName="US/Eastern",
            ),
        )
        changes = eventDiff.diffEvent(event, eventInfo)
        self.assertEqual([c.label for c in changes], ["Time"])

    def test_time_change_display_values_are_readable_and_include_the_zone(self):
        event = makePostedEvent()
        newStart = DateTimeWithAcceptedTimeZone(
            wallTime=datetime.datetime(2030, 7, 1, 19, 0), zoneName="US/Central",
        )
        newEnd = DateTimeWithAcceptedTimeZone(
            wallTime=datetime.datetime(2030, 7, 1, 20, 0), zoneName="US/Central",
        )
        eventInfo = makeEventInfoFromEvent(event, start=newStart, end=newEnd)
        changes = eventDiff.diffEvent(event, eventInfo)
        change = changes[0]
        self.assertIn("18:00", change.oldValue)
        self.assertIn("America/Chicago", change.oldValue)
        self.assertIn("19:00", change.newValue)
        self.assertIn("US/Central", change.newValue)


class InstructionsAndLocationNameSystemMappingTests(TestCase):
    """The two mappings the task calls out as most likely to be wrong."""

    def test_instructions_change_touches_action_network_only(self):
        event = makePostedEvent(instructions="Bring the book")
        eventInfo = makeEventInfoFromEvent(event, instructions="Bring chapter 5 too")
        changes = eventDiff.diffEvent(event, eventInfo)
        instructionsChanges = [c for c in changes if c.label == "Instructions"]
        self.assertEqual(len(instructionsChanges), 1)
        self.assertEqual(instructionsChanges[0].systems, ["Action Network"])

    def test_location_name_change_touches_action_network_only(self):
        event = makePostedEvent(locationName="MonkeyWrench Books")
        eventInfo = makeEventInfoFromEvent(event, locationName="Little Walnut Creek Library")
        changes = eventDiff.diffEvent(event, eventInfo)
        locationChanges = [c for c in changes if c.label == "Location name"]
        self.assertEqual(len(locationChanges), 1)
        self.assertEqual(locationChanges[0].systems, ["Action Network"])


class OtherFieldMappingTests(TestCase):
    def test_title_change_touches_all_three_systems(self):
        event = makePostedEvent(title="Reading Group")
        eventInfo = makeEventInfoFromEvent(event, title="Reading Group (rescheduled)")
        changes = eventDiff.diffEvent(event, eventInfo)
        titleChanges = [c for c in changes if c.label == "Title"]
        self.assertEqual(len(titleChanges), 1)
        self.assertEqual(set(titleChanges[0].systems), {"Action Network", "Zoom", "Google Calendar"})

    def test_description_change_touches_an_and_gcal_but_not_zoom(self):
        event = makePostedEvent(description="Chapter 4")
        eventInfo = makeEventInfoFromEvent(event, description="Chapter 5")
        changes = eventDiff.diffEvent(event, eventInfo)
        descriptionChanges = [c for c in changes if c.label == "Description"]
        self.assertEqual(len(descriptionChanges), 1)
        self.assertEqual(set(descriptionChanges[0].systems), {"Action Network", "Google Calendar"})

    def test_country_change_touches_action_network_only(self):
        event = makePostedEvent(country="US")
        eventInfo = makeEventInfoFromEvent(event, country="CA")
        changes = eventDiff.diffEvent(event, eventInfo)
        countryChanges = [c for c in changes if c.label == "Country"]
        self.assertEqual(len(countryChanges), 1)
        self.assertEqual(countryChanges[0].systems, ["Action Network"])

    def test_street_address_change_touches_an_and_gcal(self):
        event = makePostedEvent(streetAddress="110 N Loop Blvd E")
        eventInfo = makeEventInfoFromEvent(event, streetAddress="835 W Rundberg Ln")
        changes = eventDiff.diffEvent(event, eventInfo)
        addressChanges = [c for c in changes if c.label == "Street address"]
        self.assertEqual(len(addressChanges), 1)
        self.assertEqual(set(addressChanges[0].systems), {"Action Network", "Google Calendar"})


class DisplayOrderTests(TestCase):
    def test_changes_come_back_title_then_time_then_location_then_text(self):
        event = makePostedEvent()
        eventInfo = makeEventInfoFromEvent(
            event,
            title="New Title",
            start=DateTimeWithAcceptedTimeZone(
                wallTime=event.getStartLocalized().replace(tzinfo=None) + datetime.timedelta(hours=1),
                zoneName="US/Central",
            ),
            end=DateTimeWithAcceptedTimeZone(
                wallTime=event.getEndLocalized().replace(tzinfo=None) + datetime.timedelta(hours=1),
                zoneName="US/Central",
            ),
            locationName="New Venue",
            description="New description",
            instructions="New instructions",
        )
        changes = eventDiff.diffEvent(event, eventInfo)
        self.assertEqual(
            [c.label for c in changes],
            ["Title", "Time", "Location name", "Description", "Instructions"],
        )


class SystemsTouchedTests(TestCase):
    def test_empty_changes_touches_nothing(self):
        self.assertEqual(eventDiff.systemsTouched([]), [])

    def test_union_is_deduplicated_and_in_the_stable_order(self):
        changes = [
            eventDiff.FieldChange(label="Description", oldValue="a", newValue="b", systems=["Action Network", "Google Calendar"]),
            eventDiff.FieldChange(label="Title", oldValue="a", newValue="b", systems=["Action Network", "Google Calendar", "Zoom"]),
        ]
        self.assertEqual(
            eventDiff.systemsTouched(changes), ["Action Network", "Zoom", "Google Calendar"],
        )

    def test_a_zoom_only_touching_change_still_orders_correctly(self):
        changes = [eventDiff.FieldChange(label="Title", oldValue="a", newValue="b", systems=["Zoom"])]
        self.assertEqual(eventDiff.systemsTouched(changes), ["Zoom"])
