"""
Defines the forms for creating and approving events
"""
import datetime
import typing
import logging

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.utils.translation import gettext_lazy as _
from django.utils.safestring import mark_safe

from tools.timezones import DateTimeWithAcceptedTimeZone, TZ_TO_AN_TZ
from tools.EventAutomation import EventAutomationDriver

from tools.models import EventOwners

logger = logging.getLogger(__name__)

class EventFormException(Exception):
    pass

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
        (val.value, val.toString()) for _, val in enumerate(EventAutomationDriver.EventTypes) 
    ]

class EventHosts:
    HOSTS = [
        (val.value, val.toString()) for _, val in enumerate(EventAutomationDriver.EventHosts) 
    ]
# The chapter's timezone. Owner expirations are entered and displayed in this
# zone (the DB stores UTC, per the localize-at-the-edges discipline).
CHAPTER_TIMEZONE = "America/Chicago"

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


class StaticTextWidget(forms.Widget):
    def render(self, name, value, attrs=None, renderer=None):
        value = value if value is not None else ""
        return mark_safe(f'<span class="static-form-text form-field w-full" name="{name}">{value}</span>') # pylint: disable=mark-safe-interpolation

class NewEventForm(forms.Form):
    class Keys:
        TITLE = "title"
        DESCRIPTION = "description"
        EVENT_TYPE = "eventType"
        HOST = "host"
        # START_DATE = "startDate"
        START_TIME = "startTime"
        # END_DATE = "endDate"
        END_TIME = "endTime"
        TIMEZONE = "timezone"
        INSTRUCTIONS = "instructions"
        LOCATION_NAME = "locationName"
        ADDRESS = "address"
        CITY = "city"
        STATE = "state"
        COUNTRY = "country"
        ZIP_CODE = "zipcode"
        OWNER = "owner"
        IMAGE_URL = "imageUrl"
        IGNORE_RESOLVEABLE_CONFLICTS = "ignoreResolveableConflics"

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
    host = forms.TypedChoiceField(
        label="Event Backend",
        widget=forms.Select(attrs={"class": "form-field w-full"}),
        choices=EventHosts.HOSTS,
        coerce=int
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
        coerce=int
    )
    timezoneWarning = forms.CharField(
        initial="""
        When creating an In Person event, Action Network will deduce the timezone by the physical location you enter. 
        So you will need to make sure the timezone field matches the physical location or else the calendar won't be correct. 
        If you are doing an in person event where the location is secret and will be sent by email to RSVPs, you can put '-' in the Location name and address and then fill out the city and zip code.
        """,
        widget=StaticTextWidget(),
        required=False,
        label="Time Zone Warning"
    )
    timezone = forms.ChoiceField(
        widget=forms.Select(attrs={"class": "form-field w-full"}),
        choices={timezone: timezone for timezone in TZ_TO_AN_TZ},
        initial="America/Chicago",
    )
    # type="datetime-local" gives the native browser date/time picker; its
    # value format is fixed as YYYY-MM-DDTHH:MM, hence the explicit
    # widget format + input_formats.
    startTime = forms.DateTimeField(
        label="Start time",
        widget=forms.DateTimeInput(
            attrs={"class": "form-field w-full", "type": "datetime-local", "step": "60"},
            format="%Y-%m-%dT%H:%M",
        ),
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"],
    )
    endTime = forms.DateTimeField(
        label="End time",
        widget=forms.DateTimeInput(
            attrs={"class": "form-field w-full", "type": "datetime-local", "step": "60"},
            format="%Y-%m-%dT%H:%M",
        ),
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"],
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
    imageUrl = forms.CharField(
        label="Image URL", 
        widget=forms.TextInput(attrs={"class": "form-field w-full"}), 
        required=False,
        empty_value=""
    )
    ignoreResolveableConflics = forms.BooleanField(
        label="Publish even if the calendar is busy",
        help_text="Normally we stop if another event already overlaps this time on Google Calendar. "
        "Check this to publish anyway. (A Zoom conflict can never be overridden - there has to be a free Zoom account.)",
        widget=forms.CheckboxInput(),
        required=False,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        ownersField : typing.Any = self.fields[NewEventForm.Keys.OWNER]
        if isinstance(ownersField, forms.ModelChoiceField):
            ownersField.queryset = _activeOwnerQueryset()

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
        timezoneStr = formData[NewEventForm.Keys.TIMEZONE]
        start: datetime.datetime = formData[NewEventForm.Keys.START_TIME]
        end: datetime.datetime = formData[NewEventForm.Keys.END_TIME]
        # The start and end dates in the form appear to assume UTC time zone
        # We need to force localize to the input timezone
        # BTW I hate timezones
        if start.tzinfo is not None:
            start = start.replace(tzinfo=None)
        if end.tzinfo is not None:
            end = end.replace(tzinfo=None)
        host = EventAutomationDriver.EventHosts(formData[NewEventForm.Keys.HOST])
        eventType = formData[NewEventForm.Keys.EVENT_TYPE]
        if host == EventAutomationDriver.EventHosts.AN:
            eventInfo = EventAutomationDriver.ANEventInfo(
                eventHost=host,
                title=formData[NewEventForm.Keys.TITLE],
                start=DateTimeWithAcceptedTimeZone(wallTime=start, zoneName=timezoneStr),
                end=DateTimeWithAcceptedTimeZone(wallTime=end, zoneName=timezoneStr),
                locationName=formData[NewEventForm.Keys.LOCATION_NAME],
                streetAddress=formData[NewEventForm.Keys.ADDRESS],
                city=formData[NewEventForm.Keys.CITY],
                state=formData[NewEventForm.Keys.STATE],
                zip=formData[NewEventForm.Keys.ZIP_CODE],
                descriptionHTML=formData[NewEventForm.Keys.DESCRIPTION],
                instructions=formData[NewEventForm.Keys.INSTRUCTIONS],
                country=formData[NewEventForm.Keys.COUNTRY],
                eventType=eventType
            )
        elif host == EventAutomationDriver.EventHosts.ST:
            imageUrlRaw =  formData[NewEventForm.Keys.IMAGE_URL]
            imageUrl = imageUrlRaw if imageUrlRaw is not None and imageUrlRaw != "" else None
            eventInfo = EventAutomationDriver.STEventInfo(
                eventHost=host,
                title=formData[NewEventForm.Keys.TITLE],
                start=DateTimeWithAcceptedTimeZone(wallTime=start, zoneName=timezoneStr),
                end=DateTimeWithAcceptedTimeZone(wallTime=end, zoneName=timezoneStr),
                locationName=formData[NewEventForm.Keys.LOCATION_NAME],
                streetAddress=formData[NewEventForm.Keys.ADDRESS],
                city=formData[NewEventForm.Keys.CITY],
                state=formData[NewEventForm.Keys.STATE],
                zip=formData[NewEventForm.Keys.ZIP_CODE],
                descriptionHTML=formData[NewEventForm.Keys.DESCRIPTION],
                country=formData[NewEventForm.Keys.COUNTRY],
                eventType=eventType,
                imageURL=imageUrl
            )
        else:
            logger.error("Unknown host was sent to form %s", str(host))
            raise EventFormException(f"Unkown host was sent to form {host}")
        return eventInfo
    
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
