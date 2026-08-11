import datetime
import logging
import pytz
import typing
import dataclasses
import traceback

from . import ActionNetworkAutomation
from . import GoogleCalendarAPI
from . import ZoomAPI

from ..timezones import DateTimeWithAcceptedTimeZone

logger = logging.getLogger(__name__)


@dataclasses.dataclass
class Conflict:
    class ConflictType:
        ZOOM = 0
        GCAL = 1

    type: int
    title: str
    start: DateTimeWithAcceptedTimeZone
    end: DateTimeWithAcceptedTimeZone
    zoomUser: str | None


@dataclasses.dataclass
class Result:
    class ResultType:
        PUBLISHED = 0
        UNRESOLVEABLE_CONFLICT = 1  # A conflict that can't be ignored, aka a zoom conflict
        CONFLICT = 2  # A conflict that could be ignored if needed, like a gCal
        NO_CONFLICTS = 3 # For when we are only checking if there are conflicts
        UNEXPECTED = 4

    type: int
    # Results if valid, if UNKOWN occurs, some of these results may be filled and the caller should check
    anManageLink: str | None = None
    anShareLink: str | None = None
    gCalLink: str | None = None
    zoomLink: str | None = None
    zoomAccount: str | None = None
    # Stable remote ids, as opposed to the human-facing links above. Needed by
    # any later update or cancel; see PostedEvents for why links alone are not
    # enough. AN has no equivalent - the Selenium path never sees an id, and the
    # manage link is the handle an edit uses instead.
    zoomMeetingId: str | None = None
    gCalEventId: str | None = None

    # Results if there is a conflict
    conflicts: typing.List[Conflict] = dataclasses.field(default_factory=list)

    # Error for unexpected
    errorStr: str | None = None

    def valid(self) -> bool:
        return self.type == Result.ResultType.PUBLISHED


@dataclasses.dataclass
class EventInfo:
    title: str
    eventType : int
    start: DateTimeWithAcceptedTimeZone
    end: DateTimeWithAcceptedTimeZone

    locationName: str
    streetAddress: str
    city: str
    state: str
    zip: str

    description: str
    instructions: str = ""
    country: str = "US"

    zoomRequired: bool  = True

@dataclasses.dataclass
class Config:
    zoomConfig: ZoomAPI.ZoomConfig
    anConfig: ActionNetworkAutomation.ANAutomatorConfig
    gCalConfig: GoogleCalendarAPI.GoogleCalendarConfig
    # This should be used to force a publish after showing the user the potential conflicts
    ignoreResolveableConflicts: bool = False
    onlyCheckConflicts: bool = False


