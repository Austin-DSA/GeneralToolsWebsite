import datetime
import logging
import pytz
import typing
import dataclasses
import traceback
import urllib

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

    # Results if there is a conflict
    conflicts: typing.List[Conflict] = dataclasses.field(default_factory=list)

    # Error for unexpected
    errorStr: str | None = None

    def valid(self) -> bool:
        return self.type == Result.ResultType.PUBLISHED


# Child of Result since we will track all the same information as a result
# But we will also have flags to tell the user which sites were updated
# This way we can tell them manually update whatever failed (probably AN)
@dataclasses.dataclass
class UpdateResult(Result):
    updatedZoom: bool = False
    updatedGCal: bool = False
    upatedAN: bool = False

    @staticmethod
    def fromResult(r: Result) -> UpdateResult:
        return UpdateResult(
            **dataclasses.asdict(r), 
            updatedZoom=False, 
            updatedGCal=False,
            upatedAN=False
        )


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
class EventToUpdate:
    start: DateTimeWithAcceptedTimeZone
    end: DateTimeWithAcceptedTimeZone
    anManageLink: str
    gCalLink: str
    zoomLink: str
    zoomAccount: str

@dataclasses.dataclass
class Config:
    zoomConfig: ZoomAPI.ZoomConfig
    anConfig: ActionNetworkAutomation.ANAutomatorConfig
    gCalConfig: GoogleCalendarAPI.GoogleCalendarConfig
    # This should be used to force a publish after showing the user the potential conflicts
    ignoreResolveableConflicts: bool = False
    onlyCheckConflicts: bool = False


def _checkForGCalConflicts(eventInfo: EventInfo, gCalApi: GoogleCalendarAPI.GoogleCalendarAPI) -> list[Conflict]:
    conflicts = gCalAPI.findConflicts(
        eventInfo.start, eventInfo.end.utc() - eventInfo.start.utc()
    )
    return [
        Conflict(
            type=Conflict.ConflictType.GCAL,
            title=c.title,
            start=c.start,
            end=c.end,
            zoomUser=None,
        )
        for c in conflicts
        ]

@dataclasses.dataclass
class _ZoomConflictCheckResult:
    zoomUser: ZoomAPI.ZoomUser | None
    conflicts: list[Conflict]

