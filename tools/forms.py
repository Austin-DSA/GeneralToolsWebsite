import typing
import pytz
import logging
import datetime
import copy

from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.utils.translation import gettext_lazy as _
from django.utils.safestring import mark_safe

from .timezones import CHAPTER_ACCEPTED_ZONE, DateTimeWithAcceptedTimeZone, TZ_TO_AN_TZ, TZ_TO_ZOOM_TZ
from .EventAutomation import EventAutomationDriver, ActionNetworkAutomation

from . import permissions
from . import utils
from .models import User, EventOwners, AccessRequests, LinkTree, LinkTreeItem, QRCode, PostedEvents

STATES = [
    "AL",
    "AK",
    "AZ",
    "AR",
    "CA",
    "CO",
    "CT",
    "DE",
    "FL",
    "GA",
    "HI",
    "ID",
    "IL",
    "IN",
    "IA",
    "KS",
    "KY",
    "LA",
    "ME",
    "MD",
    "MA",
    "MI",
    "MN",
    "MS",
    "MO",
    "MT",
    "NE",
    "NV",
    "NH",
    "NJ",
    "NM",
    "NY",
    "NC",
    "ND",
    "OH",
    "OK",
    "OR",
    "PA",
    "RI",
    "SC",
    "SD",
    "TN",
    "TX",
    "UT",
    "VT",
    "VA",
    "WA",
    "WV",
    "WI",
    "WY",
    "DC",
]

class EventTypes:
    TYPES = [
        (ActionNetworkAutomation.ANTypes.IN_PERSON, "In Person"),
        (ActionNetworkAutomation.ANTypes.VIRTUAL, "Virtual"),
        (ActionNetworkAutomation.ANTypes.HYBRID,"Hybrid")
    ]

# Re-exported so existing `from .forms import CHAPTER_TIMEZONE` callers (see
# ownerViews) keep working; the constant itself moved to utils, which models
# can import without the forms -> models cycle.
from .utils import CHAPTER_TIMEZONE  # noqa: E402  (kept beside its old definition site)


def _activeOwnerQueryset():
    """Owners that can actually receive events: active (permanent or unexpired)
    AND with at least one authorizer. This is the single definition of a
    "healthy" owner for form dropdowns; ownerViews.py recomputes the same
    predicate per-owner for its health badges - keep the two in sync.

    Called from form __init__, never at module level: the ``now`` comparison
    must be evaluated per-request, not frozen at import.
    """
    now = datetime.datetime.now(datetime.UTC)
    return (EventOwners.objects
            .annotate(ownerAuthorizerCount=Count("authorizers"))
            .filter(ownerAuthorizerCount__gt=0)
            .filter(Q(isPermanent=True) | Q(expiration__gt=now)))


# Minutes AN's date picker can actually represent (Full CRUD on Events plan
# §4.4c / ActionNetworkAutomation.CLAUDE.md landmine #2): EditEventScreen's
# _fillOutDatePicker only selects a <span class="minute"> whose text is one of
# these four values and RAISES on anything else. Snapping both event forms to
# this set - rather than letting AN silently round down - is what keeps AN,
# Zoom and Google Calendar agreeing on the same event time.
_QUARTER_HOUR_MINUTES = {0, 15, 30, 45}


class StaticTextWidget(forms.Widget):
    def render(self, name, value, attrs=None, renderer=None):
        value = value if value is not None else ""
        return mark_safe(f'<span class="static-form-text form-field w-full" name="{name}">{value}</span>')