# Shouldn't throw an exception
def publishEvent(eventInfo: EventInfo, config: Config) -> Result:
    result = Result(type=-1)
    cleanUpOnError = []
    try:
        # Guards
        if eventInfo.end.utc() < eventInfo.start.utc():
            logger.error("EventPublisher: eventInfo.end must be after eventInfo.start")
            raise Exception(
                "EventPublisher: eventInfo.end must be after eventInfo.start"
            )

        zoomConflicts = []
        if eventInfo.zoomRequired:
            # Check for conflicts on Zoom
            zoomApi = ZoomAPI.ZoomAPI(config.zoomConfig)
            availablility = zoomApi.getAccountsAndAvailablilityForTime(
                eventInfo.start, eventInfo.end.utc() - eventInfo.start.utc()
            )
            zoomAccount = None
            
            for (account, conflicts) in availablility:
                if len(conflicts) == 0:
                    logger.info(
                        "EventPublisher: Found available zoom account %s", account.email
                    )
                    zoomAccount = account
                    break
                zoomConflicts.extend(
                    [
                        Conflict(
                            type=Conflict.ConflictType.ZOOM,
                            title=c.topic,
                            start=c.startTime,
                            end=DateTimeWithAcceptedTimeZone(wallTime=c.startTime.wallTime+c.duration, zoneName=c.startTime.zoneName),
                            zoomUser=account.email,
                        )
                        for c in conflicts
                    ]
                )

        # Check for conflicts on Google
        gCalAPI = GoogleCalendarAPI.GoogleCalendarAPI(config.gCalConfig)
        conflicts = gCalAPI.findConflicts(
            eventInfo.start, eventInfo.end.utc() - eventInfo.start.utc()
        )
        gCalConflicts = [
            Conflict(
                type=Conflict.ConflictType.GCAL,
                title=c.title,
                start=c.start,
                end=c.end,
                zoomUser=None,
            )
            for c in conflicts
        ]

        # A Zoom conflict is unresolveable
        if eventInfo.zoomRequired and zoomAccount is None:
            logger.error(
                "EventPublisher: Found unresolveable zoom conflicts or no zoom account %s ",
                str(zoomConflicts),
            )
            result.type = Result.ResultType.UNRESOLVEABLE_CONFLICT
            result.conflicts = zoomConflicts
            return result
        if len(gCalConflicts) > 0 and not config.ignoreResolveableConflicts:
            logger.error("EventPublisher: Found gCal conflicts %s ", str(gCalConflicts))
            result.type = Result.ResultType.CONFLICT
            result.conflicts = gCalConflicts
            return result
        
        if config.onlyCheckConflicts:
            logger.info("EventPublisher: Only looking for conflicts, returning no conflicts")
            result.type = Result.ResultType.NO_CONFLICTS
            return result

        # Schedule Zoom Meeting
        if eventInfo.zoomRequired:
            zoomLink, meetingId = zoomApi.createMeeting(
                title=eventInfo.title,
                start=eventInfo.start,
                duration=eventInfo.end.utc() - eventInfo.start.utc(),
                user=zoomAccount,
            )
            result.zoomLink = zoomLink
            result.zoomAccount = zoomAccount.email
            # createMeeting has always returned the id - it was used for the
            # cleanup closure below and then dropped, so nothing downstream could
            # ever update or delete the meeting. Carry it out on the Result.
            result.zoomMeetingId = str(meetingId)
            def zoomCleanup(zoomApi, id):
                def f():
                    logger.info("Cleaning up created zoom meeting")
                    zoomApi.deleteMeeting(id)
                return f
            cleanUpOnError.append(zoomCleanup(zoomApi=zoomApi, id=meetingId))
        # Schedule Action Network
        anEventConfirmInfo = ActionNetworkAutomation.ANAutomator.createEvent(
            eventInfo=ActionNetworkAutomation.EventInfo(
                title=eventInfo.title,
                startTime=eventInfo.start,
                endTime=eventInfo.end,
                locationName=eventInfo.locationName,
                address=eventInfo.streetAddress,
                city=eventInfo.city,
                state=eventInfo.state,
                zip=eventInfo.zip,
                description=eventInfo.description,
                country=eventInfo.country,
                insturctions=f"Zoom: {result.zoomLink} \n\n {eventInfo.instructions}" if eventInfo.zoomRequired else eventInfo.instructions,
                zoomLink= result.zoomLink if eventInfo.zoomRequired else None,
                anEventType=eventInfo.eventType
            ),
            config=config.anConfig,
        )
        result.anManageLink = anEventConfirmInfo.manageLink
        result.anShareLink = anEventConfirmInfo.directLink
        # Schedule Google Calendar
        gCalEventId, gCalLink = gCalAPI.createEvent(
            GoogleCalendarAPI.Event(
                title=eventInfo.title,
                start=eventInfo.start,
                end=eventInfo.end,
                description=f'RSVP: <a href="{anEventConfirmInfo.directLink}">{anEventConfirmInfo.directLink}</a> \n\n {eventInfo.description}',
                location=f"{eventInfo.streetAddress}, {eventInfo.city}, {eventInfo.state} {eventInfo.zip}",
            )
        )
        result.gCalLink = gCalLink
        result.gCalEventId = gCalEventId
        result.type = Result.ResultType.PUBLISHED
        return result

    except Exception as e:
        logger.error("Unexpected error running cleanup")
        for cleanup in cleanUpOnError:
            cleanup()
        result.type = Result.ResultType.UNEXPECTED
        result.errorStr = traceback.format_exception(e)
        return result
