import datetime
import google.auth
import google.auth.transport
import google.auth.transport.requests
import google.oauth2.service_account
import googleapiclient.discovery
import googleapiclient.errors
import logging
import dataclasses
import typing
import pytz
import os

from ..timezones import DateTimeWithAcceptedTimeZone

logger = logging.getLogger(__name__)


class Constants:
    SCOPES = ["https://www.googleapis.com/auth/calendar"]
    CALENDAR_SEVRVICE = "calendar"
    CALENDAR_SERVICE_VERSION = "v3"

    class EventKeys:
        DESCRIPTION = "description"
        TITLE = "summary"
        LOCATION = "location"
        START = "start"
        END = "end"
        LINK = "htmlLink"
        ID = "id"

        class Date:
            TIME = "dateTime"
            TIMEZONE = "timeZone"


@dataclasses.dataclass
class Event:
    title: str
    start: DateTimeWithAcceptedTimeZone
    end: DateTimeWithAcceptedTimeZone  # Technically end is optional but we will require all events have a specific end
    description: str
    location: str | None
    link: typing.Optional[
        str
    ] = None  # Not writeable so we don't need to serialize to the API just from
    # Same deal as link - read back from the API, never sent. Needed to update or
    # delete the event later; the htmlLink alone can only be parsed back into an
    # id with some effort (see tools/remoteIds.py) so capture it properly here.
    id: typing.Optional[str] = None

    @staticmethod
    def convertDatetimeToDict(date: DateTimeWithAcceptedTimeZone) -> dict:
        return {
            Constants.EventKeys.Date.TIME: date.wallIso(),
            Constants.EventKeys.Date.TIMEZONE: date.zoneName,
        }

    @staticmethod
    def convertDictToDatetime(d: dict) -> DateTimeWithAcceptedTimeZone:
        time = datetime.datetime.fromisoformat(d[Constants.EventKeys.Date.TIME])
        if Constants.EventKeys.Date.TIMEZONE in d:
            timezone = d[Constants.EventKeys.Date.TIMEZONE]
        else:
            # If no timezone given assume UTC
            timezone = "UTC"
        return DateTimeWithAcceptedTimeZone.fromLocalized(localizedDateTime=time, zoneName=timezone)

    @staticmethod
    def fromApiDict(d: dict):
        title = d[Constants.EventKeys.TITLE]
        description = ""
        if Constants.EventKeys.DESCRIPTION in d:
            description = d[Constants.EventKeys.DESCRIPTION]
        start = Event.convertDictToDatetime(d[Constants.EventKeys.START])
        end = Event.convertDictToDatetime(d[Constants.EventKeys.END])
        location = None
        if Constants.EventKeys.LOCATION in d:
            location = d[Constants.EventKeys.LOCATION]
        link = None
        if Constants.EventKeys.LINK in d:
            link = d[Constants.EventKeys.LINK]
        id = None
        if Constants.EventKeys.ID in d:
            id = d[Constants.EventKeys.ID]
        return Event(title, start, end, description, location, link, id)

    def toApiDict(self) -> dict:
        d = {
            Constants.EventKeys.DESCRIPTION: self.description,
            Constants.EventKeys.TITLE: self.title,
            Constants.EventKeys.START: Event.convertDatetimeToDict(self.start),
            Constants.EventKeys.END: Event.convertDatetimeToDict(self.end),
        }
        if self.location is not None:
            d[Constants.EventKeys.LOCATION] = self.location
        return d


class _Unset:
    """Sentinel meaning "caller did not mention this field" in updateEvent.

    ``None`` cannot serve double duty here: ``description`` and ``location``
    are both legitimately cleared to ``None``/empty by a caller who removed
    an event's location or wiped its notes. If ``None`` meant "leave this
    alone", there would be no way to express "clear it" - and a caller
    passing this method's *current* stored value back in (the obvious naive
    approach) would then be indistinguishable from a caller who never
    mentioned the field at all. That collapse is exactly the blind full-object
    overwrite this method exists to prevent (CLAUDE.md §4.5).
    """

    def __repr__(self) -> str:
        return "UNSET"


# Module-level singleton, exported so EventAutomationDriver (or tests) can
# call updateEvent without conjuring their own placeholder.
UNSET = _Unset()


@dataclasses.dataclass
class GoogleCalendarConfig:
    serviceKeyPath: str
    calendarId: str
    delegateAccount: str


