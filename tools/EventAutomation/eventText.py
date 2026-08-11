"""Composing the text Echo actually sends to Action Network and Google
Calendar, out of the RAW text a user typed into the event form.

`PostedEvents` stores the raw, unwrapped `instructions` / `description` the
user submitted - not what went out over the wire. At publish time
`EventAutomationDriver.publishEvent` prepends a "Zoom: <link>" line onto the
instructions (only when a Zoom meeting was actually created for the event)
and an "RSVP: <link>" line onto the description, before handing them to the
Action Network Selenium flow and the Google Calendar API.

This split is the highest-severity trap called out in the Echo CRUD plan
(`.claude-work/plans/echo-event-crud/PLAN.md` S4.1): a future update that
pushes `PostedEvents.instructions` / `.description` straight to AN/gCal,
without recomposing, silently deletes the Zoom line and the RSVP line from
the live entries - and there is no drift detection to ever catch it (Cam's
decision 4). The fix is that recomposition is not optional plumbing bolted
onto the update path; it is the ONLY way these two fields are ever built, for
create and for update alike, and both paths go through the two functions
below.

Design note on where the "raw" half comes from (the decomposition question):
these functions recompose FROM THE RAW TEXT ALREADY STORED on `PostedEvents`,
never by parsing a prefix back off the composed text that's live on AN/gCal.
That is deliberate - the raw field is exact and cheap; scraping a "Zoom: ..."
prefix off composed text is fragile (it breaks the moment the composed format
changes, or if a user's own raw text happens to start with the same words).
The cost of that choice: if the stored raw text and what's actually live on
AN/gCal have ever diverged - a step failed halfway through a previous publish,
or an update wrote through partially - recomposing from the stored raw field
will silently overwrite the drift rather than reconcile it. There is no drift
detection in this feature by explicit decision (Cam, 2026-08-11), so that risk
is accepted, not mitigated.

Both functions are pure and total: no I/O, no exceptions, and deliberately
NOT "smart" about the raw text's contents (see the double-wrap tests) - they
do not try to detect or strip a link the user already put in their own text.
Do not "clean up" the odd `\n\n ` spacing or the trailing space after the
link: that exact string already lives in Action Network and Google Calendar
for every previously published event, and changing the format here changes
what a future update writes for all of them.
"""


def composeInstructions(rawInstructions: str, zoomLink: str | None, zoomRequired: bool) -> str:
    """Build the text sent to Action Network as the event's attendee
    instructions.

    Prepends a "Zoom: <link>" line ahead of the user's raw instructions only
    when the event actually has a Zoom meeting (`zoomRequired`); otherwise the
    raw instructions pass through completely unchanged, with no Zoom line at
    all - there is nothing to link to.
    """
    if zoomRequired:
        return f"Zoom: {zoomLink} \n\n {rawInstructions}"
    return rawInstructions


def composeDescription(rawDescription: str, rsvpLink: str) -> str:
    """Build the text sent to Google Calendar as the event description.

    Always prepends an "RSVP: <link>" line - Action Network is the RSVP path
    regardless of whether the event needs Zoom, so unlike instructions this
    has no un-wrapped case.
    """
    return f'RSVP: <a href="{rsvpLink}">{rsvpLink}</a> \n\n {rawDescription}'
