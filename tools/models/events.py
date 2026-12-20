
"""
Defines the models for event automation
"""
import datetime
import logging
from enum import IntEnum

import pytz
from django.db import models
from django.urls import reverse

import tools.EventAutomation.EventAutomationDriver as EventAutomationDriver
import tools.permissions as permissions
import tools.utils as utils
from tools.timezones import DateTimeWithAcceptedTimeZone

from .common import User, EventOwners

logger = logging.getLogger(__name__)

class EventInfoManager(models.Manager):
    def createAndSaveFromEventInfoObject(self, eventInfo: EventAutomationDriver.EventInfo) -> "EventInfo":
        props = {
            "title" :  eventInfo.title,
            "start" : eventInfo.start.utc(),
            "end" : eventInfo.end.utc(),
            "timezone" : eventInfo.start.zoneName,        
            "locationName" : eventInfo.locationName,
            "streetAddress" : eventInfo.streetAddress,
            "city" : eventInfo.city,
            "state" : eventInfo.state,
            "zip" : eventInfo.zip,
            "country" : eventInfo.country,
        
            "description" : eventInfo.descriptionHTML,
            "instructions" : None,
        
            "imageURL" : None,
            "eventType" : eventInfo.eventType,
            "eventHost" : eventInfo.eventHost
        }
        if isinstance(eventInfo, EventAutomationDriver.ANEventInfo):
            props["instructions"] = eventInfo.instructions
        elif isinstance(eventInfo, EventAutomationDriver.STEventInfo):
            props["imageURL"] = eventInfo.imageURL
        info : EventInfo = self.model(**props)
        info.save(using=self._db)
        return info

class EventInfo(models.Model):
    title = models.CharField(max_length=500)
    start = models.DateTimeField()
    end = models.DateTimeField()
    timezone = models.CharField(max_length=50)

    locationName = models.CharField(max_length=500)
    streetAddress = models.CharField(max_length=500)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=100)
    zip = models.CharField(max_length=10)
    country = models.CharField(max_length=100)

    description = models.TextField()
    instructions = models.TextField(null=True, blank=True, default=None)

    imageURL = models.TextField(null=True, blank=True, default=None)

    eventType = models.IntegerField(default=EventAutomationDriver.EventTypes.HYBRID, choices=[(x.value, x.name) for x in EventAutomationDriver.EventTypes])
    eventHost = models.IntegerField(default=EventAutomationDriver.EventHosts.AN, choices=[(x.value, x.name) for x in EventAutomationDriver.EventHosts])

    objects = EventInfoManager()

    def getEventTypeStr(self) -> str:
        return EventAutomationDriver.EventTypes(self.eventType).toString()

    def getEventHostStr(self) -> str:
        return EventAutomationDriver.EventHosts(self.eventHost).toString()
    
    def zoomRequired(self) -> bool:
        return self.eventType == EventAutomationDriver.EventTypes.HYBRID or self.eventType == EventAutomationDriver.EventTypes.VIRTUAL
    
    def getStartLocalizedStr(self) -> str:
        return self.getStartLocalized().strftime(utils.DATE_TIME_FORMAT)
    
    def getEndLocalizedStr(self) -> str:
        return self.getEndLocalized().strftime(utils.DATE_TIME_FORMAT)

    def getStartLocalized(self) -> datetime.datetime:
        utcTime = self.start
        # If naiive add in the UTC info
        if utcTime.tzinfo is None or utcTime.tzinfo.utcoffset(utcTime) is None:
            utcTimezone = pytz.utc
            utcTime = utcTimezone.localize(utcTime)
        timezone = pytz.timezone(self.timezone)
        localTime = utcTime.astimezone(timezone)
        return localTime
    
    def getEndLocalized(self) -> datetime.datetime:
        utcTime  = self.end
        # If naiive add in the UTC info
        if utcTime.tzinfo is None or utcTime.tzinfo.utcoffset(utcTime) is None:
            utcTimezone = pytz.utc
            utcTime = utcTimezone.localize(utcTime)
        timezone = pytz.timezone(self.timezone)
        localTime = utcTime.astimezone(timezone)
        return localTime

    def getStart(self) -> DateTimeWithAcceptedTimeZone:
        return DateTimeWithAcceptedTimeZone(wallTime=self.getStartLocalized().replace(tzinfo=None), zoneName=self.timezone)

    def getEnd(self) -> DateTimeWithAcceptedTimeZone:
            return DateTimeWithAcceptedTimeZone(wallTime=self.getEndLocalized().replace(tzinfo=None), zoneName=self.timezone)
    
    def getEventInfoObject(self) -> EventAutomationDriver.ANEventInfo | EventAutomationDriver.STEventInfo | None:
        if self.eventHost == EventAutomationDriver.EventHosts.AN:
            return EventAutomationDriver.ANEventInfo(
                title=self.title,
                eventType=self.eventType,
                eventHost=self.eventHost,
                start=DateTimeWithAcceptedTimeZone(wallTime=self.getStartLocalized().replace(tzinfo=None), zoneName=self.timezone),
                end=DateTimeWithAcceptedTimeZone(wallTime=self.getEndLocalized().replace(tzinfo=None), zoneName=self.timezone),
                locationName=self.locationName,
                streetAddress=self.streetAddress,
                city=self.city,
                state=self.state,
                zip=self.zip,
                descriptionHTML=self.description,
                instructions=self.instructions,
                country=self.country
            )
        elif self.eventHost == EventAutomationDriver.EventHosts.ST:
            return EventAutomationDriver.STEventInfo(
                title=self.title,
                eventType=self.eventType,
                eventHost=self.eventHost,
                start=DateTimeWithAcceptedTimeZone(wallTime=self.getStartLocalized().replace(tzinfo=None), zoneName=self.timezone),
                end=DateTimeWithAcceptedTimeZone(wallTime=self.getEndLocalized().replace(tzinfo=None), zoneName=self.timezone),
                locationName=self.locationName,
                streetAddress=self.streetAddress,
                city=self.city,
                state=self.state,
                zip=self.zip,
                descriptionHTML=self.description,
                country=self.country,
                imageURL=self.imageURL
            )
        else:
            logger.error("Unable to create EventInfo object from model becuase of unknown host %s", self.eventHost)
            return None


