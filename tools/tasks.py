"""Huey background tasks for the tools app.

huey.contrib.djhuey autodiscovers this module (tasks.py in each installed
app), so tasks defined here are registered on both the web process (for
enqueueing) and the consumer (`manage.py run_huey` - the `worker` service in
docker-compose.yml).

In dev and under tests Huey runs in "immediate" mode (see HUEY in
settings.py): tasks execute inline and periodic schedules do NOT fire - run
the underlying management commands manually instead.
"""

import datetime
import logging
import time
import traceback

from django.core.management import call_command
from huey import crontab
from huey.contrib.djhuey import db_periodic_task, db_task

import settings

# Import is needed to load the huey task
import tools.merch.squareOAuth # pylint: disable=unused-import

from tools.EmailApi import EmailApi
from tools.EventAutomation import EventAutomationDriver
from tools.SecretManager import SecretManager
from tools.models import DelegatedEvents, PostedEvents, PublishJob

logger = logging.getLogger(__name__)

class TaskException(Exception):
    pass

# Crontab times use the consumer's clock, which is UTC in the containers
# (never give a container a TZ - it silently shifts published event times).
# 11:00 UTC is 5/6am Central: refreshed before the workday, after any
# late-night wiki edits.
@db_periodic_task(crontab(hour="11", minute="0"))
def syncLinkTreeWiki():
    """Daily wiki-link resolution for Link Tree WIKI items.

    The management command stays the imperative core (manual runs and
    --dry-run keep working); this is just its schedule.
    """
    # The command raises SystemExit(1) when items errored so host schedulers
    # see a non-zero exit; inside the consumer that must become a logged
    # failure, not an exit attempt.
    try:
        call_command("sync_link_tree_wiki", quiet=True)
    except SystemExit as e:
        if e.code is not None and e.code != 0:
            logger.error(
                "sync_link_tree_wiki reported errors (exit code %s)", e.code
            )


# --- Event publishing (PublishJob) ------------------------------------------
#
# The two real-publish flows in eventViews.py (new_event and the
# approve_delegated_event approve branch) validate synchronously, create a
# PublishJob row carrying the serialized EventInfo, enqueue publishEventJob,
# and redirect to a polling status page. The job row is the only source of
# truth for the run (HUEY["results"] is False).


def _serializeConflicts(conflicts : list[EventAutomationDriver.Conflict]) -> list:
    serialized = []
    for conflict in conflicts:
        serialized.append({
            "type": conflict.type,
            "title": conflict.title,
            "zoomUser": conflict.zoomUser,
            "start": conflict.start.toDict(),
            "end": conflict.end.toDict()
        })
    return serialized


def _finishDirectPublish(job: PublishJob, eventInfo, result) -> None:
    """Persist a successful DIRECT publish: the PostedEvents row and the
    confirmation email, mirroring what new_event used to do inline."""
    # Convert event start and end dates to utc
    utcStart = eventInfo.start.utc()
    utcEnd = eventInfo.end.utc()
    utcNow = datetime.datetime.now(datetime.UTC)
    e = PostedEvents.objects.create(title = eventInfo.title,
                                    start = utcStart,
                                    end = utcEnd,
                                    timezone = eventInfo.timezone,
                                    locationName = eventInfo.locationName,
                                    streetAddress = eventInfo.streetAddress,
                                    city = eventInfo.city,
                                    state = eventInfo.state,
                                    zip = eventInfo.zip,
                                    country = eventInfo.country,
                                    description = eventInfo.description,
                                    instructions = eventInfo.instructions,
                                    dateCreated = utcNow,
                                    datePublished = utcNow,
                                    manageLink = result.manageLink if result.manageLink is not None else "",
                                    shareLink = result.shareLink if result.shareLink is not None else "",
                                    gCalLink = result.gCalLink if result.gCalLink is not None else "",
                                    zoomLink = result.zoomLink if result.zoomLink is not None else "",
                                    zoomAccount = result.zoomAccount if result.zoomAccount is not None else "",
                                    zoomRequired = eventInfo.zoomRequired,
                                    creator = job.creator,
                                    authorizer = job.creator,
                                    owner = job.owner,
                                    reason = "Created by approved authorizer")
    job.postedEvent = e

    # Send email
    try:
        messageText = f""" Your event {eventInfo.title} was published successfully. Here are the links.
        Zoom Link ({result.zoomAccount}): {result.zoomLink}
        AN Share Link: {result.shareLink}
        AN Manage Link: {result.manageLink}
        Google Calendar Link: {result.gCalLink}"""
        EmailApi.sendEmailFromWebsiteAccount(
            toAddress=job.creator.email,
            subject=f"Published {eventInfo.title} event succesfully",
            messageText=messageText,
        )
    except Exception as err:
        logger.error(
            "PublishEventJob: Failed to send confrimation email due to exception"
        )
        logger.exception(err)


