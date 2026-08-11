"""Recover Zoom / Google Calendar ids for events published before we kept them.

The publish path stored only human-facing links. Those are enough to show
someone the event but not to update or cancel it, so every pre-existing row
needs its ids derived from the links it does have (see tools/remoteIds.py).

Deliberately partial. Rows we cannot derive keep NULL ids, which the edit UI
reads as "this event cannot be edited" - the correct outcome. Guessing an id
would point an update or a cancel at the wrong remote object, which is far worse
than refusing.

Two populations are skipped on purpose:

- Demo-box rows. The DEMO_MODE stub writes placeholder links that parse into
  perfectly well-formed ids pointing at nothing real.
- zoomRequired=False rows. No meeting was ever created, so a null Zoom id is the
  truth rather than a gap.

eventType is NOT backfilled per-row here; the schema migration's HYBRID default
already applied it. That default is a guess and will be wrong for in-person-only
events - correcting those needs a human who knows which is which.
"""

from django.db import migrations

from tools.remoteIds import gCalEventIdFromHtmlLink, zoomMeetingIdFromJoinUrl


# The DEMO_MODE stub's AN links are the reliable tell: the Zoom and gCal
# placeholders it writes are shaped exactly like real ones.
DEMO_MARKER = "/events/demo-event"


def backfillRemoteIds(apps, schemaEditor):
    PostedEvents = apps.get_model("tools", "PostedEvents")

    for event in PostedEvents.objects.all().iterator():
        if DEMO_MARKER in (event.anManageLink or "") or DEMO_MARKER in (event.anShareLink or ""):
            continue

        changed = []
        if event.zoomRequired:
            zoomId = zoomMeetingIdFromJoinUrl(event.zoomLink)
            if zoomId is not None:
                event.zoomMeetingId = zoomId
                changed.append("zoomMeetingId")

        gCalId = gCalEventIdFromHtmlLink(event.gCalLink)
        if gCalId is not None:
            event.gCalEventId = gCalId
            changed.append("gCalEventId")

        if changed:
            event.save(update_fields=changed)


def clearRemoteIds(apps, schemaEditor):
    PostedEvents = apps.get_model("tools", "PostedEvents")
    PostedEvents.objects.update(zoomMeetingId=None, gCalEventId=None)


class Migration(migrations.Migration):

    dependencies = [
        ("tools", "0011_postedevents_eventtype_postedevents_gcaleventid_and_more"),
    ]

    operations = [
        migrations.RunPython(backfillRemoteIds, clearRemoteIds),
    ]
