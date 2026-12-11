"""
Driver behind event automation.
"""
import logging
import typing
import dataclasses
import traceback
import abc
from enum import IntEnum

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
    type: int
    title: str
    start: DateTimeWithAcceptedTimeZone
    end: DateTimeWithAcceptedTimeZone
    zoomUser: str | None

    class ConflictType:
        ZOOM = 0
        GCAL = 1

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
    manageLink: str | None = None
    shareLink: str | None = None

    @classmethod
    def fromPublishResult(cls, result: EventPublishResult, manageLink: str | None, shareLink: str | None) -> typing.Self:
        return cls(**dataclasses.asdict(result), manageLink = manageLink, shareLink = shareLink)

@dataclasses.dataclass
class STEventPublishResult(EventPublishResult):
    # Results if valid, if UNKOWN occurs, some of these results may be filled and the caller should check 
    eventId: int | None = None
    eventPageId: int | None = None
    shareLink: str | None = None
    manageLink: str | None = None

    @classmethod
    def fromPublishResult(cls, result: EventPublishResult, eventId: int | None, shareLink: str | None, manageLink: str | None, eventPageId: int | None) -> typing.Self:
        return cls(**dataclasses.asdict(result), eventId = eventId, shareLink = shareLink, manageLink = manageLink, eventPageId=eventPageId)  

#!SECTION

#SECTION - Config

class EventHosts(IntEnum):
    AN = 0
    ST = 1

    def toString(self) -> str:
        if self == EventHosts.AN:
            return "Action Network"
        elif self == EventHosts.ST:
            return "Solidarity Tech"
        logger.error("EventPublisher: Attempted to convert unknown event host to str %s", str(self))
        return f"Unknown - {self}"

class EventTypes(IntEnum):
    # These are in the same order as ANTypes so that older events still have same type as before
    IN_PERSON = 0
    VIRTUAL = 1
    HYBRID = 2
    

    def toANEventType(self) -> int:
        if self == EventTypes.VIRTUAL:
            return ActionNetworkAutomation.ANTypes.VIRTUAL
        elif self == EventTypes.IN_PERSON:
            return ActionNetworkAutomation.ANTypes.IN_PERSON
        elif self == EventTypes.HYBRID:
            return ActionNetworkAutomation.ANTypes.HYBRID
        logger.error("EventPublisher: Attempted to convert undefined event type to ANEventType %s", str(self))
        raise EventPublishException(f"EventPublisher: Attempted to convert undefined event type to ANEventType {self}")

    def toSTEventType(self) -> SolidarityTechAPI.EventTypes:
        if self == EventTypes.VIRTUAL:
            return SolidarityTechAPI.EventTypes.VIRTUAL
        elif self == EventTypes.IN_PERSON:
            return SolidarityTechAPI.EventTypes.IN_PERSON
        elif self == EventTypes.HYBRID:
            return SolidarityTechAPI.EventTypes.HYBRID
        logger.error("EventPublisher: Attempted to convert undefined event type to STEventType %s", str(self))
        raise EventPublishException(f"EventPublisher: Attempted to convert undefined event type to STEventType {self}")

    def toString(self) -> str:
        if self == EventTypes.VIRTUAL:
            return "Virtual"
        elif self == EventTypes.IN_PERSON:
            return "In Person"
        elif self == EventTypes.HYBRID:
            return "Hybrid"
        logger.error("EventPublisher: Attempted to conver undefined event type to string %s", self)
        # Don't throw exception since this can be used in UI code and could without a try
        return f"Unknown - {self}"
        


@dataclasses.dataclass
class EventInfo:
    title: str
    eventType : EventTypes
    eventHost: EventHosts
    start: DateTimeWithAcceptedTimeZone
    end: DateTimeWithAcceptedTimeZone
    descriptionHTML: str

    locationName: str
    streetAddress: str
    city: str
    state: str
    zip: str
    country: str

    def zoomRequired(self) -> bool:
        return self.eventType == EventTypes.VIRTUAL or self.eventType == EventTypes.HYBRID

@dataclasses.dataclass
class STEventInfo(EventInfo):
    imageURL: str | None