def _finishDelegatedPublish(job: PublishJob, eventInfo, result) -> None:
    """Persist a successful DELEGATED publish: flip the DelegatedEvents row to
    APPROVED BEFORE creating the PostedEvents row (today's ordering - keep it),
    then email the approver and the requester."""
    event = job.delegatedEvent
    utcNow = datetime.datetime.now(datetime.UTC)
    event.status = DelegatedEvents.Status.APPROVED
    event.save()
    e = PostedEvents.objects.create(title = eventInfo.title,
                                    start = event.start,
                                    end = event.end,
                                    timezone = event.timezone,
                                    locationName = event.locationName,
                                    streetAddress = event.streetAddress,
                                    city = event.city,
                                    state = event.state,
                                    zip = event.zip,
                                    country = event.country,
                                    description = event.description,
                                    instructions = event.instructions,
                                    dateCreated = utcNow,
                                    datePublished = utcNow,
                                    manageLink = result.manageLink if result.manageLink is not None else "",
                                    shareLink = result.shareLink if result.shareLink is not None else "",
                                    gCalLink = result.gCalLink if result.gCalLink is not None else "",
                                    zoomLink = result.zoomLink if result.zoomLink is not None else "",
                                    zoomAccount = result.zoomAccount if result.zoomAccount is not None else "",
                                    zoomRequired = eventInfo.zoomRequired,
                                    creator = event.creator,
                                    authorizer = event.approver,
                                    owner = event.owner,
                                    reason = event.reason)
    job.postedEvent = e

    # Send email
    try:
        messageText = f""" Your event {eventInfo.title} was approved by {event.approver.getUserNameString()} published successfully. Here are the links.
        Zoom Link ({result.zoomAccount}): {result.zoomLink}
        AN Share Link: {result.shareLink}
        AN Manage Link: {result.manageLink}
        Google Calendar Link: {result.gCalLink}"""
        EmailApi.sendEmailFromWebsiteAccount(
            toAddress=event.approver.email,
            subject=f"Published {eventInfo.title} event succesfully",
            messageText=messageText,
        )
        EmailApi.sendEmailFromWebsiteAccount(
            toAddress=event.creator.email,
            subject=f"Published {eventInfo.title} event succesfully",
            messageText=messageText,
        )
    except Exception as err:
        logger.error(
            "PublishEventJob: Failed to send confrimation email due to exception"
        )
        logger.exception(err)