class NewEventForm(forms.Form):
    class Keys:
        TITLE = "title"
        DESCRIPTION = "description"
        EVENT_TYPE = "eventType"
        # START_DATE = "startDate"
        START_TIME = "startTime"
        # END_DATE = "endDate"
        # No END_TIME. The end is derived from START_TIME + DURATION (see
        # convertToEventInfo) rather than entered, so there is no second
        # datetime for the two to disagree about.
        # Length is two inputs, not one. There is no DURATION key any more -
        # the total is computed in clean() and read back with
        # totalDurationMinutes().
        DURATION_HOURS = "durationHours"
        DURATION_MINUTES = "durationMinutes"
        # A real field again, but read it through eventZoneName() rather than
        # straight out of cleaned_data - EditEventForm defaults it to the row's
        # own stored zone, and eventZoneName() is the one place that resolves
        # "submitted choice, else this form's default".
        TIMEZONE = "timezone"
        INSTRUCTIONS = "instructions"
        LOCATION_NAME = "locationName"
        ADDRESS = "address"
        CITY = "city"
        STATE = "state"
        COUNTRY = "country"
        ZIP_CODE = "zipcode"
        OWNER = "owner"
        IGNORE_RESOLVEABLE_CONFLICTS = "ignoreResolveableConflics"
        # ZOOM_REQUIRED = "zoomRequired"

    # Restricted to healthy owners in __init__ (see _activeOwnerQueryset). This
    # is a selection filter, not the security gate - the views' isActive() and
    # authorizer-membership checks remain authoritative. A crafted POST naming
    # an unhealthy owner fails validation here as an invalid choice.
    owner = forms.ModelChoiceField(
        label="Event Owner",
        widget=forms.Select(attrs={"class": "form-field w-full"}),
        to_field_name="name",
        queryset=EventOwners.objects.none()
    )
    title = forms.CharField(
        label="Event title",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
    )
    description = forms.CharField(
        label="Description",
        widget=forms.Textarea(attrs={"rows": "5", "class": "form-field w-full"}),
    )
    eventType = forms.TypedChoiceField(
        label="Event Type",
        widget=forms.Select(attrs={"class": "form-field w-full"}),
        choices=EventTypes.TYPES,
        coerce=int,
        empty_value=0
    )
    # Shown only for In Person (the create templates' JS keys off eventType).
    #
    # Third rewrite. The original said Action Network "will deduce the timezone
    # by the physical location, so make sure the timezone field matches", which
    # read as though the picker fed AN - it never did, and still does not: for
    # an In Person event ActionNetworkAutomation does not touch AN's timezone
    # dropdown at all (the guard at ActionNetworkAutomation.py:542 runs only for
    # VIRTUAL and HYBRID). The second version fixed the reason but still told the
    # reader to pick a zone as though that were the fix. The third said "Echo
    # publishes every event in Central Time", which was true only for the window
    # when there was no picker.
    #
    # So: name both levers and say which system reads which. The zone control
    # governs Zoom and Google Calendar; the ADDRESS governs Action Network. What
    # the user has to keep true is that the two agree - and the copy must not
    # imply that changing the zone will move AN's reading of an In Person event,
    # because it will not.
    timezoneWarning = forms.CharField(
        initial="""
        For an In Person event these two do not feed the same systems: Zoom and Google Calendar use the timezone set beside the start time, while Action Network ignores it and reads the start time as local to the address you enter below.
        They agree as long as the address is in that timezone. If it is not, the same event will show different times in different places - publish it directly in Action Network instead.

        If the location is secret and will be emailed to people who RSVP, put '-' in the Location Name and Street Address, then fill in only the city and zip code.
        """,
        widget=StaticTextWidget(),
        required=False,
        # Not "Time Zone Warning" - the second paragraph is address advice,
        # and a label naming only the timezone is why this notice reads as a
        # non-sequitur.
        label="Timezone and location",
    )
    # type="datetime-local" gives the native browser date/time picker; its
    # value format is fixed as YYYY-MM-DDTHH:MM, hence the explicit
    # widget format + input_formats.
    #
    # step="900" makes the native picker step in 15-minute jumps and refuse an
    # off-boundary value client-side. That is a convenience, not the guarantee:
    # browsers differ on whether step is enforced for TYPED input (base.html
    # snaps a typed value for that reason), so clean_startTime re-checks it
    # server-side regardless.
    #
    # The label does NOT name the zone. It used to read "Start time (Central)"
    # during the window when there was no picker and that parenthetical was the
    # only thing on the form naming the clock. The timezone field below sits
    # inline in the same row and carries that word itself, so repeating it in
    # the label would state the clock twice - and, worse, state it statically
    # right next to a control that can change it.
    startTime = forms.DateTimeField(
        label="Start time",
        widget=forms.DateTimeInput(
            attrs={"class": "form-field w-full", "type": "datetime-local", "step": "900"},
            format="%Y-%m-%dT%H:%M",
        ),
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"],
        help_text=(
            "Must land on a 15-minute mark (:00, :15, :30 or :45). "
            "Action Network's date picker cannot represent any other minute."
        ),
    )
    # Declared immediately after startTime on purpose: the three event
    # templates render the two as ONE row (tools/common/startTimeRow.html) by
    # catching `startTime` in their field loop and skipping this one, which only
    # reads correctly if the two are adjacent in declaration order.
    #
    # Reinstated after review on PR #39. An earlier revision deleted it and
    # hardcoded the chapter zone; the objection was that Echo should be
    # deployable by another chapter, and that an event is sometimes scheduled to
    # line up with one in a different zone. Both are real and neither is
    # expressible without this field.
    #
    # What made the old version feel like clutter was never the choice - it was
    # a full-width labelled row of its own, carrying as much visual weight as
    # the event title, for a question whose answer is "Central" essentially
    # always. So it comes back as a QUIET inline control beside the start time
    # (.form-field-quiet in _forms.css): at rest it reads as the parenthetical
    # the startTime label used to hardcode, and grows a border on hover/focus.
    # Net weight on the form is unchanged from having no picker at all; the
    # choice is simply reachable again. Do not "fix" this by promoting it back
    # to its own row.
    #
    # HISTORICAL TRAP, and why `initial` is the constant rather than a literal:
    # ChoiceField.initial must equal one of the choice VALUES or nothing renders
    # `selected` and the browser silently falls back to the first <option>. This
    # field's initial was "America/Chicago" for a long time, which matches no
    # choice - it only ever looked correct because 'US/Central' happens to be
    # first in TZ_TO_AN_TZ. CHAPTER_ACCEPTED_ZONE is an accepted alias and so is
    # a real choice value; pinned by test_the_default_is_actually_a_choice_value.
    #
    # Labels are Action Network's own readable words ("Central"), not the US/*
    # aliases. The alias is a lookup key; four of them stacked in a dropdown
    # read as configuration rather than as a clock.
    timezone = forms.ChoiceField(
        label="Timezone",
        widget=forms.Select(attrs={"class": "form-field form-field-quiet"}),
        choices=list(TZ_TO_AN_TZ.items()),
        initial=CHAPTER_ACCEPTED_ZONE,
    )
    # These two replace the second datetime-local that used to ask for an end
    # time. Three things that pair got wrong, all of which disappear with a
    # length: an end before the start, an end silently left on the wrong DAY,
    # and an end on a minute Action Network's picker cannot store.
    #
    # Split in two rather than one combined dropdown so the hours side can be
    # unbounded - see utils.DEFAULT_DURATION_HOURS. min_value=0 (not 1) because
    # a 45-minute event is 0h 45m; clean() below rejects the 0h 0m corner the
    # two fields can still express between them.
    durationHours = forms.IntegerField(
        label="Duration (hours)",
        widget=forms.NumberInput(attrs={"class": "form-field w-full", "step": "1", "min": "0"}),
        min_value=0,
        initial=utils.DEFAULT_DURATION_HOURS,
    )
    durationMinutes = forms.TypedChoiceField(
        label="Duration (minutes)",
        widget=forms.Select(attrs={"class": "form-field w-full"}),
        choices=utils.durationMinuteChoices(),
        coerce=int,
        initial=utils.DEFAULT_DURATION_MINUTES_PART,
    )
    instructions = forms.CharField(
        label="Instructions",
        widget=forms.Textarea(attrs={"rows": "5", "class": "form-field w-full"}),
    )
    locationName = forms.CharField(
        label="Location name",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}), required=False
    )
    address = forms.CharField(
        label="Address", widget=forms.TextInput(attrs={"class": "form-field w-full"}), required=False
    )
    city = forms.CharField(
        label="City",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
        initial="Austin",
        required=False
    )
    choices = {state: state for state in STATES}
    state = forms.ChoiceField(
        widget=forms.Select(attrs={"class": "form-field w-full"}),
        choices=choices,
        initial="TX",
        required=False
    )
    country = forms.CharField(
        label="Country",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
        initial="US",
        required=False,
    )
    zipcode = forms.IntegerField(
        label="Zip code", 
        widget=forms.NumberInput(attrs={"class": "form-field w-full"}),
        required=False,
    )
    ignoreResolveableConflics = forms.BooleanField(
        label="Publish even if the calendar is busy",
        help_text="Normally we stop if another event already overlaps this time on Google Calendar. "
        "Check this to publish anyway. (A Zoom conflict can never be overridden - there has to be a free Zoom account.)",
        widget=forms.CheckboxInput(),
        required=False,
    )
    # zoomRequired = forms.BooleanField(
    #     label="Zoom Meeting Required",
    #     widget=forms.CheckboxInput(),
    #     required=False,
    #     initial=True
    # )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields[NewEventForm.Keys.OWNER].queryset = _activeOwnerQueryset()

    def clean_startTime(self):
        """Reject a start Action Network's date picker could not store.

        Previously enforced only on EditEventForm, so the create flow could
        accept 6:37 PM and then blow up mid-publish inside Selenium
        (_fillOutDatePicker RAISES on a minute outside this set) - after the
        Zoom meeting had already been made. Checking it here turns that into a
        field error on a form the user is still looking at.
        """
        value = self.cleaned_data[NewEventForm.Keys.START_TIME]
        if value.minute not in _QUARTER_HOUR_MINUTES or value.second != 0 or value.microsecond != 0:
            raise ValidationError(
                "Start time must be on a 15-minute boundary (:00, :15, :30 or :45) - "
                "Action Network cannot store other times."
            )
        return value

    def totalDurationMinutes(self) -> int:
        """The two length inputs as a single span, for callers that want it.

        Reads cleaned_data, so it is only meaningful after validation. Returns
        0 if either half failed to clean, which clean() below has already
        turned into a user-visible error.
        """
        hours = self.cleaned_data.get(NewEventForm.Keys.DURATION_HOURS)
        minutes = self.cleaned_data.get(NewEventForm.Keys.DURATION_MINUTES)
        if hours is None or minutes is None:
            return 0
        return hours * 60 + minutes

    def defaultZoneName(self) -> str:
        """The zone this form falls back to when the user has not chosen one.

        A hook, not a constant read, because EditEventForm overrides it: a row
        published in another zone must keep that zone through an edit. Forcing
        the chapter zone there would move an existing event by an hour or more
        as a side effect of a title change.
        """
        return CHAPTER_ACCEPTED_ZONE

    def eventZoneName(self) -> str:
        """The accepted-alias zone this event's times are read in.

        The submitted choice wins; defaultZoneName() covers the two cases where
        there is no choice to read - the form has not been validated yet (this
        is safe to call from __init__ and from a template), and the field failed
        to clean, where the field-level error is already what the user sees.

        Read the zone through here and never through
        ``cleaned_data["timezone"]`` directly. The direct read is correct on
        NewEventForm and quietly wrong on EditEventForm, which is exactly the
        kind of difference a subclass hook exists to absorb.
        """
        zone = getattr(self, "cleaned_data", {}).get(NewEventForm.Keys.TIMEZONE)
        return zone or self.defaultZoneName()

    def clean(self):
        """Reject a zero-length event.

        The only length the two inputs can express that the old single
        dropdown could not: its smallest choice was 15 minutes, so it had no
        zero. Left unchecked, 0h 0m means start == end, which is a real row
        with a blank duration on every list page (formatMinutes returns "" for
        a non-positive span) and an event Action Network has no sane reading
        of.
        """
        cleaned = super().clean()
        hours = cleaned.get(NewEventForm.Keys.DURATION_HOURS)
        minutes = cleaned.get(NewEventForm.Keys.DURATION_MINUTES)
        # Only when both halves cleaned - otherwise the field-level errors
        # already say what is wrong and this would pile a second, vaguer
        # message on top of them.
        if hours is not None and minutes is not None and hours * 60 + minutes <= 0:
            raise ValidationError(
                "An event has to last some time - set the hours, the minutes, or both."
            )

        # The hours input has no maximum on purpose (a weekend-long event has
        # to be expressible), but "no policy ceiling" is not the same as "any
        # integer". convertToEventInfo derives the end as start + the span, and
        # datetime tops out at year 9999, so a long-enough entry raises
        # OverflowError from inside the view - a 500, not a form error, on all
        # three flows. One digit too many in a number input is enough. Checked
        # here by attempting the very arithmetic the view will do, rather than
        # by inventing a cap, so the limit stays exactly "the calendar can
        # represent it" and never quietly rules out a legitimate long event.
        start = cleaned.get(NewEventForm.Keys.START_TIME)
        if start is not None and hours is not None and minutes is not None:
            try:
                start.replace(tzinfo=None) + datetime.timedelta(minutes=hours * 60 + minutes)
            except (OverflowError, OSError, ValueError):
                raise ValidationError(
                    "That length runs off the end of the calendar. Pick a shorter one."
                )
        return cleaned

    def clean_zipcode(self):
        data = self.cleaned_data[NewEventForm.Keys.ZIP_CODE]
        # Zip code is not always necessary
        if data is None:
            return ""
        zip_str = str(data)

        if len(zip_str) == 5:
            return data

        else:
            raise ValidationError(_("Zip code must be five digits long"))

    def convertToEventInfo(self) -> EventAutomationDriver.EventInfo | None:
        if not self.is_valid():
            return None
        formData = self.cleaned_data
        # Through the hook, not straight out of formData: the submitted choice
        # if there is one, else this form's default (the chapter zone on a
        # create, the row's own stored zone on an edit). See eventZoneName().
        timezoneStr = self.eventZoneName()
        start: datetime.datetime = formData[NewEventForm.Keys.START_TIME]
        # The start date in the form appears to assume UTC time zone
        # We need to force localize to the input timezone
        # BTW I hate timezones
        if start.tzinfo is not None:
            start = start.replace(tzinfo=None)
        # Derived from the length the user chose, on the naive wall clock and
        # BEFORE any zone is attached. That ordering is deliberate: a "2h"
        # event that straddles a DST change is two hours on the wall clock,
        # which is what both the organiser and Action Network's picker mean by
        # it. Adding the delta after localizing would instead make it two
        # hours of elapsed time and shift the end by an hour on those two days
        # a year. DateTimeWithAcceptedTimeZone stores wall time + zone for
        # exactly this reason.
        end = start + datetime.timedelta(minutes=self.totalDurationMinutes())
        eventType = formData[NewEventForm.Keys.EVENT_TYPE]
        zoomRequired = eventType in [ActionNetworkAutomation.ANTypes.HYBRID, ActionNetworkAutomation.ANTypes.VIRTUAL]
        eventInfo = EventAutomationDriver.EventInfo(
            title=formData[NewEventForm.Keys.TITLE],
            start=DateTimeWithAcceptedTimeZone(wallTime=start, zoneName=timezoneStr),
            end=DateTimeWithAcceptedTimeZone(wallTime=end, zoneName=timezoneStr),
            locationName=formData[NewEventForm.Keys.LOCATION_NAME],
            streetAddress=formData[NewEventForm.Keys.ADDRESS],
            city=formData[NewEventForm.Keys.CITY],
            state=formData[NewEventForm.Keys.STATE],
            zip=formData[NewEventForm.Keys.ZIP_CODE],
            description=formData[NewEventForm.Keys.DESCRIPTION],
            instructions=formData[NewEventForm.Keys.INSTRUCTIONS],
            country=formData[NewEventForm.Keys.COUNTRY],
            zoomRequired=zoomRequired,
            eventType=eventType
        )
        return eventInfo


