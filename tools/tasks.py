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

import pytz
from django.core.management import call_command
from huey import crontab
from huey.contrib.djhuey import db_periodic_task, db_task

import settings

from . import permissions
from .EmailApi import EmailApi
from .EventAutomation import EventAutomationDriver
from .SecretManager import SecretManager
from .models import DelegatedEvents, PostedEvents, PublishJob, User
from .timezones import DateTimeWithAcceptedTimeZone

logger = logging.getLogger(__name__)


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
        if e.code:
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


def _rehydrateEventInfo(payload: dict) -> EventAutomationDriver.EventInfo:
    """Rebuild the EventInfo serialized by eventViews._buildEventPayload.

    startIso/endIso are the literal LOCAL WALL time (naive ISO) and "timezone"
    is the accepted IANA zone name."""
    startDt = DateTimeWithAcceptedTimeZone.fromWallIso(
        payload["startIso"], payload["timezone"]
    )
    endDt = DateTimeWithAcceptedTimeZone.fromWallIso(
        payload["endIso"], payload["timezone"]
    )
    return EventAutomationDriver.EventInfo(
        title=payload["title"],
        eventType=payload["eventType"],
        start=startDt,
        end=endDt,
        locationName=payload["locationName"],
        streetAddress=payload["streetAddress"],
        city=payload["city"],
        state=payload["state"],
        zip=payload["zip"],
        description=payload["description"],
        instructions=payload["instructions"],
        country=payload["country"],
        zoomRequired=payload["zoomRequired"],
    )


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
                                    timezone = job.payload["timezone"],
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
                                    anManageLink = result.anManageLink if result.anManageLink is not None else "",
                                    anShareLink = result.anShareLink if result.anShareLink is not None else "",
                                    gCalLink = result.gCalLink if result.gCalLink is not None else "",
                                    zoomLink = result.zoomLink if result.zoomLink is not None else "",
                                    zoomAccount = result.zoomAccount if result.zoomAccount is not None else "",
                                    zoomRequired = eventInfo.zoomRequired,
                                    eventType = eventInfo.eventType,
                                    zoomMeetingId = result.zoomMeetingId,
                                    gCalEventId = result.gCalEventId,
                                    creator = job.creator,
                                    authorizer = job.creator,
                                    owner = job.owner,
                                    reason = "Created by approved authorizer")
    job.postedEvent = e

    # Send email
    # TODO: SMTP email is broken
    try:
        messageText = f""" Your event {eventInfo.title} was published successfully. Here are the links.
        Zoom Link ({result.zoomAccount}): {result.zoomLink}
        AN Share Link: {result.anShareLink}
        AN Manage Link: {result.anManageLink}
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
    approver = User.objects.get(id=job.payload["approverId"])
    reason = job.payload["reason"]
    utcNow = datetime.datetime.now(datetime.UTC)
    event.status = DelegatedEvents.Status.APPROVED
    event.approver = approver
    event.dateReviewed = utcNow
    event.reason = reason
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
                                    anManageLink = result.anManageLink if result.anManageLink is not None else "",
                                    anShareLink = result.anShareLink if result.anShareLink is not None else "",
                                    gCalLink = result.gCalLink if result.gCalLink is not None else "",
                                    zoomLink = result.zoomLink if result.zoomLink is not None else "",
                                    zoomAccount = result.zoomAccount if result.zoomAccount is not None else "",
                                    zoomRequired = eventInfo.zoomRequired,
                                    # eventInfo, not event - this records what was
                                    # actually published, matching zoomRequired above.
                                    eventType = eventInfo.eventType,
                                    zoomMeetingId = result.zoomMeetingId,
                                    gCalEventId = result.gCalEventId,
                                    creator = event.creator,
                                    authorizer = approver,
                                    owner = event.owner,
                                    reason = reason)
    job.postedEvent = e

    # Send email
    try:
        messageText = f""" Your event {eventInfo.title} was approved by {approver.getUserNameString()} published successfully. Here are the links.
        Zoom Link ({result.zoomAccount}): {result.zoomLink}
        AN Share Link: {result.anShareLink}
        AN Manage Link: {result.anManageLink}
        Google Calendar Link: {result.gCalLink}"""
        EmailApi.sendEmailFromWebsiteAccount(
            toAddress=approver.email,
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


def _userCanActOnPostedEvent(user, postedEvent, requiredPerm: str) -> bool:
    """The two-layer check for acting on an already-published event: a Django
    permission gates the ACTION, EventOwners.authorizers gates WHICH event.

    Plus the requester-edit rule (Full CRUD on Events plan §4.6, decided): the
    original delegated requester may act on their own event even without
    being an owner authorizer. For a delegated event, PostedEvents.creator is
    already the requester and .authorizer the approver
    (tasks._finishDelegatedPublish) - no new FK needed.

    Applied identically to UPDATE (editEvent) and CANCEL (cancelEvent): the
    plan states this rule for "a delegated event" generically and does not
    carve cancel out, so until told otherwise this treats them the same.
    """
    if postedEvent is None:
        return False
    if not user.has_perm(requiredPerm):
        return False
    if postedEvent.creator_id == user.id:
        return True
    if postedEvent.owner is None:
        return False
    return postedEvent.owner.authorizers.filter(id=user.id).exists()


def _revalidateJobAuthorization(job: PublishJob) -> bool:
    """Defense-in-depth re-check of authorization at RUN time, not just at
    enqueue time.

    UPDATE and CANCEL jobs are gated by editEvent/cancelEvent plus
    _userCanActOnPostedEvent, never by PUBLISH_EVENT - that was the trap this
    function exists to close (a non-DELEGATED, non-DIRECT kind falling
    through to the wrong permission).

    DELEGATED and DIRECT branches are included here for completeness (and so
    this function is ready to be wired in for them later), but publishEventJob
    below deliberately does NOT call this for those two kinds yet: they
    already have a synchronous, freshly-checked authorization gate in
    eventViews.py at enqueue time, and retrofitting a second, stricter check
    into the worker itself is a behavior change to well-tested, pinned code
    this task does not touch (see tools/tests/test_publish_task.py, which
    creates DIRECT/DELEGATED jobs for creators with no owner-authorizer
    relationship at all). Only the new UPDATE/CANCEL code paths - which have
    no eventViews.py enqueue-time check yet (that's Phase 5 UI) - call this.
    """
    creator = job.creator
    if creator is None:
        return False
    if job.kind == PublishJob.Kind.UPDATE:
        return _userCanActOnPostedEvent(creator, job.postedEvent, permissions.EDIT_EVENT)
    if job.kind == PublishJob.Kind.CANCEL:
        return _userCanActOnPostedEvent(creator, job.postedEvent, permissions.CANCEL_EVENT)
    if job.kind == PublishJob.Kind.DELEGATED:
        return (
            creator.has_perm(permissions.APPROVE_DELEGATED_EVENT)
            and job.owner is not None
            and job.owner.authorizers.filter(id=creator.id).exists()
        )
    # DIRECT (and any future kind that isn't one of the above) falls through
    # to the plain publish check.
    return (
        creator.has_perm(permissions.PUBLISH_EVENT)
        and job.owner is not None
        and job.owner.authorizers.filter(id=creator.id).exists()
    )


def _finishUpdate(job: PublishJob, event: PostedEvents, eventInfo) -> None:
    """Mutate the existing PostedEvents row for a successful UPDATE.

    Unlike _finishDirectPublish/_finishDelegatedPublish, this never creates a
    new row - the whole point of an edit. Pure Django, so it is fully
    testable ahead of the Phase 4 driver call (AN Selenium update) that will
    eventually precede it. NOT handled here (both Phase 4, per the plan): the
    §4.1 recomposition of the AN/gCal text wrappers around the raw fields
    below, and the §4.4b Zoom-account-move / join-link-change cascade.

    Deliberately does NOT touch eventType or zoomRequired, even though
    eventInfo (rehydrated from the same EventInfo-shaped payload publish
    uses) carries both: plan §4.4 puts them out of v1 scope on purpose -
    changing either is a create/delete wearing an edit's clothing (switching
    to hybrid means minting a Zoom meeting that never existed; switching away
    means deleting one and stripping the link from AN/gCal). Leaving the
    stored value alone here is what keeps that decision enforced once a real
    edit form exists, even though this payload shape happens to carry the
    fields.
    """
    event.title = eventInfo.title
    event.start = eventInfo.start.utc()
    event.end = eventInfo.end.utc()
    event.timezone = job.payload["timezone"]
    event.locationName = eventInfo.locationName
    event.streetAddress = eventInfo.streetAddress
    event.city = eventInfo.city
    event.state = eventInfo.state
    event.zip = eventInfo.zip
    event.country = eventInfo.country
    event.description = eventInfo.description
    event.instructions = eventInfo.instructions
    # save() bumps updatedAt (auto_now=True) - the honest "last edited" stamp
    # the detail page (Phase 5) will show.
    event.save()
    job.postedEvent = event


def _finishCancel(job: PublishJob, event: PostedEvents) -> None:
    """Mutate the existing PostedEvents row for a successful CANCEL: flip
    status and let save() bump updatedAt. Cancel is not an edit - every other
    field is left exactly as it was."""
    event.status = PostedEvents.Status.CANCELLED
    event.save()
    job.postedEvent = event


def _finishDemoEditOrCancel(job: PublishJob, payload: dict) -> None:
    """DEMO_MODE stub for UPDATE/CANCEL, mirroring the PUBLISHED stub in
    publishEventJob below: mutate the existing PostedEvents row so the status
    page can walk the full happy path without touching Zoom/AN/gCal. Given
    Phase 4 (the real AN Selenium update/cancel work) is blocked on spikes,
    this demo path is - for now - the only path that runs either kind
    end-to-end; that is fine and correct, not a shortcut.

    Records every system OK, except Zoom is SKIPPED when the event doesn't
    require it - there is nothing to partially fail on the demo box, so
    PENDING/FAILED never appear here.
    """
    event = job.postedEvent
    if event is None:
        raise Exception(
            f"PublishEventJob: {job.getKindAsString()} job has no postedEvent to mutate"
        )

    for system in PublishJob.SYSTEMS:
        skipZoom = system == PublishJob.SYSTEM_ZOOM and not event.zoomRequired
        job.setSystemOutcome(
            system,
            PublishJob.SystemOutcomeStatus.SKIPPED if skipZoom else PublishJob.SystemOutcomeStatus.OK,
        )

    if job.kind == PublishJob.Kind.CANCEL:
        _finishCancel(job, event)
    else:
        eventInfo = _rehydrateEventInfo(payload)
        _finishUpdate(job, event, eventInfo)


def _runEditOrCancel(job: PublishJob, payload: dict) -> None:
    """Run one UPDATE or CANCEL job. Sets job.status directly rather than
    returning a Result - there is no EventAutomationDriver function for either
    kind yet (that's Phase 4), so there is no Result to translate.
    """
    if not _revalidateJobAuthorization(job):
        logger.error(
            "PublishEventJob: Job %s (%s) failed authorization re-check at run time",
            job.id, job.getKindAsString(),
        )
        job.status = PublishJob.Status.FAILED
        job.errorMessage = (
            "Authorization check failed: you no longer have permission to "
            "perform this action on this event."
        )
        return

    if settings.DEMO_MODE:
        # See the PUBLISHED branch below for why DEMO_MODE is handled inside
        # the task rather than by not enqueueing at all - same reasoning
        # applies here, and matters MORE for these two kinds: without this
        # stub, an UPDATE or CANCEL job on the demo box would attempt real
        # Selenium against the real Action Network, exactly the bug the
        # original publish stub was added to prevent.
        logger.info(
            "PublishEventJob: DEMO_MODE is on for %s job %s, returning a stubbed "
            "result without touching AN/Zoom/gCal", job.getKindAsString(), job.id,
        )
        time.sleep(2)
        _finishDemoEditOrCancel(job, payload)
        job.status = PublishJob.Status.PUBLISHED
        return

    # Phase 4 (the AN Selenium update/cancel page objects) is blocked on
    # spikes S2/S3, which need a human driving the real AN UI - see the Echo
    # "Full CRUD on Events" plan §6 Phase 4 and EventAutomation/CLAUDE.md.
    # There is no updateEvent/cancelEvent function on EventAutomationDriver to
    # call yet, and inventing one here would be exactly the fake stub this
    # task was told not to build. Stop cleanly and honestly instead: a real,
    # non-demo UPDATE/CANCEL job fails loudly with a traceback that names the
    # blocking phase, rather than silently doing nothing or doing something
    # invented.
    raise NotImplementedError(
        f"PublishEventJob: real {job.getKindAsString()} publishing is not "
        "implemented yet - blocked on Phase 4 (AN Selenium update/cancel page "
        "objects) of the Echo 'Full CRUD on Events' plan."
    )


# retries=0 is load-bearing for every kind, but the REASON differs by kind:
# - PUBLISH (DIRECT/DELEGATED): Action Network has no delete API, so a retry
#   after a partial run can double-publish an event nobody can
#   programmatically remove.
# - UPDATE/CANCEL: the risk isn't double-publish (edits are largely
#   idempotent - re-running one should converge, not duplicate anything), it's
#   the single Chrome session (one Huey worker on purpose, so Selenium runs
#   are serialized) and the per-system retry this plan calls for (§4.3) being
#   a deliberate, human-triggered re-run of ONE failed system, not an
#   automatic Huey retry of the whole job.
# Either way: failures land in the job row for a human to triage instead of
# Huey silently retrying.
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
        payload = job.payload
        # Refuse a schema we don't understand - failing loudly here beats
        # publishing garbage from a payload written by different code. Each
        # kind is checked against its OWN version counter (plan §5.2) via
        # expectedPayloadVersion - UPDATE/CANCEL don't share DIRECT/DELEGATED's
        # PAYLOAD_VERSION history.
        expectedVersion = PublishJob.expectedPayloadVersion(job.kind)
        if payload.get("payloadVersion") != expectedVersion:
            raise Exception(
                f"PublishEventJob: Unsupported payload version {payload.get('payloadVersion')!r} "
                f"(expected {expectedVersion})"
            )

        if job.kind in (PublishJob.Kind.UPDATE, PublishJob.Kind.CANCEL):
            _runEditOrCancel(job, payload)
            job.finishedAt = datetime.datetime.now(datetime.UTC)
            job.save()
            return

        eventInfo = _rehydrateEventInfo(payload)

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
            result = EventAutomationDriver.Result(
                type=EventAutomationDriver.Result.ResultType.PUBLISHED,
                zoomAccount="events@austindsa.org (demo)" if eventInfo.zoomRequired else "",
                zoomLink="https://us02web.zoom.us/j/0000000000" if eventInfo.zoomRequired else "",
                anManageLink="https://actionnetwork.org/events/demo-event/manage",
                anShareLink="https://actionnetwork.org/events/demo-event",
                gCalLink="https://calendar.google.com/calendar/u/0/r/eventedit",
                # Placeholder ids so demo rows are shaped like real ones. They
                # point at nothing, so the backfill migration and any future edit
                # path must keep treating demo rows as underivable rather than
                # trying to act on these.
                zoomMeetingId="0000000000" if eventInfo.zoomRequired else None,
                gCalEventId="demoevent0000000000000000",
            )
        else:
            logger.info("PublishEventJob: Attempting to publish event for job %s", jobId)
            result = EventAutomationDriver.publishEvent(
                eventInfo=eventInfo,
                config=EventAutomationDriver.Config(
                    zoomConfig=SecretManager.getZoomConfig(),
                    anConfig=SecretManager.getANAutomatorConfig(),
                    gCalConfig=SecretManager.getGCalConfig(),
                    ignoreResolveableConflicts=payload["ignoreResolveableConflicts"],
                ),
            )

        if result.type == EventAutomationDriver.Result.ResultType.PUBLISHED:
            logger.info("PublishEventJob: Event published successfully with result %s", str(result))
            if job.kind == PublishJob.Kind.DELEGATED:
                _finishDelegatedPublish(job, eventInfo, result)
            else:
                _finishDirectPublish(job, eventInfo, result)
            job.status = PublishJob.Status.PUBLISHED
        elif result.type == EventAutomationDriver.Result.ResultType.UNRESOLVEABLE_CONFLICT:
            logger.info("PublishEventJob: Publish failed with unresolveable conflicts %s", str(result))
            job.conflicts = _serializeConflicts(result.conflicts)
            job.status = PublishJob.Status.UNRESOLVEABLE
        elif result.type == EventAutomationDriver.Result.ResultType.CONFLICT:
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