# retries=0 is load-bearing: Action Network has no delete API, so a retry
# after a partial run can double-publish an event nobody can programmatically
# remove. Failures land in the job row for a human to triage instead.
@db_task(retries=0)
def publishEventJob(jobId):
    """Run one PublishJob end to end: rehydrate the EventInfo, publish through
    EventAutomationDriver, persist the outcome (PostedEvents / conflicts /
    error) back onto the job row for the polling status page."""
    try:
        job = PublishJob.objects.get(id=jobId)
    except PublishJob.DoesNotExist:
        logger.error("PublishEventJob: PublishJob %s does not exist, nothing to do", jobId)
        return
    job.status = PublishJob.Status.RUNNING
    job.startedAt = datetime.datetime.now(datetime.UTC)
    job.save()
    try:
        if job.eventInfo is None:
            logger.error("PublishEventJob: EventInfo record doesn't exist on job %s", jobId)
            raise TaskException(f"EventInfo record doesn't exist on job {jobId}")
        eventInfo : EventAutomationDriver.EventInfo | None = job.eventInfo.getEventInfoObject()
        if eventInfo is None:
            logger.error("PublishEventJob: Could not get event info object from event info record %s", job.eventInfo)
            raise TaskException(f"Could not get event info object from event info record {job.eventInfo}")

        if settings.DEMO_MODE:
            # The demo box has stubbed Zoom / Action Network / Google credentials
            # and no Selenium container, so a real publish can only fail. Skip it
            # and return a placeholder PUBLISHED result so the demo walks the full
            # happy path (spinner -> success page with links) without contacting
            # any external service or creating a real meeting. The short sleep
            # makes the spinner state visible; the real pipeline takes 15-30s.
            # Deliberately covers BOTH kinds: the old inline approve flow had no
            # demo path and would attempt (and fail) a real publish on the demo
            # box - stubbing both is strictly better for the demo.
            logger.info("PublishEventJob: DEMO_MODE is on, returning a stubbed result without publishing")
            time.sleep(2)
            if eventInfo.eventHost == EventAutomationDriver.EventHosts.AN:
                result = EventAutomationDriver.ANEventPublishResult(
                    type=EventAutomationDriver.EventPublishResult.ResultType.PUBLISHED,
                    zoomAccount="events@austindsa.org (demo)" if eventInfo.zoomRequired else "",
                    zoomLink="https://us02web.zoom.us/j/0000000000" if eventInfo.zoomRequired else "",
                    manageLink="https://actionnetwork.org/events/demo-event/manage",
                    shareLink="https://actionnetwork.org/events/demo-event",
                    gCalLink="https://calendar.google.com/calendar/u/0/r/eventedit",
                )
            elif eventInfo.eventHost == EventAutomationDriver.EventHosts.ST:
                result = EventAutomationDriver.STEventPublishResult(
                    type=EventAutomationDriver.EventPublishResult.ResultType.PUBLISHED,
                    zoomAccount="events@austindsa.org (demo)" if eventInfo.zoomRequired else "",
                    zoomLink="https://us02web.zoom.us/j/0000000000" if eventInfo.zoomRequired else "",
                    manageLink="https://actionnetwork.org/events/demo-event/manage",
                    shareLink="https://actionnetwork.org/events/demo-event",
                    gCalLink="https://calendar.google.com/calendar/u/0/r/eventedit",
                    eventId=100,
                    eventPageId=100
                )
            else:
                logger.error("PublishEventJob: Unxpected host type %s", eventInfo.eventHost)
                raise TaskException(f"Unexpected host type {eventInfo.eventHost}")
        else:
            logger.info("PublishEventJob: Attempting to publish event for job %s", jobId)
            if isinstance(eventInfo, EventAutomationDriver.ANEventInfo):
                result = EventAutomationDriver.publishEventAN(
                    eventInfo=eventInfo,
                    config=EventAutomationDriver.ANConfig(
                        zoomConfig=SecretManager.getZoomConfig(),
                        anConfig=SecretManager.getANAutomatorConfig(),
                        gCalConfig=SecretManager.getGCalConfig(),
                        ignoreResolveableConflicts=job.ignoreResolveableConflicts,
                        onlyCheckConflicts=False
                    ),
                )
            elif isinstance(eventInfo, EventAutomationDriver.STEventInfo):
                result = EventAutomationDriver.publishEventST(
                    eventInfo=eventInfo,
                    config=EventAutomationDriver.STConfig(
                        zoomConfig=SecretManager.getZoomConfig(),
                        stConfig=SecretManager.getSolidarityTechConfig(),
                        gCalConfig=SecretManager.getGCalConfig(),
                        ignoreResolveableConflicts=job.ignoreResolveableConflicts,
                        onlyCheckConflicts=False
                    ),
                )
            else:
                logger.error("PublishEventJob: Unxpected host type %s", eventInfo.eventHost)
                raise TaskException(f"Unexpected host type {eventInfo.eventHost}")

        if result.type == EventAutomationDriver.EventPublishResult.ResultType.PUBLISHED:
            logger.info("PublishEventJob: Event published successfully with result %s", str(result))
            if job.kind == PublishJob.Kind.DELEGATED:
                _finishDelegatedPublish(job, eventInfo, result)
            else:
                _finishDirectPublish(job, eventInfo, result)
            job.status = PublishJob.Status.PUBLISHED
        elif result.type == EventAutomationDriver.EventPublishResult.ResultType.UNRESOLVEABLE_CONFLICT:
            logger.info("PublishEventJob: Publish failed with unresolveable conflicts %s", str(result))
            job.conflicts = _serializeConflicts(result.conflicts)
            job.status = PublishJob.Status.UNRESOLVEABLE
        elif result.type == EventAutomationDriver.EventPublishResult.ResultType.CONFLICT:
            logger.info("PublishEventJob: Publish failed with resolveable conflicts %s", str(result))
            job.conflicts = _serializeConflicts(result.conflicts)
            job.status = PublishJob.Status.CONFLICT
        else:
            logger.error("PublishEventJob: Unexpected error when publishing event %s", str(result))
            job.errorMessage = "".join(result.errorStr or [])
            job.status = PublishJob.Status.FAILED
    except Exception:
        logger.exception("PublishEventJob: Unexpected exception publishing job %s", jobId)
        job.status = PublishJob.Status.FAILED
        job.errorMessage = traceback.format_exc()
    job.finishedAt = datetime.datetime.now(datetime.UTC)
    job.save()