# NewEventForm.timezone is a ChoiceField offering only the four US/* aliases
# in TZ_TO_AN_TZ (tools/timezones.py) - but PostedEvents.timezone is a free
# CharField, and DateTimeWithAcceptedTimeZone accepts anything in
# pytz.all_timezones_set. A row can legitimately hold the IANA spelling (e.g.
# "America/Chicago") instead of the alias the form offers ("US/Central") -
# these are the SAME IANA tzdata entry under two names, but the ChoiceField
# only recognizes the alias spelling as a valid choice. Found while wiring the
# edit view: without this, initialFromEvent below hands such a row's zone
# straight to the ChoiceField, which doesn't offer it - the field renders with
# nothing selected, and any submit fails "Select a valid choice", for a
# reason the user has no way to act on.
#
# Derived from TZ_TO_ZOOM_TZ (whose values are exactly the IANA names for
# those four aliases) rather than hand-written, so it cannot drift out of
# step if a fifth zone is ever added there.
_IANA_TO_ACCEPTED_ZONE = {iana: alias for alias, iana in TZ_TO_ZOOM_TZ.items()}


def acceptedZoneFor(storedZone: str) -> str | None:
    """Normalize any zone name PostedEvents.timezone might hold to one of the
    four aliases NewEventForm.timezone's ChoiceField actually offers.

    Returns None - never a default - when the stored zone maps to neither an
    accepted alias nor a known IANA equivalent. Substituting a default here
    would silently move the event to a different, wrong zone; a caller that
    can't resolve a zone must refuse to proceed rather than guess.
    """
    if storedZone in TZ_TO_AN_TZ:
        return storedZone
    return _IANA_TO_ACCEPTED_ZONE.get(storedZone)