# List of all previously created events
# All date-times are in UTC
class PostedEvents(models.Model):
    id : int # Keeps type checker happy

    dateCreated = models.DateTimeField()
    datePublished = models.DateTimeField()

    # Not sure how big the links can get so using text fields
    manageLink = models.TextField()
    shareLink = models.TextField()
    gCalLink = models.TextField()
    zoomLink = models.TextField()
    zoomAccount = models.CharField(max_length=100)

    stEventId = models.IntegerField(blank=True, null=True, default=None)
    stEventPageId = models.IntegerField(blank=True, null=True, default=None)
    eventInfo = models.ForeignKey(EventInfo, on_delete=models.SET_NULL, blank=True, null=True)

    creator = models.ForeignKey(User, on_delete=models.SET_NULL, blank=True, null=True, related_name="postedEventCreator")
    authorizer = models.ForeignKey(User, on_delete=models.SET_NULL, blank=True, null=True, related_name="postedEventAuthorizer")
    reason = models.TextField()

    owner = models.ForeignKey(EventOwners, on_delete=models.SET_NULL, blank=True, null=True)

    def getCreatorName(self) -> str:
        if self.creator is None:
            return ""
        return self.creator.getUserNameString()
    
    def getApproverName(self) -> str:
        if self.authorizer is None:
            return ""
        return self.authorizer.getUserNameString()
    
    def getOwnerName(self) -> str:
        if self.owner is None:
            return ""
        return self.owner.name
    
    def getUrl(self) -> str:
        return reverse("event-detail", kwargs={"pk" : self.id})
    


 # List of events that have been created to be delegated to an authorizer
 # There will be duplication with approved events here and the events in PostedEvents, PostedEvents should be the truth of all published events
class DelegatedEvents(models.Model):
    class Status(IntEnum):
        REQUESTED = 0
        DENIED = 1
        APPROVED = 2

    id: int # To keep pylance happy

    dateCreated = models.DateTimeField()
    dateReviewed = models.DateTimeField(null=True, blank=True, default=None)

    creator = models.ForeignKey(User, on_delete=models.SET_NULL, blank=True, null=True, related_name="delegatedEventCreator")
    owner = models.ForeignKey(EventOwners, on_delete=models.SET_NULL, blank=True, null=True)
    approver = models.ForeignKey(User, on_delete=models.SET_NULL, blank=True, null=True, related_name="delegatedEventApprover")

    status = models.IntegerField(choices=[(x.value,x.name) for x in Status])
    reason = models.TextField(blank=True)

    eventInfo = models.ForeignKey(EventInfo, on_delete=models.SET_NULL, blank=True, null=True)


    def getStatusAsString(self) -> str:
        if self.status == DelegatedEvents.Status.REQUESTED:
            return "Requested"
        elif self.status == DelegatedEvents.Status.DENIED:
            return "Denied"
        elif self.status == DelegatedEvents.Status.APPROVED:
            return "Approved"
        else:
            return f"Unkown {self.status}"
    
    def getCreatorName(self) -> str:
        if self.creator is None:
            return ""
        return self.creator.getUserNameString()
    
    def getApproverName(self) -> str:
        if self.approver is None:
            return ""
        return self.approver.getUserNameString()
    
    def getOwnerName(self) -> str:
        if self.owner is None:
            return ""
        return self.owner.name
    
    def canBeApprovedBy(self, user) -> bool:
        # Mirrors the two gates on approve_delegated_event: the Django
        # permission plus membership in the owner's authorizers.
        if self.status != DelegatedEvents.Status.REQUESTED or self.owner is None:
            return False
        return (user.has_perm(permissions.APPROVE_DELEGATED_EVENT)
                and self.owner.authorizers.filter(id=user.id).exists()) # Django dynamically adds this field # pylint: disable=no-member 

    def getUrlFor(self, user) -> str:
        # Send the viewer to the approve page only if they can actually act on
        # the request; everyone else gets the read-only detail page (the
        # approve view rejects them anyway).
        if self.canBeApprovedBy(user):
            return reverse("approve-delegated-event", kwargs={ "eventId" :self.id})
        return reverse("delegated-event-detail", kwargs={"pk" : self.id})


