"""tools.EventAutomation.eventText: composing what actually goes out to Action
Network and Google Calendar, from the raw text a user submitted.

This is the round-trip test the CRUD plan calls "the single most valuable
test in the feature" (PLAN.md S4.1 / cross-cutting tests list): PostedEvents
stores RAW instructions/description, but AN and gCal hold COMPOSED text with
a Zoom line and an RSVP line prepended. An update that pushes the raw fields
verbatim silently deletes both links from the live entries. These tests pin
the exact composed output (so the refactor out of EventAutomationDriver is
provably byte-identical to the inline f-strings it replaced) and then prove
the property that matters: editing the raw body, or the Zoom link changing
under a reschedule, recomposes correctly - while a naive verbatim push does
not.
"""
from django.test import TestCase

from tools.EventAutomation import eventText


class ComposeInstructionsExactOutputTests(TestCase):
    """Pin composeInstructions byte-for-byte against the original inline
    f-string it replaced in EventAutomationDriver.publishEvent - including the
    odd `\\n\\n ` spacing, which is already live in Action Network for every
    previously published event and must not shift under this refactor."""

    def test_matches_the_original_fstring_when_zoom_is_required(self):
        zoomLink = "https://us02web.zoom.us/j/89227431105?pwd=Zm9vYmFy"
        rawInstructions = "Look for the red banner"
        original = f"Zoom: {zoomLink} \n\n {rawInstructions}"  # the exact expression EventAutomationDriver used to build inline
        self.assertEqual(
            eventText.composeInstructions(rawInstructions, zoomLink, zoomRequired=True),
            original,
        )

    def test_zoom_required_false_returns_the_raw_instructions_completely_unchanged(self):
        # No zoomLink exists for an in-person-only event; the original code
        # took the `else eventInfo.instructions` branch with no wrapping at all.
        rawInstructions = "Meet outside the north entrance"
        self.assertEqual(
            eventText.composeInstructions(rawInstructions, zoomLink=None, zoomRequired=False),
            rawInstructions,
        )
        self.assertNotIn("Zoom:", eventText.composeInstructions(rawInstructions, None, False))


class ComposeDescriptionExactOutputTests(TestCase):
    def test_matches_the_original_fstring(self):
        rsvpLink = "https://actionnetwork.org/events/reading-group"
        rawDescription = "Chapter reading group"
        original = f'RSVP: <a href="{rsvpLink}">{rsvpLink}</a> \n\n {rawDescription}'  # the exact expression the driver used to build inline
        self.assertEqual(
            eventText.composeDescription(rawDescription, rsvpLink),
            original,
        )

    def test_description_wrapper_is_unconditional_unlike_instructions(self):
        # Unlike instructions, description has no zoomRequired branch at all in
        # the original driver code - AN is always the RSVP path.
        rsvpLink = "https://actionnetwork.org/events/x"
        composed = eventText.composeDescription("", rsvpLink)
        self.assertTrue(composed.startswith(f'RSVP: <a href="{rsvpLink}">'))


class NaiveVerbatimPushWouldLoseBothLinksTests(TestCase):
    """The failure mode this module exists to prevent: an update that reads
    PostedEvents.instructions / .description and pushes them straight to AN /
    gCal, instead of recomposing, sends text with no Zoom link and no RSVP
    link at all."""

    def test_raw_fields_alone_never_carry_either_link(self):
        zoomLink = "https://us02web.zoom.us/j/123"
        rsvpLink = "https://an.example/share"
        rawInstructions = "Wear your union pin"
        rawDescription = "Come hang out"

        # What an update MUST send.
        composedInstructions = eventText.composeInstructions(rawInstructions, zoomLink, zoomRequired=True)
        composedDescription = eventText.composeDescription(rawDescription, rsvpLink)
        self.assertIn(zoomLink, composedInstructions)
        self.assertIn(rsvpLink, composedDescription)

        # What a naive "push the stored raw field verbatim" update would send
        # instead - exactly the silent data loss the plan flags as the
        # highest-severity trap in the feature.
        self.assertNotIn(zoomLink, rawInstructions)
        self.assertNotIn(rsvpLink, rawDescription)