class EditEventForm(NewEventForm):
    """Edit an already-published PostedEvents row (Full CRUD on Events plan
    §4.4). Subclasses NewEventForm rather than duplicating it - create and
    edit share almost every field; only the differences below exist, and they
    are each a deliberate decision from the plan, not an oversight.
    """

    # Overrides NewEventForm.timezoneWarning, not deletes it: the underlying
    # point - timezone and physical location have to agree or Action
    # Network's calendar entry will be wrong - still applies on an edit. But
    # NewEventForm's copy is written for someone filling out a brand new
    # event ("When CREATING an In Person event...") and its second half is
    # create-time-only advice (typing '-' into the location fields to hide a
    # secret address before it's ever been published anywhere). Neither line
    # is actionable on an edit, so the field is reworded here rather than
    # left showing instructions for a step that already happened. Still a
    # StaticTextWidget / required=False - it stays a non-input notice, not a
    # real field.
    timezoneWarning = forms.CharField(
        initial="""
        For an In Person event, Action Network reads the start time as local to the address on this event, while Zoom and Google Calendar use the timezone set beside the start time.
        Those agree as long as the address is in that timezone.
        If you change either one, check they still match, or the same event will show different times in different places.
        """,
        widget=StaticTextWidget(),
        required=False,
        label="Timezone and location",
    )

    # A VIRTUAL event has no physical location, so the address block is dead
    # space on its form.
    LOCATION_FIELDS = (
        NewEventForm.Keys.LOCATION_NAME,
        NewEventForm.Keys.ADDRESS,
        NewEventForm.Keys.CITY,
        NewEventForm.Keys.STATE,
        NewEventForm.Keys.COUNTRY,
        NewEventForm.Keys.ZIP_CODE,
    )
    TIMEZONE_NOTICE_FIELD = "timezoneWarning"

    @property
    def irrelevantFieldNames(self) -> tuple[str, ...]:
        """Names the template should render as hidden rows.

        Mirrors exactly what the create templates' JS does off the eventType
        dropdown, because the two forms should not disagree about what applies
        to a given event type. That JS approach cannot be reused here -
        eventType is disabled on an edit, so its `onchange` can never fire -
        and it does not need to be: the type is fixed and known server-side.

        The two rules are independent, which is why this is not one flat list:

        * the address block goes away only for VIRTUAL (In Person and Hybrid
          both have a real location);
        * the timezone notice appears only for IN_PERSON, because it is only
          true there. For VIRTUAL and HYBRID, ActionNetworkAutomation DOES set
          AN's timezone dropdown (the guard at ActionNetworkAutomation.py:542),
          so telling a Hybrid organiser that Echo does not send the timezone
          would be flatly wrong.

        Names stay in `fields` rather than being deleted - convertToEventInfo()
        reads every location field unconditionally, so an unrendered input
        posts nothing and would blank the stored values.
        """
        anTypes = ActionNetworkAutomation.ANTypes
        hidden = []
        if self._event.eventType == anTypes.VIRTUAL:
            hidden.extend(self.LOCATION_FIELDS)
        if self._event.eventType != anTypes.IN_PERSON:
            hidden.append(self.TIMEZONE_NOTICE_FIELD)
        return tuple(hidden)

    def __init__(self, *args, event: PostedEvents, **kwargs):
        # eventType is disabled below, and a disabled field's value comes from
        # `initial`, never from POST data - so the caller MUST supply the
        # event's real stored eventType via initial or the field would render
        # (and silently coerce to) the field's own class-level default instead
        # of what's actually stored. Making `event` a required kwarg here,
        # and building initial from it ourselves, makes that impossible to
        # get wrong - the caller cannot construct this form without ever
        # naming the event, and the correct initial value follows
        # automatically regardless of whether the caller also passes its own
        # `initial` (e.g. the GET view path does, the POST path does not -
        # both must still get the right eventType).
        initial = self.initialFromEvent(event)
        initial.update(kwargs.pop("initial", None) or {})
        kwargs["initial"] = initial
        self._event = event
        super().__init__(*args, **kwargs)

        # owner is "Never" editable per plan §4.4 - not merely out of scope for
        # v1 like eventType below, but permanently undefined: there is no
        # meaning for "who re-authorizes this event" or "does the old owner's
        # authorizer list still apply" once an owner changes. Delete the field
        # outright rather than disable it. convertToEventInfo() (NewEventForm)
        # never reads Keys.OWNER, so nothing downstream needs to change.
        del self.fields[NewEventForm.Keys.OWNER]

        # eventType is v2 scope (plan §4.4): switching In Person <-> Virtual/
        # Hybrid is a create/delete disguised as an update (it mints or drops
        # a Zoom meeting and adds/removes the AN virtual-link fields), not a
        # real edit. The field stays RENDERED so the user can see what the
        # event currently is, but `disabled=True` is the actual security
        # property, not a UI hint: Django's disabled fields ignore whatever
        # value was POSTed and always use `initial` instead, so a crafted POST
        # naming a different eventType cannot change it no matter what the
        # client renders or sends. Because convertToEventInfo() still reads
        # this field (to derive zoomRequired), it must stay present - deleting
        # it like `owner` above would break that read.
        self.fields[NewEventForm.Keys.EVENT_TYPE].disabled = True

        # The edit preview does not run a conflict dry run in this phase (that
        # stays unresolved future work per the plan) - a flag promising to
        # publish past a conflict we never checked for would be a lie to the
        # user, so it is removed rather than left inert. Keep the existing
        # misspelling ("...Conflics") - it is the live NewEventForm field
        # name, and "fixing" it here would just create a second, different
        # key that nothing reads.
        del self.fields[NewEventForm.Keys.IGNORE_RESOLVEABLE_CONFLICTS]

        # No startTime label rewrite here. There was one, for the window when
        # NewEventForm hardcoded "Start time (Central)" and an edit had to
        # correct that to the row's real zone - a label naming the wrong clock
        # invites the user to "correct" a time that was right. The timezone
        # control is back and initialFromEvent seeds it with this row's own
        # zone, so the row's clock is named by the control itself, on both forms,
        # with nothing to keep in sync. Do not reinstate the override.

        # A row published before the duration inputs existed was built from a
        # free end time, so its sub-hour remainder can be anything - 50
        # minutes, or 20. Neither tidy option is acceptable: rejecting it
        # strands the user on a value the form refuses to offer, and snapping
        # it to the nearest choice would silently MOVE the event's end time
        # during an edit that never touched it. Add the row's own remainder as
        # an extra choice instead, so it round-trips unchanged and the user
        # can still pick a standard length if they want one.
        #
        # Only the MINUTES field needs this. The hours side is a plain number
        # with no maximum, so it already accepts any legacy span - including
        # the multi-day ones, which arrive as 48h or 51h rather than a day
        # count.
        #
        # self.fields is safe to mutate: BaseForm.__init__ (via super() above)
        # already deep-copied base_fields, and ChoiceField.__deepcopy__ copies
        # _choices too. We still never touch NewEventForm.base_fields - see
        # test_edit_event_form.py's proof that the create form is unchanged
        # after instantiating this subclass.
        _, legacyMinutes = utils.splitDuration(EditEventForm.storedDurationMinutes(event))
        minutesField = self.fields[NewEventForm.Keys.DURATION_MINUTES]
        if legacyMinutes not in {int(value) for value, _ in minutesField.choices}:
            minutesField.choices = sorted(
                [*minutesField.choices, (legacyMinutes, str(legacyMinutes))],
                key=lambda choice: int(choice[0]),
            )

    @staticmethod
    def storedDurationMinutes(event: PostedEvents) -> int:
        """This row's length in WALL-CLOCK minutes, which is the unit the two
        duration inputs are denominated in.

        The distinction only bites across a DST change, and there it is the
        difference between an edit being a no-op and an edit silently moving
        the event. getStartLocalized()/getEndLocalized() come back as pytz
        datetimes carrying *different* fixed-offset tzinfo objects either side
        of a transition (CDT vs CST), so subtracting them aware converts to UTC
        and yields ELAPSED time. convertToEventInfo then adds the number back
        onto the naive wall clock. Mix the two and the arithmetic does not
        round-trip: a stored 1:00 AM CDT -> 3:00 AM CST row (2 hours on the
        wall, 3 elapsed) pre-filled as 3h, and saving it untouched pushed the
        end out to 4:00 AM on Zoom, Google Calendar and Action Network.

        Stripping tzinfo first makes both halves wall-clock, so an untouched
        edit is a fixed point. Every row that does not straddle a transition is
        unaffected - the two readings are identical.

        Note the on-page duration (models.getDurationStr -> utils.formatDuration)
        deliberately still reports ELAPSED time: that row really does occupy
        three hours. So on those two days a year the list can read 3h while the
        edit form reads 2h 0m. That is a real divergence and it is the correct
        one - the form must agree with the arithmetic that will rebuild the
        end, not with the prose.
        """
        return utils.durationMinutes(
            event.getStartLocalized().replace(tzinfo=None),
            event.getEndLocalized().replace(tzinfo=None),
        )

    @staticmethod
    def initialFromEvent(event: PostedEvents) -> dict:
        """The form's ``initial`` dict for editing ``event``. Called both by
        __init__ (so the eventType initial value can never be forgotten - see
        above) and directly by the view to pre-fill the GET form.

        Three field renames between the model and NewEventForm are the
        easiest thing to get wrong here: model `streetAddress` -> form
        `address`, model `zip` -> form `zipcode` (also an int/str conversion -
        the model stores zip as a CharField, the form field is an
        IntegerField). Get any of these silently wrong and the edit form loads
        someone else's field into a blank slot instead of erroring.
        """
        # zip is a free CharField(max_length=10), which fits ZIP+4 exactly, but
        # the form field is an IntegerField. int("78704-1234") raises, and this
        # runs during form construction - so a single hyphenated row 500s the
        # edit page on both GET and POST instead of loading. Keep the five-digit
        # base (what clean_zipcode accepts, and all three integrations use)
        # rather than blanking the field, which would quietly erase a stored
        # value on the next save.
        rawZip = (event.zip or "").strip().split("-")[0].strip()
        durationHours, durationMinutes = utils.splitDuration(
            EditEventForm.storedDurationMinutes(event)
        )
        return {
            NewEventForm.Keys.TITLE: event.title,
            NewEventForm.Keys.DESCRIPTION: event.description,
            NewEventForm.Keys.EVENT_TYPE: event.eventType,
            # Naive local wall time - matches what NewEventForm's own
            # startTime/endTime fields expect (see convertToEventInfo, which
            # strips tzinfo the same way before handing off to
            # DateTimeWithAcceptedTimeZone).
            NewEventForm.Keys.START_TIME: event.getStartLocalized().replace(tzinfo=None),
            # The end is not a field any more - the form asks for a length and
            # derives the end from it. __init__ above guarantees the minutes
            # half is a valid choice even when the stored span is a legacy
            # one, and the hours half has no maximum to exceed.
            NewEventForm.Keys.DURATION_HOURS: durationHours,
            NewEventForm.Keys.DURATION_MINUTES: durationMinutes,
            # Normalized, NOT the raw column. PostedEvents.timezone is a free
            # CharField and may hold the IANA spelling ("America/Chicago"),
            # which the ChoiceField does not offer - handing it over raw renders
            # the control with nothing selected and makes every submit fail
            # "Select a valid choice", for a reason the user cannot act on. See
            # acceptedZoneFor's own docstring. It returns None for a zone Echo
            # cannot drive at all; the view blocks the form outright in that
            # case (_editBlockedReason), so None never reaches a rendered page.
            NewEventForm.Keys.TIMEZONE: acceptedZoneFor(event.timezone),
            NewEventForm.Keys.INSTRUCTIONS: event.instructions,
            NewEventForm.Keys.LOCATION_NAME: event.locationName,
            NewEventForm.Keys.ADDRESS: event.streetAddress,
            NewEventForm.Keys.CITY: event.city,
            NewEventForm.Keys.STATE: event.state,
            NewEventForm.Keys.COUNTRY: event.country,
            NewEventForm.Keys.ZIP_CODE: int(rawZip) if rawZip.isdigit() else None,
        }

    def defaultZoneName(self) -> str:
        """This row's own stored zone, not the chapter default.

        An edit must never move an event to another clock as a SIDE EFFECT of
        changing something else, so the zone the row was published in is what
        this form falls back to and what initialFromEvent pre-selects. A user
        who deliberately changes the control still wins - eventZoneName() reads
        the submitted choice first - which is a different thing from a silent
        move: it shows up on the confirmation screen as a Time change, because
        eventDiff._timeChanged compares the zone as well as the instants.

        Note the fixed-point property this preserves: because the pre-selected
        value IS the stored zone, an untouched submit posts the stored zone back
        and the zone does not move. Forcing CHAPTER_ACCEPTED_ZONE here instead
        would drag every non-Central row to Central on any edit at all.

        acceptedZoneFor normalizes the IANA spelling the column may hold back
        to the alias TZ_TO_AN_TZ / TZ_TO_ZOOM_TZ require; it returns None for a
        zone Echo does not handle, but the view refuses to open the form at all
        in that case (_editBlockedReason in eventViews.py), so the fallback
        here is unreachable defence rather than a silent substitution.
        """
        return acceptedZoneFor(self._event.timezone) or CHAPTER_ACCEPTED_ZONE

    # No clean() checking end > start, and no clean_endTime. Both used to live
    # here because the create form did not validate either one. Asking for a
    # length instead makes both unrepresentable: the end is derived from the
    # start, so it cannot precede it, and it lands on the same 15-minute grid
    # as whatever clean_startTime (now on NewEventForm) let through. The one
    # bad length the two inputs CAN express, 0h 0m, is caught by
    # NewEventForm.clean(). Do not reinstate them against form input that
    # cannot produce the failure.