@dataclasses.dataclass
class ANEventInfo(EventInfo):
    instructions: str = ""  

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
    
    if eventInfo.zoomRequired():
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
    def publishToHost(self, eventInfo: EventInfo, config: Config, zoomLink: str | None) -> _EventHostPublisherResult[ActionNetworkAutomation.EventConfirmationInfo]:
        if not isinstance(config, ANConfig):
            logger.error("EventPublisher: Failed to publish to Action Network because was passed a config object that is not an ANConfig object")
            raise EventPublishException("EventPublisher: Failed to publish to Action Network because was passed a config object that is not an ANConfig object")
        if not isinstance(eventInfo, ANEventInfo):
            logger.error("EventPublisher: Failed to publish to Action Network because was passed an event info object that is not an ANEventInfo object")
            raise EventPublishException("EventPublisher: Failed to publish to Action Network because was passed a event info object that is not an ANEventInfo object")
        anConfig : ANConfig = config
        anEventInfo: ANEventInfo = eventInfo
        logger.info("EventPublisher: Publishing event to ActionNetwork %s", eventInfo)
        r = ActionNetworkAutomation.ANAutomator.createEvent(
                    eventInfo=ActionNetworkAutomation.EventInfo(
                        title=anEventInfo.title,
                        startTime=anEventInfo.start,
                        endTime=anEventInfo.end,
                        locationName=anEventInfo.locationName,
                        address=anEventInfo.streetAddress,
                        city=anEventInfo.city,
                        state=anEventInfo.state,
                        zip=anEventInfo.zip,
                        description=anEventInfo.descriptionHTML,
                        country=anEventInfo.country,
                        insturctions=f"Zoom: {zoomLink} \n\n {eventInfo.instructions}" if anEventInfo.zoomRequired() else eventInfo.instructions,
                        zoomLink= zoomLink if anEventInfo.zoomRequired() else None,
                        anEventType=anEventInfo.eventType.toANEventType()
                    ),
                    config=anConfig.anConfig,
                )
        return _EventHostPublisherResult(
            rsvpLink=r.directLink,
            extraInfo=r
        )

class _STEventHosterPublisher(_EventHostPublisher[SolidarityTechAPI.CreateEventResponse]):
    def publishToHost(self, eventInfo: EventInfo, config: Config, zoomLink: str | None) -> _EventHostPublisherResult[SolidarityTechAPI.CreateEventResponse]:
        if not isinstance(config, STConfig):
            logger.error("EventPublisher: Failed to publish to SolidarityTech because was passed a config object that is not an STConfig object")
            raise EventPublishException("EventPublisher: Failed to publish to SolidarityTech because was passed a config object that is not an STConfig object")
        if not isinstance(eventInfo, STEventInfo):
            logger.error("EventPublisher: Failed to publish to SolidarityTech because was passed an event info object that is not an STEventInfo object")
            raise EventPublishException("EventPublisher: Failed to publish to SolidarityTech because was passed an event info object that is not an STEventInfo object")
        stConfig : STConfig = config
        stEventInfo : STEventInfo = eventInfo
        stAPI = SolidarityTechAPI.SolidarityTechAPI(config=stConfig.stConfig)
        r = stAPI.createEvent(SolidarityTechAPI.CreateEventInfo(
            title=stEventInfo.title,
            start=stEventInfo.start,
            end=stEventInfo.end,
            locationAddress=SolidarityTechAPI.LocationAddress.fromStreetAddress(streetAddress=stEventInfo.streetAddress, city=stEventInfo.city, state=stEventInfo.state, zipcode=stEventInfo.zip, country=stEventInfo.country),
            locationName=stEventInfo.locationName,
            eventType=stEventInfo.eventType.toSTEventType(),
            virtualMeetingLink=zoomLink,
            pageHTML=stEventInfo.descriptionHTML,
            imageURL=stEventInfo.imageURL
            ))
        return _EventHostPublisherResult(
            rsvpLink=r.eventPageURL,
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
        if eventInfo.zoomRequired():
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
                description=f'RSVP: <a href="{hostPublishResult.rsvpLink}">{hostPublishResult.rsvpLink}</a> \n\n {eventInfo.descriptionHTML}',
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


def publishEventST(eventInfo:STEventInfo, config: STConfig) -> STEventPublishResult:
    logger.info("EventPublisher: Beginning publishing of event to SolidarityTech: %s", eventInfo)
    r = _publishEvent(eventInfo=eventInfo, config=config, backend=_STEventHosterPublisher())
    # If this is none then something went wrong like a conflict, so just pass along empty results with original error
    if r.hostPublishResult is None:
        return STEventPublishResult.fromPublishResult(result=r.result, eventId=None, shareLink=None, manageLink=None, eventPageId=None)
    return STEventPublishResult.fromPublishResult(result=r.result, eventId=r.hostPublishResult.eventId, manageLink=r.hostPublishResult.eventManageURL, shareLink=r.hostPublishResult.eventPageURL, eventPageId=r.hostPublishResult.eventPageId)
    

# Shouldn't throw an exception
def publishEventAN(eventInfo: ANEventInfo, config: ANConfig) -> ANEventPublishResult:
    logger.info("EventPublisher: Beginning publishing of event to ActionNetwork: %s", eventInfo)
    r = _publishEvent(eventInfo=eventInfo, config=config, backend=_ANEventHosterPublisher())
    # If this is none then something went wrong like a conflict, so just pass along empty results with original error
    if r.hostPublishResult is None:
        return ANEventPublishResult.fromPublishResult(result=r.result, manageLink=None, shareLink=None)
    return ANEventPublishResult.fromPublishResult(result=r.result, manageLink=r.hostPublishResult.manageLink, shareLink=r.hostPublishResult.directLink)
    

#!SECTION
