"""
Driver behind event automation.
"""
import logging
import typing
import dataclasses
import traceback
import abc

from . import ActionNetworkAutomation
from . import GoogleCalendarAPI
from . import ZoomAPI
from . import SolidarityTechAPI

from ..timezones import DateTimeWithAcceptedTimeZone

logger = logging.getLogger(__name__)

#SECTION - Results

# Just a rename of base exception so pylint will stop yelling about raising generic exceptions
# We do want to catch all exceptions within this module so it's fine to catch Exception
class EventPublishException(Exception):
    pass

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
class EventPublishResult:
    class ResultType:
        PUBLISHED = 0
        UNRESOLVEABLE_CONFLICT = 1  # A conflict that can't be ignored, aka a zoom conflict
        CONFLICT = 2  # A conflict that could be ignored if needed, like a gCal
        NO_CONFLICTS = 3 # For when we are only checking if there are conflicts
        UNEXPECTED = 4

    type: int
    # Results if valid, if UNKOWN occurs, some of these results may be filled and the caller should check 
    gCalLink: str | None = None
    zoomLink: str | None = None
    zoomAccount: str | None = None

    # Results if there is a conflict
    conflicts: typing.List[Conflict] = dataclasses.field(default_factory=list)

    # Error for unexpected
    errorStr: str | None = None

    def valid(self) -> bool:
        return self.type == EventPublishResult.ResultType.PUBLISHED

@dataclasses.dataclass
class ANEventPublishResult(EventPublishResult):
    # Results if valid, if UNKOWN occurs, some of these results may be filled and the caller should check
    anManageLink: str | None = None
    anShareLink: str | None = None

    @classmethod
    def fromPublishResult(cls, result: EventPublishResult, anManageLink: str | None, anShareLink: str | None) -> typing.Self:
        return cls(**dataclasses.asdict(result), anManageLink = anManageLink, anShareLink = anShareLink)

@dataclasses.dataclass
class STEventPublishResult(EventPublishResult):
    # Results if valid, if UNKOWN occurs, some of these results may be filled and the caller should check 
    eventId: str | None = None
    shareLink: str | None = None
    manageLink: str | None = None  

#!SECTION

#SECTION - Config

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
    gCalConfig: GoogleCalendarAPI.GoogleCalendarConfig
    # This should be used to force a publish after showing the user the potential conflicts
    ignoreResolveableConflicts: bool
    onlyCheckConflicts: bool

@dataclasses.dataclass
class ANConfig(Config):
    anConfig: ActionNetworkAutomation.ANAutomatorConfig

@dataclasses.dataclass
class STConfig(Config):
    stConfig: SolidarityTechAPI.APIConfig

#!SECTION

#SECTION - Conflicts

def _checkForGCalConflicts(eventInfo: EventInfo, gCalAPI: GoogleCalendarAPI.GoogleCalendarAPI) -> list[Conflict]:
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
def _checkForZoomConflicts(eventInfo: EventInfo, zoomApi: ZoomAPI.ZoomAPI) -> _ZoomConflictCheckResult:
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
    conflictResult: EventPublishResult | None # If not none, then conflcits were found and should not go forward
    zoomUser: ZoomAPI.ZoomUser | None # If zoom was required and found available, then 

def _checkForConflicts(
    eventInfo: EventInfo, 
    zoomApi: ZoomAPI.ZoomAPI,
    gCalAPI: GoogleCalendarAPI.GoogleCalendarAPI, 
    ignoreResolveableConflicts: bool
    ) -> _ConflictCheckResult:
    
    # TODO: Merge conflicts - That way if a zoom and gCal conflict occurs both will be listed
    # However not that important since the Zoom Conflict taking precendence is fine since it is unresolveable
    conflictCheckResult = _ConflictCheckResult(conflictResult=None,zoomUser=None)
    
    if eventInfo.zoomRequired:
        zoomConflictsCheck = _checkForZoomConflicts(eventInfo=eventInfo, zoomApi=zoomApi)
        # A Zoom conflict is unresolveable
        if zoomConflictsCheck.zoomUser is None:
            logger.error(
                "EventPublisher: Found unresolveable zoom conflicts or no zoom account %s ",
                str(zoomConflictsCheck.conflicts),
            )
            conflictCheckResult.conflictResult = EventPublishResult(type=EventPublishResult.ResultType.UNRESOLVEABLE_CONFLICT, conflicts=zoomConflictsCheck.conflicts)
            return conflictCheckResult
        
        conflictCheckResult.zoomUser = zoomConflictsCheck.zoomUser
        
            
    # Check for conflicts on Google
    gCalConflicts = _checkForGCalConflicts(eventInfo=eventInfo, gCalAPI=gCalAPI)
    if len(gCalConflicts) > 0 and not ignoreResolveableConflicts:
        logger.error("EventPublisher: Found gCal conflicts %s ", str(gCalConflicts))
        conflictCheckResult.conflictResult = EventPublishResult(type=EventPublishResult.ResultType.CONFLICT, conflicts=gCalConflicts)
        return conflictCheckResult

    return conflictCheckResult

#!SECTION 

#SECTION - Publishing
@dataclasses.dataclass
class _EventHostPublisherResult[T]:
    rsvpLink: str
    extraInfo: T

class _EventHostPublisher[T]:
    @abc.abstractmethod
    def publishToHost(self, eventInfo: EventInfo, config: Config, zoomLink: str | None) -> _EventHostPublisherResult[T]:
        pass