class ApproveDelegatedEventForm(forms.Form):
    class Keys:
        APPROVE = "approve"
        REASON = "reason"
    approve = forms.ChoiceField(
        widget=forms.Select(attrs={"class": "form-field w-full"}),
        choices={x: x for x in ["YES", "NO"]},
        initial="YES",
    )
    reason = forms.CharField(
        label="Reason (optional)",
        widget=forms.Textarea(attrs={"rows": "3", "class": "form-field w-full"}),
        required=False,
    )


class RegisterForm(UserCreationForm):
    """Self-service account creation. New accounts are active immediately but
    carry no permissions - everything useful is granted later via groups or an
    access request."""

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "first_name", "last_name", "email")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Approval emails and getUserNameString() depend on these.
        for name in ("first_name", "last_name", "email"):
            self.fields[name].required = True
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-field w-full")
        # Autocomplete hints so browser password managers treat this as a
        # proper sign-up form (offer to generate + save the password).
        # UserCreationForm already sets autocomplete="new-password" on both
        # password fields and "username" on username.
        for name, token in (
            ("email", "email"),
            ("first_name", "given-name"),
            ("last_name", "family-name"),
        ):
            self.fields[name].widget.attrs.setdefault("autocomplete", token)
        # Mirror MinimumLengthValidator for native browser validation
        self.fields["password1"].widget.attrs.setdefault("minlength", "8")

    def clean_email(self):
        email = self.cleaned_data["email"]
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError("An account with this email address already exists.")
        return email