# https://github.com/googleapis/google-api-python-client/blob/main/docs/start.md
# https://googleapis.github.io/google-api-python-client/docs/dyn/calendar_v3.html
# Delegation Auth- https://developers.google.com/identity/protocols/oauth2/service-account#delegatingauthority
# For auth:
# 1. Create Project Here: https://console.cloud.google.com/apis/
# 2. Enable calendar API
# 3. Create Service Account
# 4. Enable Delegation Wide Authority to Service Account in Admin Console
# 5. Choose an account it can delegate that has access to calendar
class GoogleCalendarAPI:
    def __init__(self, config: GoogleCalendarConfig):
        logger.info("GoogleCalendarAPI: Logging in with provided credential file %s", config.serviceKeyPath)
        if not os.path.exists(config.serviceKeyPath):
            logger.error(
                "GoogleCalendarAPI: Service Key path does not exist %s",
                config.serviceKeyPath,
            )
            raise Exception(
                f"GoogleCalendarAPI: Service Key path does not exist {config.serviceKeyPath}"
            )
        self.config = config
        self.serviceAccountCreds = (
            google.oauth2.service_account.Credentials.from_service_account_file(
                self.config.serviceKeyPath, scopes=Constants.SCOPES
            )
        )
        self.delegatedCreds = self.serviceAccountCreds.with_subject(
            self.config.delegateAccount
        )
        self.delegatedCreds.refresh(google.auth.transport.requests.Request())
        # Unclear from docs if we need to refresh these
        # if not self.delegatedCreds or not self.delegatedCreds.valid:
        #     logger.error("GoogleCalendarAPI: Could not create credentials")
        #     raise Exception("GoogleCalendarAPI: Could not create credentials")

    # https://googleapis.github.io/google-api-python-client/docs/dyn/calendar_v3.events.html#list
    def findConflicts(
        self, start: DateTimeWithAcceptedTimeZone, duration: datetime.timedelta
    ) -> list[Event]:
        # Require timezone aware objects

        # Give 15 min runway between events
        # Construct end before start since end references start and the names are overloaded
        end = DateTimeWithAcceptedTimeZone(wallTime=start.wallTime+duration+datetime.timedelta(minutes=15), zoneName=start.zoneName)
        start = DateTimeWithAcceptedTimeZone(wallTime=start.wallTime-datetime.timedelta(minutes=15), zoneName=start.zoneName)
        logger.info(
            "GoogleCalendarAPI: Looking for conflicts from %s to %s",
            str(start),
            str(end),
        )
        with googleapiclient.discovery.build(
            Constants.CALENDAR_SEVRVICE,
            Constants.CALENDAR_SERVICE_VERSION,
            credentials=self.delegatedCreds,
        ) as service:
            result = []
            pageToken = None
            while True:
                # It isn't clear from the docs how the timezones work here
                # It says the timeMin and timeMax need timezone offsets in their strings
                # It thens says the timezone argument is used for the response
                # I'm reading this as the timezones don't matter for what we send in as long as it is defined
                # Then it will return localized times
                # So I'm going to send in UTC since isoformat for localized times is janky, but request the return time to be whatever timezone was passed in
                response = (
                    service.events()
                    .list(
                        calendarId=self.config.calendarId,
                        timeMin=start.utc().isoformat(),
                        timeMax=end.utc().isoformat(),
                        timeZone=start.zoneName,
                        pageToken=pageToken,
                    )
                    .execute()
                )
                for event in response["items"]:
                    result.append(Event.fromApiDict(event))
                pageToken = response.get("nextPageToken")
                if not pageToken:
                    break
            return result

    # https://googleapis.github.io/google-api-python-client/docs/dyn/calendar_v3.events.html#insert
    # Returns (eventId, htmlLink). The id used to be dropped on the floor here,
    # which is why published events could not be updated or deleted afterwards.
    def createEvent(self, event: Event) -> typing.Tuple[str | None, str | None]:
        logger.info(
            "GoogleCalendarAPI: Adding Event %s starting at %s",
            event.title,
            str(event.start),
        )
        with googleapiclient.discovery.build(
            Constants.CALENDAR_SEVRVICE,
            Constants.CALENDAR_SERVICE_VERSION,
            credentials=self.delegatedCreds,
        ) as service:
            body = event.toApiDict()
            response = (
                service.events()
                .insert(calendarId=self.config.calendarId, body=body)
                .execute()
            )
            created = Event.fromApiDict(response)
            return (created.id, created.link)

    # https://googleapis.github.io/google-api-python-client/docs/dyn/calendar_v3.events.html#patch
    def updateEvent(
        self,
        eventId: str,
        title=UNSET,
        start=UNSET,
        end=UNSET,
        description=UNSET,
        location=UNSET,
    ) -> None:
        """PATCH only the fields the caller actually passed.

        Deliberately does NOT build off `Event.toApiDict()` - that method
        exists to build a full create body, and reusing it here would mean
        every call sends every field, silently reverting whatever an
        organiser changed directly in Google Calendar since Echo last wrote
        this event (CLAUDE.md §4.5, "the naive implementation walks straight
        into it"). `Event.convertDatetimeToDict` is reused instead - that is
        the one piece of the create serialisation that is actually about
        formatting a single field, not the whole object.

        Every parameter defaults to the module `UNSET` sentinel, not `None`:
        `description`/`location` are legitimately cleared to `None`, so
        `None` has to mean "clear it" and something else has to mean "didn't
        mention it". Passing `None` for `description` or `location` is
        therefore sent to Google as an explicit JSON `null`, which Calendar's
        patch semantics treat as "unset this field" - distinct from omitting
        the key entirely, which leaves the stored value untouched.

        `start`/`end`, when supplied, must be `DateTimeWithAcceptedTimeZone` -
        this is what turns a naive `datetime.datetime` into a hard rejection
        instead of a silent, wrong-zone write.
        """
        body = {}
        if title is not UNSET:
            body[Constants.EventKeys.TITLE] = title
        if start is not UNSET:
            if not isinstance(start, DateTimeWithAcceptedTimeZone):
                raise TypeError(
                    "GoogleCalendarAPI.updateEvent: start must be a "
                    "DateTimeWithAcceptedTimeZone, not a naive/raw datetime "
                    f"(got {type(start).__name__})"
                )
            body[Constants.EventKeys.START] = Event.convertDatetimeToDict(start)
        if end is not UNSET:
            if not isinstance(end, DateTimeWithAcceptedTimeZone):
                raise TypeError(
                    "GoogleCalendarAPI.updateEvent: end must be a "
                    "DateTimeWithAcceptedTimeZone, not a naive/raw datetime "
                    f"(got {type(end).__name__})"
                )
            body[Constants.EventKeys.END] = Event.convertDatetimeToDict(end)
        if description is not UNSET:
            body[Constants.EventKeys.DESCRIPTION] = description
        if location is not UNSET:
            body[Constants.EventKeys.LOCATION] = location

        if not body:
            logger.info(
                "GoogleCalendarAPI: updateEvent %s called with no changed fields, skipping request",
                eventId,
            )
            return

        logger.info(
            "GoogleCalendarAPI: Patching event %s, changed fields %s",
            eventId,
            list(body.keys()),
        )
        with googleapiclient.discovery.build(
            Constants.CALENDAR_SEVRVICE,
            Constants.CALENDAR_SERVICE_VERSION,
            credentials=self.delegatedCreds,
        ) as service:
            service.events().patch(
                calendarId=self.config.calendarId, eventId=eventId, body=body
            ).execute()

    # https://googleapis.github.io/google-api-python-client/docs/dyn/calendar_v3.events.html#delete
    def deleteEvent(self, eventId: str) -> None:
        """Delete a Google Calendar event by id.

        Treats "already gone" as success rather than an error: Google returns
        410 Gone for an event that's been deleted before (and some client
        versions surface a plain 404 instead), and if someone already removed
        this event directly in gCal, the caller's goal - "this event should
        not exist on the calendar" - is already true. Any other HttpError
        (permission, bad id shape, etc.) still propagates; this only narrows
        the one case that is safe to treat as a no-op.
        """
        logger.info("GoogleCalendarAPI: Deleting event %s", eventId)
        with googleapiclient.discovery.build(
            Constants.CALENDAR_SEVRVICE,
            Constants.CALENDAR_SERVICE_VERSION,
            credentials=self.delegatedCreds,
        ) as service:
            try:
                service.events().delete(
                    calendarId=self.config.calendarId, eventId=eventId
                ).execute()
            except googleapiclient.errors.HttpError as e:
                if e.resp.status in (404, 410):
                    logger.info(
                        "GoogleCalendarAPI: Event %s already gone (status %s), "
                        "treating delete as successful",
                        eventId,
                        e.resp.status,
                    )
                    return
                raise

    # def getCalendars(self):
    #     with googleapiclient.discovery.build(Constants.CALENDAR_SEVRVICE, Constants.CALENDAR_SERVICE_VERSION, credentials=self.delegatedCreds) as service:
    #         result = []
    #         page_token = None
    #         while True:
    #             calendar_list = service.calendarList().list(pageToken=page_token).execute()
    #             for calendar_list_entry in calendar_list['items']:
    #                 result.append(calendar_list_entry)
    #             page_token = calendar_list.get('nextPageToken')
    #             if not page_token:
    #                 break
    #         return result