# One background publish run (tools/tasks.py publishEventJob). The row carries
# the serialized form input out to the Huey worker and the outcome back to the
# polling status page - it is the ONLY source of truth for the run (Huey's
# result store is off). PostedEvents stays the truth of what was published;
# this is the truth of what was attempted.
class PublishJob(models.Model):
    # To keep pylance happy
    objects: models.Manager["PublishJob"]
    id : int

    class Status(IntEnum):
        PENDING = 0
        RUNNING = 1
        PUBLISHED = 2
        # A gCal conflict the user may force past (direct flow only)
        CONFLICT = 3
        # A Zoom conflict - no free account, nothing to force
        UNRESOLVEABLE = 4
        FAILED = 5

    TERMINAL_STATUSES = (Status.PUBLISHED, Status.CONFLICT, Status.UNRESOLVEABLE, Status.FAILED)

    class Kind(IntEnum):
        DIRECT = 0
        DELEGATED = 1

    kind = models.IntegerField(choices=[(x.value,x.name) for x in Kind])
    status = models.IntegerField(default=Status.PENDING, choices=[(x.value, x.name) for x in Status])
    eventInfo = models.ForeignKey(EventInfo, on_delete=models.SET_NULL, blank=True, null=True)
    ignoreResolveableConflicts = models.BooleanField(default=False)

    # Conflict dicts written by the task (see tasks._serializeConflicts);
    # datetimes stored as NAIVE ISO strings already localized to the payload
    # timezone, mirroring the localize-then-strip the views used to do inline.
    conflicts = models.JSONField(default=list, blank=True)
    errorMessage = models.TextField(blank=True)

    creator = models.ForeignKey(User, on_delete=models.SET_NULL, blank=True, null=True, related_name="publishJobsCreated")
    owner = models.ForeignKey(EventOwners, on_delete=models.SET_NULL, blank=True, null=True, related_name="publishJobs")
    postedEvent = models.ForeignKey(PostedEvents, on_delete=models.SET_NULL, blank=True, null=True, related_name="publishJobs")
    delegatedEvent = models.ForeignKey(DelegatedEvents, on_delete=models.SET_NULL, blank=True, null=True, related_name="publishJobs")
    delegatedEvent_id : int

    createdAt = models.DateTimeField(auto_now_add=True)
    startedAt = models.DateTimeField(null=True, blank=True, default=None)
    finishedAt = models.DateTimeField(null=True, blank=True, default=None)

    def getStatusAsString(self) -> str:
        if self.status == PublishJob.Status.PENDING:
            return "Pending"
        elif self.status == PublishJob.Status.RUNNING:
            return "Running"
        elif self.status == PublishJob.Status.PUBLISHED:
            return "Published"
        elif self.status == PublishJob.Status.CONFLICT:
            return "Conflict"
        elif self.status == PublishJob.Status.UNRESOLVEABLE:
            return "Unresolveable Conflict"
        elif self.status == PublishJob.Status.FAILED:
            return "Failed"
        else:
            return f"Unknown {self.status}"

    def getKindAsString(self) -> str:
        if self.kind == PublishJob.Kind.DIRECT:
            return "Direct"
        elif self.kind == PublishJob.Kind.DELEGATED:
            return "Delegated"
        else:
            return f"Unknown {self.kind}"

    def isTerminal(self) -> bool:
        return self.status in PublishJob.TERMINAL_STATUSES

    def getStatusUrl(self) -> str:
        return reverse("publish-status", kwargs={"jobId": self.id})

    def getResultContext(self) -> dict:
        """The template context for this job's terminal status - a thin,
        single-purpose status->context map (the QRCode.resolveTarget rationale:
        one source of truth the view and tests both consume; split it if it
        grows). The view picks the template per (status x kind); this only
        shapes the data those existing templates already expect."""
        if self.status == PublishJob.Status.PUBLISHED:
            event = self.postedEvent
            return {
                "shareLink": event.shareLink if event else "",
                "manageLink": event.manageLink if event else "",
                "gCalLink": event.gCalLink if event else "",
                "zoomLink": event.zoomLink if event else "",
                "zoomAccount": event.zoomAccount if event else "",
            }
        if self.status in (PublishJob.Status.CONFLICT, PublishJob.Status.UNRESOLVEABLE):
            if not isinstance(self.conflicts, list):
                return {"errorStr" : "Status says there are conflicts but conflict object is not a list"}
            return {"conflicts": [
                {
                    "type": conflict["type"],
                    "title": conflict["title"],
                    "zoomUser": conflict["zoomUser"],
                    "start": DateTimeWithAcceptedTimeZone.fromDict(conflict["start"]),
                    "end": DateTimeWithAcceptedTimeZone.fromDict(conflict["end"]),
                }
                for conflict in self.conflicts
            ]}
        if self.status == PublishJob.Status.FAILED:
            return {"errorStr": self.errorMessage}
        return {}