class AccessRequestForm(forms.Form):
    class Keys:
        TARGET = "target"
        JUSTIFICATION = "justification"

    OWNER_PREFIX = "o"
    PERMISSION_PREFIX = "p"

    target = forms.ChoiceField(
        label="What access do you need?",
        widget=forms.Select(attrs={"class": "form-field w-full"}),
    )
    justification = forms.CharField(
        label="Why do you need it?",
        widget=forms.Textarea(attrs={"rows": "5", "class": "form-field w-full"}),
        min_length=1,
    )

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        # Members apply to join an event owner (committee) - approval adds them
        # to owner.authorizers, and the owner's current authorizers become the
        # peer reviewers (mirrors the old group-peer rule). Only owners that can
        # still receive events are offered (permanent or unexpired); an expired
        # owner can't approve anything. RBAC groups are assigned by an admin via
        # Manage Access, not self-requested here.
        now = datetime.datetime.now(datetime.UTC)
        activeOwners = (
            EventOwners.objects
            .filter(Q(isPermanent=True) | Q(expiration__gt=now))
            .order_by("name")
        )
        ownerChoices = [
            (f"{self.OWNER_PREFIX}:{owner.id}", owner.name)
            for owner in activeOwners
        ]
        permissionChoices = [
            (f"{self.PERMISSION_PREFIX}:{permission.id}", permission.name)
            for permission in permissions.getRequestablePermissions()
        ]
        self.fields[self.Keys.TARGET].choices = [
            ("Event Owners", ownerChoices),
            ("Permissions", permissionChoices),
        ]

    def clean(self):
        cleanedData = super().clean()
        targetValue = cleanedData.get(self.Keys.TARGET)
        if not targetValue:
            return cleanedData
        kind, _, targetId = targetValue.partition(":")
        owner = None
        permission = None
        # The ChoiceField already validated the value against the rendered
        # choices, but the target may have been deleted since the form loaded
        if kind == self.OWNER_PREFIX:
            owner = EventOwners.objects.filter(id=targetId).first()
            if owner is None:
                raise ValidationError("The selected option is no longer available.")
            if owner.authorizers.filter(id=self.user.id).exists():
                raise ValidationError(f"You can already publish events for {owner.name}.")
            alreadyPending = AccessRequests.objects.filter(
                requester=self.user, owner=owner, status=AccessRequests.Status.REQUESTED
            ).exists()
        else:
            permission = Permission.objects.filter(id=targetId).first()
            if permission is None:
                raise ValidationError("The selected option is no longer available.")
            if self.user.has_perm("tools." + permission.codename):
                raise ValidationError(f"You already have the permission {permission.name}.")
            alreadyPending = AccessRequests.objects.filter(
                requester=self.user, permission=permission, status=AccessRequests.Status.REQUESTED
            ).exists()
        if alreadyPending:
            raise ValidationError("You already have a pending request for this access.")
        # group is no longer self-requestable here, but the view reads all three
        # keys uniformly when creating the row - keep it present and null.
        cleanedData["group"] = None
        cleanedData["owner"] = owner
        cleanedData["permission"] = permission
        return cleanedData


class ReviewAccessRequestForm(forms.Form):
    class Keys:
        APPROVE = "approve"
        REASON = "reason"

    approve = forms.ChoiceField(
        widget=forms.Select(attrs={"class": "form-field w-full"}),
        choices={x: x for x in ["YES", "NO"]},
        initial="YES",
    )
    reason = forms.CharField(
        label="Reason (optional)",
        widget=forms.Textarea(attrs={"rows": "3", "class": "form-field w-full"}),
        required=False,
    )


class _PermissionMultipleChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        return obj.name