class EditingRawBodyPreservesLinksAfterRecompositionTests(TestCase):
    def test_editing_only_the_raw_instructions_keeps_the_zoom_line_intact(self):
        zoomLink = "https://us02web.zoom.us/j/555"
        originalRaw = "Meet in the lobby."
        editedRaw = "Meet in the lobby. Park in the garage after 6pm."

        before = eventText.composeInstructions(originalRaw, zoomLink, zoomRequired=True)
        after = eventText.composeInstructions(editedRaw, zoomLink, zoomRequired=True)

        self.assertIn(zoomLink, before)
        self.assertIn(zoomLink, after)
        # The body changed; the Zoom line - and only the Zoom line - is what stayed fixed.
        self.assertNotEqual(before, after)
        self.assertTrue(after.startswith(f"Zoom: {zoomLink} \n\n "))
        self.assertIn(editedRaw, after)

    def test_editing_only_the_raw_description_keeps_the_rsvp_line_intact(self):
        rsvpLink = "https://actionnetwork.org/events/reading-group"
        originalRaw = "Bring a folding chair."
        editedRaw = "Bring a folding chair and a snack to share."

        before = eventText.composeDescription(originalRaw, rsvpLink)
        after = eventText.composeDescription(editedRaw, rsvpLink)

        self.assertIn(rsvpLink, before)
        self.assertIn(rsvpLink, after)
        self.assertNotEqual(before, after)
        self.assertTrue(after.startswith(f'RSVP: <a href="{rsvpLink}">{rsvpLink}</a> \n\n '))
        self.assertIn(editedRaw, after)


class RescheduleChangesTheZoomAccountAndJoinLinkTests(TestCase):
    """S4.4b: rescheduling can force the meeting onto a different Zoom
    account, changing the join URL. Recomposition must carry whichever link is
    CURRENT at the time of the call - never a value cached from before the
    reschedule - and the old link must not survive anywhere in the new text."""

    def test_recomposing_with_the_new_link_drops_the_old_link_entirely(self):
        rawInstructions = "Bring your own headphones."
        oldLink = "https://us02web.zoom.us/j/111111111"
        newLink = "https://us02web.zoom.us/j/222222222"

        composedBefore = eventText.composeInstructions(rawInstructions, oldLink, zoomRequired=True)
        composedAfter = eventText.composeInstructions(rawInstructions, newLink, zoomRequired=True)

        self.assertIn(oldLink, composedBefore)
        self.assertIn(newLink, composedAfter)
        self.assertNotIn(oldLink, composedAfter)  # the old link must not be stranded in the recomposed text
        self.assertNotIn(newLink, composedBefore)


class RawTextThatAlreadyLooksComposedIsNotDoubleWrappedOrManagledTests(TestCase):
    """These functions do not parse or understand the raw text - they only
    ever prepend one line. Proving that matters here: if a user's own raw
    instructions happen to already contain the words "Zoom:" or a URL (their
    own flavor text, or text left over from before this feature existed),
    composing must not detect it, strip it, merge it, or otherwise mangle it -
    it just gets a second, real Zoom line placed in front, once."""

    def test_raw_text_containing_its_own_zoom_line_is_left_untouched_after_the_real_one(self):
        zoomLink = "https://us02web.zoom.us/j/999999999"
        rawInstructions = "Zoom: ask the front desk for the real link.\nWe don't post it publicly."

        composed = eventText.composeInstructions(rawInstructions, zoomLink, zoomRequired=True)

        self.assertEqual(composed, f"Zoom: {zoomLink} \n\n {rawInstructions}")
        # Exactly one instance of the real link - no accidental duplication.
        self.assertEqual(composed.count(zoomLink), 1)
        # The user's own "Zoom:" text is preserved verbatim, not stripped or merged.
        self.assertIn("ask the front desk for the real link", composed)

    def test_raw_text_containing_a_bare_url_is_not_mistaken_for_the_zoom_link(self):
        zoomLink = "https://us02web.zoom.us/j/123123123"
        rawInstructions = "See our flyer at https://actionnetwork.org/events/other-event for details."

        composed = eventText.composeInstructions(rawInstructions, zoomLink, zoomRequired=True)

        self.assertEqual(composed, f"Zoom: {zoomLink} \n\n {rawInstructions}")
        self.assertIn("https://actionnetwork.org/events/other-event", composed)
        self.assertIn(zoomLink, composed)

    def test_raw_description_already_containing_an_rsvp_line_is_left_untouched_after_the_real_one(self):
        rsvpLink = "https://actionnetwork.org/events/reading-group"
        rawDescription = 'RSVP: <a href="https://old-broken-link.example">click here</a> (outdated, ignore)'

        composed = eventText.composeDescription(rawDescription, rsvpLink)

        self.assertEqual(
            composed,
            f'RSVP: <a href="{rsvpLink}">{rsvpLink}</a> \n\n {rawDescription}',
        )
        self.assertIn("outdated, ignore", composed)