# If the returned zoom user is None, then the conflict list will be non-empty
# If the returned zoom user is not None, then the conflict list will be empty
def _checkForZoomConflicts(eventInfo: EventInfo, zoomApi: ZoomAPI) -> _ZoomConflictCheckResult:
    foundConflicts = []
    foundAccount = None
    availablility = zoomApi.getAccountsAndAvailablilityForTime(
        eventInfo.start, eventInfo.end.utc() - eventInfo.start.utc()
    )
    for (account, conflicts) in availablility:
        if len(conflicts) == 0:
            logger.info(
                "EventPublisher: Found available zoom account %s", account.email
            )
            foundAccount = account
            break
        foundConflicts.extend(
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
    # Can't just return (foundAccount,foundConflicts)
    # This is becuase the conflict list includes conflicts for all potential accounts
    # If we found a free account we don't want to signal that are conflicts on unrelated accounts
    if foundAccount is not None:
        return _ZoomConflictCheckResult(zoomUser=foundAccount, conflicts=[])
    return _ZoomConflictCheckResult(zoomUser=None, conflicts=foundConflicts)


@dataclasses.dataclass
class _ConflictCheckResult:
    conflictResult: Result | None # If not none, then conflcits were found and should not go forward
    zoomUser: ZoomAPI.ZoomAPI | None # If zoom was required and found available, then 

def _checkForConflicts(
    eventInfo: EventInfo, 
    zoomApi: ZoomAPI.ZoomAPI,
     gCalAPI: GoogleCalendarAPI.GoogleCalendarAPI, 
     ignoreResolveableConflicts: bool
     ) -> _ConflictCheckResult:
    
    # TODO: Merge conflicts
    conflictCheckResult = _ConflictCheckResult(conflictResult=None,zoomUser=None)
    zoomAccount = None
    conflicts = []
    
    if eventInfo.zoomRequired:
        zoomConflictsCheck = _checkForZoomConflicts(eventInfo=eventInfo, zoomApi=zoomApi);
        # A Zoom conflict is unresolveable
        if zoomConflictsCheck.zoomUser is None:
            logger.error(
                "EventPublisher: Found unresolveable zoom conflicts or no zoom account %s ",
                str(zoomConflicts),
            )
            conflictCheckResult.conflictResult = Result(type=Result.ResultType.UNRESOLVEABLE_CONFLICT, conflicts=zoomConflicts)
            return conflictCheckResult
        else:
            conflictCheckResult.zoomUser = zoomConflictsCheck.zoomUser
        
            
    # Check for conflicts on Google
    gCalConflicts = _checkForGCalConflicts(eventInfo=eventInfo, gCalApi=gCalAPI)
    if len(gCalConflicts) > 0 and not ignoreResolveableConflicts:
        logger.error("EventPublisher: Found gCal conflicts %s ", str(gCalConflicts))
        conflictCheckResult = Result(type=Result.ResultType.CONFLICT, conflicts=gCalConflicts)
        return conflictCheckResult

    return conflictCheckResult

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

        zoomAccount = None
        zoomApi =  ZoomAPI.ZoomAPI(config.zoomConfig)
        gCalApi = GoogleCalendarAPI.GoogleCalendarAPI(config=config.gCalConfig)
        
        # Check for conflicts
        conflictCheckResult = _checkForConflicts(eventInfo=eventInfo, zoomApi=zoomApi, gCalAPI=gCalApi, ignoreResolveableConflicts=config.ignoreResolveableConflicts)
        if conflictCheckResult.conflictResult is not None:
            logger.info("EventPublisher: Conflicts detected stopping publish")
            return conflictCheckResult.conflictResult
        zoomAccount = conflictCheckResult.zoomUser

        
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
        gCalLink = gCalAPI.createEvent(
            GoogleCalendarAPI.Event(
                title=eventInfo.title,
                start=eventInfo.start,
                end=eventInfo.end,
                description=f'RSVP: <a href="{anEventConfirmInfo.directLink}">{anEventConfirmInfo.directLink}</a> \n\n {eventInfo.description}',
                location=f"{eventInfo.streetAddress}, {eventInfo.city}, {eventInfo.state} {eventInfo.zip}",
            )
        )
        result.gCalLink = gCalLink
        result.type = Result.ResultType.PUBLISHED
        return result

    except Exception as e:
        logger.error("Unexpected error running cleanup")
        for cleanup in cleanUpOnError:
            cleanup()
        result.type = Result.ResultType.UNEXPECTED
        result.errorStr = traceback.format_exception(e)
        return result

def updateEvent(eventToUpdate: EventToUpdate, newInfo: EventInfo) -> UpdateResult:
    result = UpdateResult(type=-1)
    cleanUpOnError = []
    try:
        # Guards
        if eventInfo.end.utc() < eventInfo.start.utc():
            logger.error("EventPublisherUpdate: eventInfo.end must be after eventInfo.start")
            raise Exception(
                "EventPublisherUpdate: eventInfo.end must be after eventInfo.start"
            )

        zoomAccount = None
        zoomApi =  ZoomAPI.ZoomAPI(config.zoomConfig)
        gCalApi = GoogleCalendarAPI.GoogleCalendarAPI(config=config.gCalConfig)
        startChanged = eventToUpdate.start != newInfo.start
        endChanged = eventToUpdate.end != newInfo.end
        dateChanged = startChanged or endChanged
        # Check for conflicts, only need to check if the date changed
        if dateChanged:
            conflictCheckResult = _checkForConflicts(eventInfo=eventInfo, zoomApi=zoomApi, gCalAPI=gCalApi, ignoreResolveableConflicts=config.ignoreResolveableConflicts)
            if conflictCheckResult.conflictResult is not None:
                # If the start didn't change but the end did then there will guranteed be conflicts
                # We should filter out the conflicts that have the same title and zoom account
                # That way we will only get conflicts if the new end time runs into something
                # In this case we can just reuse the original zoom account
                # TODO:

                logger.info("EventPublisherUpdate: Conflicts detected stopping publish")
                return UpdateResult.fromResult(conflictCheckResult.conflictResult)
            else:
                zoomAccount = conflictCheckResult.zoomUser

        
        if config.onlyCheckConflicts:
            logger.info("EventPublisherUpdate: Only looking for conflicts, returning no conflicts")
            result.type = Result.ResultType.NO_CONFLICTS
            return result

        # Chose this order becuase Zoom and gCal are more reliable than the AN automation
        # Update Zoom
        if newInfo.zoomRequired:
           # Only need to if the date changed
            if dateChanged:
                logger.info("EventPublisherUpdate: Updating zoom")
                # It is possible that originally the meeting was on Zoom Account A but the new one will be on Zoom Account B
                # So instead of attempting to update the meeting in place we will just delete the old one
                logger.info("EventPublisherUpdate: Creating new zoom meeting")
                zoomLink, meetingId = zoomApi.createMeeting(
                    title=eventInfo.title,
                    start=eventInfo.start,
                    duration=eventInfo.end.utc() - eventInfo.start.utc(),
                    user=zoomAccount,
                )
                result.zoomLink = zoomLink
                result.zoomAccount = zoomAccount.email
                # Don't run cleanup like we do on publish
                # Since we may be moving a meeting it isn't immediately obvious how to handle cleanup
                # Instead we will create first and then delete the old one
                # That way if something goes wrong during the zoom handling at least we are less likely to end up with no Zoom scheduled
                if eventToUpdate.zoomLink:
                    logger.info("EventPublisherUpdate: Deleting Original Zoom")
                    parsedUrl = urllib.parse.urlparse(eventToUpdate.zoomLink)
                    # Zoom URL Path should be /j/<meetingId>
                    # Ignore the leading / in the path
                    parts = parsedUrl.path.removeprefix("/").split("/")
                    if parts[0] != "j":
                        logger.error("EventPublisherUpdate: Unexpected zoom link path %s, failing", parsedUrl.path)
                        raise Exception(
                            f"EventPublisherUpdate: Unexpected zoom link path {parsedUrl.path}, failing"
                        )
                    # Assume last one is the id, if not then will get an error from the Zoom API
                    zoomId = int(parts[-1])
                    zoomApi.deleteMeeting(id)
            else:
                result.zoomLink = eventToUpdate.zoomLink
                result.zoomAccount = eventToUpdate.zoomAccount
        
        result.updatedZoom = True
        # Update gCal
        # Can update gCal before AN becuase editing an event in AN UI doesn't change the share link
        # Could thereotically delete and create new like we did for Zoom
        # 1. However there aren't mulitple potential calendars
        # 2. The code effort for adding update vs delete is basically identical
        # 3. Updating keeps the event id stable
        # The id being stable likely doesn't matter for gCal but might as well

        # Update AN
    except Exception as e:
        logger.error("Unexpected error running cleanup")
        for cleanup in cleanUpOnError:
            cleanup()
        result.type = Result.ResultType.UNEXPECTED
        result.errorStr = traceback.format_exception(e)
        return result