class ManageAccessForm(forms.Form):
    """Direct grant/revoke of a member's groups and custom permissions
    (the admin-side counterpart to the request/approve flow)."""

    class Keys:
        GROUPS = "groups"
        PERMISSIONS = "permissions"

    groups = forms.ModelMultipleChoiceField(
        queryset=Group.objects.order_by("name"),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Groups",
    )
    permissions = _PermissionMultipleChoiceField(
        queryset=Permission.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Directly-granted permissions",
        help_text="Permissions the member holds individually, on top of whatever their groups grant.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields[self.Keys.PERMISSIONS].queryset = permissions.getRequestablePermissions()


class GroupForm(forms.Form):
    """Create/edit a group on the front-end Manage Groups pages.

    The list page renders only the name field (create); the detail page
    renders all three. Like ManageAccessForm, the checkboxes are rendered
    manually in the template - this form just parses them back."""

    class Keys:
        NAME = "name"
        PERMISSIONS = "permissions"
        ADD_MEMBERS = "addMembers"
        REMOVE_MEMBERS = "removeMembers"

    name = forms.CharField(
        max_length=150,
        label="Group name",
        widget=forms.TextInput(attrs={"class": "form-field"}),
    )
    permissions = _PermissionMultipleChoiceField(
        queryset=Permission.objects.none(),
        required=False,
        label="Permissions this group grants",
    )
    # Membership is submitted as deltas, not the full set - the page only ever
    # names the members it's changing, so a stale tab can't wipe a roster and
    # the form scales past orgs too big to render as checkboxes.
    addMembers = forms.ModelMultipleChoiceField(
        queryset=User.objects.none(),
        required=False,
    )
    removeMembers = forms.ModelMultipleChoiceField(
        queryset=User.objects.none(),
        required=False,
    )

    def __init__(self, *args, group: Group | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self._group = group
        self.fields[self.Keys.PERMISSIONS].queryset = permissions.getRequestablePermissions()
        activeUsers = User.objects.filter(is_active=True).order_by("username")
        self.fields[self.Keys.ADD_MEMBERS].queryset = activeUsers
        self.fields[self.Keys.REMOVE_MEMBERS].queryset = activeUsers

    def clean_name(self):
        name = self.cleaned_data[self.Keys.NAME].strip()
        existing = Group.objects.filter(name__iexact=name)
        if self._group is not None:
            existing = existing.exclude(id=self._group.id)
        if existing.exists():
            raise ValidationError("A group with that name already exists.")
        return name

    def clean(self):
        cleaned = super().clean()
        adds = set(cleaned.get(self.Keys.ADD_MEMBERS) or [])
        removes = set(cleaned.get(self.Keys.REMOVE_MEMBERS) or [])
        if adds & removes:
            raise ValidationError("A member can't be both added and removed in the same save.")
        return cleaned


class EventOwnerForm(forms.Form):
    """Create/edit an event owner on the front-end Manage Event Owners pages.

    Like GroupForm, authorizer membership is submitted as deltas
    (addAuthorizers / removeAuthorizers hidden inputs staged by the page's
    typeahead JS), so a stale tab can't wipe a roster. Pass ``owner`` for edit
    mode; create mode leaves it None."""

    class Keys:
        NAME = "ownerName"
        EXPIRATION = "ownerExpiration"
        IS_PERMANENT = "ownerIsPermanent"
        ADD_AUTHORIZERS = "addAuthorizers"
        REMOVE_AUTHORIZERS = "removeAuthorizers"

    ownerName = forms.CharField(
        max_length=100,
        label="Owner name",
        widget=forms.TextInput(attrs={"class": "form-field"}),
    )
    # Same datetime-local widget contract as NewEventForm.startTime above.
    ownerExpiration = forms.DateTimeField(
        label="Expires on (Central Time)",
        required=False,
        widget=forms.DateTimeInput(
            attrs={"class": "form-field w-full", "type": "datetime-local", "step": "60"},
            format="%Y-%m-%dT%H:%M",
        ),
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"],
        help_text="Ignored while Permanent is on. To deactivate an owner, set a date in the past.",
    )
    ownerIsPermanent = forms.BooleanField(
        label="Permanent (never expires)",
        required=False,
        widget=forms.CheckboxInput(),
    )
    addAuthorizers = forms.ModelMultipleChoiceField(
        queryset=User.objects.none(),
        required=False,
    )
    removeAuthorizers = forms.ModelMultipleChoiceField(
        queryset=User.objects.none(),
        required=False,
    )

    def __init__(self, *args, owner: EventOwners | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self._owner = owner
        activeUsers = User.objects.filter(is_active=True).order_by("username")
        self.fields[self.Keys.ADD_AUTHORIZERS].queryset = activeUsers
        self.fields[self.Keys.REMOVE_AUTHORIZERS].queryset = activeUsers

    def clean_ownerName(self):
        name = self.cleaned_data[self.Keys.NAME].strip()
        existing = EventOwners.objects.filter(name__iexact=name)
        if self._owner is not None:
            existing = existing.exclude(id=self._owner.id)
        if existing.exists():
            raise ValidationError("An event owner with that name already exists.")
        return name

    def clean(self):
        cleaned = super().clean()
        adds = set(cleaned.get(self.Keys.ADD_AUTHORIZERS) or [])
        removes = set(cleaned.get(self.Keys.REMOVE_AUTHORIZERS) or [])
        if adds & removes:
            raise ValidationError("An authorizer can't be both added and removed in the same save.")

        isPermanent = cleaned.get(self.Keys.IS_PERMANENT, False)
        expiration = cleaned.get(self.Keys.EXPIRATION)
        if expiration is not None:
            # The datetime-local input is naive Central Time, but under
            # USE_TZ Django hands it to us tagged as the current (UTC)
            # timezone - strip that and localize properly, exactly like
            # NewEventForm.convertToEventInfo does for start/end.
            chapterTimezone = pytz.timezone(CHAPTER_TIMEZONE)
            if expiration.tzinfo is not None and expiration.tzinfo.utcoffset(expiration) is not None:
                expiration = expiration.replace(tzinfo=None)
            cleaned[self.Keys.EXPIRATION] = chapterTimezone.localize(expiration).astimezone(pytz.utc)
        elif isPermanent:
            if self._owner is not None:
                # Edit mode: keep whatever expiration is already stored.
                cleaned[self.Keys.EXPIRATION] = self._owner.expiration
            else:
                # Sentinel: only valid alongside isPermanent=True. isActive()
                # short-circuits on isPermanent so the value is never read,
                # but it must never be written without the flag - a
                # non-permanent owner with this expiration would read as
                # active until 2099.
                cleaned[self.Keys.EXPIRATION] = datetime.datetime(2099, 12, 31, 23, 59, tzinfo=datetime.UTC)
        else:
            self.add_error(self.Keys.EXPIRATION, "Set an expiration date or mark the owner as permanent.")
        return cleaned


# --- Link Tree management forms (maintainers only) -------------------------
#
# All three are plain forms.Form subclasses (the established convention in this
# module) with the widget class declared on each field. Form-level validation is
# the sole, authoritative guard: the views assign cleaned values to the model
# instance field-by-field and call .save() - they never call the model's
# full_clean()/clean(), so the uniqueness and one-target checks below are the
# only enforcement points (mirroring GroupForm.clean_name).


class LinkTreeSettingsForm(forms.Form):
    """Create/edit a link tree's settings. owner is deliberately not exposed
    (reserved for future per-owner scoping); the view leaves it untouched."""

    class Keys:
        SLUG = "slug"
        TITLE = "title"
        DESCRIPTION = "description"
        VISIBILITY = "visibility"
        IS_ACTIVE = "isActive"

    slug = forms.SlugField(
        label="Slug",
        help_text="Used in the public URL, e.g. 'links' -> /t/links/. Lowercase, no spaces.",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
    )
    title = forms.CharField(
        label="Title",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
    )
    description = forms.CharField(
        label="Description",
        required=False,
        help_text="Optional blurb shown under the title on the public page.",
        widget=forms.Textarea(attrs={"rows": "4", "class": "form-field w-full"}),
    )
    visibility = forms.TypedChoiceField(
        label="Visibility",
        choices=LinkTree.VISIBILITY_CHOICES,
        coerce=int,
        empty_value=LinkTree.Visibility.PUBLIC,
        widget=forms.Select(attrs={"class": "form-field w-full"}),
    )
    isActive = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Uncheck to take the whole tree offline (returns 404).",
        widget=forms.CheckboxInput(),
    )

    def __init__(self, *args, tree=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._tree = tree

    def clean_slug(self):
        slug = self.cleaned_data[self.Keys.SLUG].strip()
        existing = LinkTree.objects.filter(slug=slug)
        if self._tree is not None:
            existing = existing.exclude(pk=self._tree.pk)
        if existing.exists():
            raise ValidationError("A link tree with that slug already exists.")
        return slug


class LinkTreeItemForm(forms.Form):
    """Add/edit a single link tree item. The view never writes the resolve cache
    (resolvedUrl/resolvedLabel/resolvedAt) - wiki resolution is out-of-band, so
    those fields are not exposed here. visibleFrom/visibleUntil round-trip as
    UTC: the naive datetime-local value is read back as UTC, and stored UTC
    values are rendered without localization."""

    class Keys:
        KIND = "kind"
        ORDER = "order"
        ICON = "icon"
        LABEL = "label"
        SUBTITLE = "subtitle"
        URL = "url"
        IS_ACTIVE = "isActive"
        VISIBLE_FROM = "visibleFrom"
        VISIBLE_UNTIL = "visibleUntil"
        WIKI_MODE = "wikiMode"
        WIKI_QUERY = "wikiQuery"
        WIKI_COLLECTION_ID = "wikiCollectionId"
        PINNED_WIKI_DOC_ID = "pinnedWikiDocId"

    kind = forms.TypedChoiceField(
        label="Kind",
        choices=LinkTreeItem.KIND_CHOICES,
        coerce=int,
        empty_value=LinkTreeItem.Kind.MANUAL,
        help_text="Manual link (you type the URL), wiki link (auto-pulled from Outline), "
        "or a section header (a non-clickable heading that groups the items below it).",
        widget=forms.Select(attrs={"class": "form-field w-full"}),
    )
    order = forms.IntegerField(
        label="Order",
        min_value=0,
        help_text="Lower numbers appear first.",
        widget=forms.NumberInput(attrs={"class": "form-field w-full"}),
    )
    icon = forms.CharField(
        label="Icon",
        required=False,
        help_text="Optional emoji shown before the label, e.g. a calendar or ballot box.",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
    )
    label = forms.CharField(
        label="Label",
        required=False,
        help_text="Button text - or the heading text for a section header. For wiki "
        "links, leave blank to use the document's own title.",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
    )
    subtitle = forms.CharField(
        label="Subtitle",
        required=False,
        help_text="Optional smaller line shown under the label.",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
    )
    url = forms.URLField(
        label="URL",
        required=False,
        help_text="Destination URL. Used for manual links (ignored for wiki links and headers).",
        widget=forms.URLInput(attrs={"class": "form-field w-full"}),
    )
    isActive = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Uncheck to hide this item from the page without deleting it.",
        widget=forms.CheckboxInput(),
    )
    # type="datetime-local" gives the native browser picker; its value format is
    # fixed as YYYY-MM-DDTHH:MM. The value is treated as UTC (see clean_* below).
    visibleFrom = forms.DateTimeField(
        label="Visible from (UTC)",
        required=False,
        help_text="Optional: don't show the item before this time (UTC).",
        widget=forms.DateTimeInput(
            attrs={"type": "datetime-local", "class": "form-field w-full"},
            format="%Y-%m-%dT%H:%M",
        ),
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"],
    )
    visibleUntil = forms.DateTimeField(
        label="Visible until (UTC)",
        required=False,
        help_text="Optional: stop showing the item after this time (UTC).",
        widget=forms.DateTimeInput(
            attrs={"type": "datetime-local", "class": "form-field w-full"},
            format="%Y-%m-%dT%H:%M",
        ),
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"],
    )
    wikiMode = forms.TypedChoiceField(
        label="Wiki mode",
        choices=LinkTreeItem.WIKI_MODE_CHOICES,
        coerce=int,
        empty_value=LinkTreeItem.WikiMode.LATEST_MATCH,
        required=False,
        help_text="For wiki links: surface the newest document matching the query, "
        "or always link one specific pinned document.",
        widget=forms.Select(attrs={"class": "form-field w-full"}),
    )
    wikiQuery = forms.CharField(
        label="Wiki query",
        required=False,
        help_text="For 'latest matching': title text to search, e.g. 'GBM Agenda'.",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
    )
    wikiCollectionId = forms.CharField(
        label="Wiki collection id",
        required=False,
        help_text="Optional Outline collection id to scope the search.",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
    )
    pinnedWikiDocId = forms.CharField(
        label="Pinned wiki document id",
        required=False,
        help_text="For 'pinned': the Outline document id.",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
    )

    def clean_visibleFrom(self):
        return self._asUtc(self.cleaned_data.get(self.Keys.VISIBLE_FROM))

    def clean_visibleUntil(self):
        return self._asUtc(self.cleaned_data.get(self.Keys.VISIBLE_UNTIL))

    @staticmethod
    def _asUtc(value):
        """Treat the naive datetime-local value as UTC so the stored value is an
        aware UTC datetime (the model documents these fields as UTC-in-DB)."""
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=datetime.timezone.utc)
        return value.astimezone(datetime.timezone.utc)

    def clean(self):
        cleaned = super().clean()
        kind = cleaned.get(self.Keys.KIND)
        isManualKind = kind == LinkTreeItem.Kind.MANUAL
        isWikiKind = kind == LinkTreeItem.Kind.WIKI
        isSectionHeaderKind = kind == LinkTreeItem.Kind.SECTION_HEADER

        # Clear cross-kind fields that don't apply, so a kind switch never leaves
        # stale data behind (hidden rows still POST their values).
        if isWikiKind or isSectionHeaderKind:
            cleaned[self.Keys.URL] = ""
        if isManualKind or isSectionHeaderKind:
            cleaned[self.Keys.WIKI_QUERY] = ""
            cleaned[self.Keys.WIKI_COLLECTION_ID] = ""
            cleaned[self.Keys.PINNED_WIKI_DOC_ID] = ""

        # Per-kind required fields.
        if isManualKind and not cleaned.get(self.Keys.URL):
            raise ValidationError("A manual link needs a destination URL.")
        if isWikiKind:
            wikiMode = cleaned.get(self.Keys.WIKI_MODE)
            if wikiMode == LinkTreeItem.WikiMode.PINNED:
                if not cleaned.get(self.Keys.PINNED_WIKI_DOC_ID):
                    raise ValidationError("A pinned wiki link needs a pinned document id.")
            elif not cleaned.get(self.Keys.WIKI_QUERY):
                raise ValidationError("A latest-matching wiki link needs a wiki query.")
        if isSectionHeaderKind and not cleaned.get(self.Keys.LABEL):
            raise ValidationError("A section header needs a label.")

        return cleaned


class QRCodeForm(forms.Form):
    """Create/edit a QR code. Field names mirror the model columns directly, so
    no Keys class is needed. Exactly-one-target is re-implemented here on the
    cleaned data (the model's clean() never runs via the UI save path)."""

    code = forms.SlugField(
        label="Code",
        help_text="Short token in the QR URL, e.g. 'spring-tabling' -> /qr/spring-tabling/.",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
    )
    label = forms.CharField(
        label="Label",
        help_text="Human label, e.g. 'Spring 2026 tabling flyer'.",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
    )
    campaign = forms.CharField(
        label="Campaign",
        required=False,
        help_text="Optional medium/source tag to break down scans, e.g. 'flyer' or 'table-tent'.",
        widget=forms.TextInput(attrs={"class": "form-field w-full"}),
    )
    tree = forms.ModelChoiceField(
        label="Target: link tree",
        required=False,
        queryset=LinkTree.objects.order_by("title"),
        widget=forms.Select(attrs={"class": "form-field w-full"}),
    )
    item = forms.ModelChoiceField(
        label="Target: link tree item",
        required=False,
        queryset=LinkTreeItem.objects.select_related("tree").order_by("tree__title", "order"),
        widget=forms.Select(attrs={"class": "form-field w-full"}),
    )
    rawUrl = forms.URLField(
        label="Target: raw URL",
        required=False,
        help_text="Target an arbitrary URL instead of a tree/item.",
        widget=forms.URLInput(attrs={"class": "form-field w-full"}),
    )
    isActive = forms.BooleanField(
        label="Active",
        required=False,
        widget=forms.CheckboxInput(),
    )

    def __init__(self, *args, qr=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._qr = qr

    def clean_code(self):
        code = self.cleaned_data["code"].strip()
        existing = QRCode.objects.filter(code=code)
        if self._qr is not None:
            existing = existing.exclude(pk=self._qr.pk)
        if existing.exists():
            raise ValidationError("A QR code with that code already exists.")
        return code

    def clean(self):
        cleaned = super().clean()
        targets = [
            bool(cleaned.get("tree")),
            bool(cleaned.get("item")),
            bool(cleaned.get("rawUrl")),
        ]
        chosen = sum(1 for target in targets if target)
        if chosen != 1:
            raise ValidationError(
                "A QR code must point at exactly one target: a link tree, a link tree item, or a raw URL."
            )
        return cleaned