class _ANEventHosterPublisher(_EventHostPublisher[ActionNetworkAutomation.EventConfirmationInfo]):
    def publishToHost(self, eventInfo: EventInfo, config: Config, zoomLink: str | None) -> _EventHostPublisherResult:
        if not isinstance(config, ANConfig):
            logger.error("EventPublisher: Failed to publish to Action Network because was passed a config object that is not an ANConfig object")
            raise EventPublishException("EventPublisher: Failed to publish to Action Network because was passed a config object that is not an ANConfig object")
        anConfig : ANConfig = config
        logger.info("EventPublisher: Publishing event to ActionNetwork %s", eventInfo)
        r = ActionNetworkAutomation.ANAutomator.createEvent(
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
                        insturctions=f"Zoom: {zoomLink} \n\n {eventInfo.instructions}" if eventInfo.zoomRequired else eventInfo.instructions,
                        zoomLink= zoomLink if eventInfo.zoomRequired else None,
                        anEventType=eventInfo.eventType
                    ),
                    config=anConfig.anConfig,
                )
        return _EventHostPublisherResult(
            rsvpLink=r.directLink,
            extraInfo=r
        )

@dataclasses.dataclass
class _PublishEventResult[T]:
    result: EventPublishResult
    hostPublishResult: T | None

def _publishEvent[T](eventInfo: EventInfo, config: Config, backend: _EventHostPublisher[T]) -> _PublishEventResult[T]:
    result = _PublishEventResult(result=EventPublishResult(type=-1), hostPublishResult=None)
    cleanUpOnError = []
    try:
        # Guards
        if eventInfo.end.utc() < eventInfo.start.utc():
            logger.error("EventPublisher: eventInfo.end must be after eventInfo.start")
            raise EventPublishException("EventPublisher: eventInfo.end must be after eventInfo.start")

        zoomAccount = None
        zoomApi =  ZoomAPI.ZoomAPI(config.zoomConfig)
        gCalApi = GoogleCalendarAPI.GoogleCalendarAPI(config=config.gCalConfig)
        
        # Check for conflicts
        conflictCheckResult = _checkForConflicts(eventInfo=eventInfo, zoomApi=zoomApi, gCalAPI=gCalApi, ignoreResolveableConflicts=config.ignoreResolveableConflicts)
        if conflictCheckResult.conflictResult is not None:
            logger.info("EventPublisher: Conflicts detected stopping publish")
            result.result = conflictCheckResult.conflictResult
            return result
        zoomAccount = conflictCheckResult.zoomUser
        
        if config.onlyCheckConflicts:
            logger.info("EventPublisher: Only looking for conflicts, returning no conflicts")
            result.result.type = EventPublishResult.ResultType.NO_CONFLICTS
            return result

        # Publishing order
        # 1. Zoom - The event host will need the zoom link
        # 2. Event Host
        # 3. Google Calendar - The calendar will need the RSVP link
        # Schedule Zoom Meeting
        zoomLink = None
        if eventInfo.zoomRequired:
            if zoomAccount is None:
                logger.error("EventPublisher: The zoom conflict checking said no conflicts but did not provide a zoomAccount")
                raise EventPublishException("EventPublisher: The zoom conflict checking said no conflicts but did not provide a zoomAccount")
            zoomLink, meetingId = zoomApi.createMeeting(
                title=eventInfo.title,
                start=eventInfo.start,
                duration=eventInfo.end.utc() - eventInfo.start.utc(),
                user=zoomAccount,
            )
            result.result.zoomLink = zoomLink
            result.result.zoomAccount = zoomAccount.email
            def zoomCleanup(zoomApi, meetingId):
                def f():
                    logger.info("Cleaning up created zoom meeting")
                    zoomApi.deleteMeeting(meetingId)
                return f
            cleanUpOnError.append(zoomCleanup(zoomApi=zoomApi, meetingId=meetingId))
        
        hostPublishResult = backend.publishToHost(eventInfo=eventInfo, config=config, zoomLink=zoomLink)
        result.hostPublishResult = hostPublishResult
        # Schedule Google Calendar
        gCalLink = gCalApi.createEvent(
            GoogleCalendarAPI.Event(
                title=eventInfo.title,
                start=eventInfo.start,
                end=eventInfo.end,
                description=f'RSVP: <a href="{hostPublishResult.rsvpLink}">{hostPublishResult.rsvpLink}</a> \n\n {eventInfo.description}',
                location=f"{eventInfo.streetAddress}, {eventInfo.city}, {eventInfo.state} {eventInfo.zip}",
            )
        )
        result.result.gCalLink = gCalLink
        result.result.type = EventPublishResult.ResultType.PUBLISHED
        return result

    except Exception as e:
        logger.error("Unexpected error running cleanup")
        for cleanup in cleanUpOnError:
            cleanup()
        result.result.type = EventPublishResult.ResultType.UNEXPECTED
        result.result.errorStr = "\n".join(traceback.format_exception(e))
        return result


def publishEventST(eventInfo:EventInfo, config: Config):
    pass

# Shouldn't throw an exception
def publishEventAN(eventInfo: EventInfo, config: ANConfig) -> ANEventPublishResult:
    logger.info("EventPublisher: Beginning publishing of event to ActionNetwork: %s", eventInfo)
    r = _publishEvent(eventInfo=eventInfo, config=config, backend=_ANEventHosterPublisher())
    # If this is none then something went wrong like a conflict, so just pass along empty results with original error
    if r.hostPublishResult is None:
        return ANEventPublishResult.fromPublishResult(result=r.result, anManageLink=None, anShareLink=None)
    return ANEventPublishResult.fromPublishResult(result=r.result, anManageLink=r.hostPublishResult.manageLink, anShareLink=r.hostPublishResult.directLink)
    

#!SECTION