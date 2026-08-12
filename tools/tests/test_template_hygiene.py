"""Static checks over the template sources themselves.

These do not render anything - they read the .html files - because the failure
they guard against is invisible to a normal view test unless that specific page
happens to be covered. A leaked comment renders as ordinary text in the middle
of the page: nothing errors, nothing logs, and the template still "works".
"""

import pathlib

from django.test import SimpleTestCase

TEMPLATE_ROOT = pathlib.Path(__file__).resolve().parent.parent / "templates"


def templateFiles() -> list[pathlib.Path]:
    return sorted(TEMPLATE_ROOT.rglob("*.html"))


class ShortCommentTagIsSingleLineTests(SimpleTestCase):
    """Django's short comment tag does not span lines.

    An unclosed one is not an error - the parser only treats it as a comment
    when the closing marker is on the same line, so a multi-line one is emitted
    to the page verbatim, braces and all. Both event-create templates shipped
    that way: the note explaining why help_text is rendered was printed above
    every single field on the form. Use the block comment tag for anything that
    wraps.
    """

    def test_no_template_opens_a_short_comment_it_does_not_close_on_that_line(self):
        offenders = []
        for template in templateFiles():
            for number, line in enumerate(template.read_text(encoding="utf-8").splitlines(), start=1):
                start = line.find("{#")
                if start != -1 and "#}" not in line[start:]:
                    offenders.append(f"{template.relative_to(TEMPLATE_ROOT)}:{number}: {line.strip()}")
        self.assertEqual(
            offenders,
            [],
            "Multi-line short comment(s) - these render to the page as literal "
            "text. Use the block comment tag instead:\n" + "\n".join(offenders),
        )

    def test_no_template_closes_a_short_comment_it_never_opened(self):
        """The other half of the same mistake: the trailing line of a wrapped
        comment, left behind after only the opening line was converted."""
        offenders = []
        for template in templateFiles():
            for number, line in enumerate(template.read_text(encoding="utf-8").splitlines(), start=1):
                end = line.find("#}")
                if end != -1 and "{#" not in line[:end + 2]:
                    offenders.append(f"{template.relative_to(TEMPLATE_ROOT)}:{number}: {line.strip()}")
        self.assertEqual(offenders, [], "Orphaned comment close(s):\n" + "\n".join(offenders))

    def test_the_check_actually_reads_templates(self):
        """A guard against the two tests above passing because the glob broke
        and they swept an empty list."""
        found = templateFiles()
        self.assertGreater(len(found), 10, f"only found {len(found)} templates under {TEMPLATE_ROOT}")


class StylesheetIsCacheBustedTests(SimpleTestCase):
    """The compiled stylesheet must never be linked with a bare {% static %}.

    That URL is byte-identical across deploys, and nothing here sends a
    Cache-Control header for it, so a browser keeps its stored copy and new
    rules simply do not apply. The symptom is indistinguishable from a broken
    rule: correct markup, correct file on the server, unstyled element in the
    browser.
    """

    def test_no_template_links_output_css_without_a_version(self):
        offenders = []
        for template in templateFiles():
            for number, line in enumerate(template.read_text(encoding="utf-8").splitlines(), start=1):
                if "output.css" not in line or "<link" not in line:
                    continue
                if "versionedStatic" not in line:
                    offenders.append(f"{template.relative_to(TEMPLATE_ROOT)}:{number}: {line.strip()}")
        self.assertEqual(
            offenders,
            [],
            "Stylesheet linked without cache busting - use "
            "{% versionedStatic 'css/output.css' %}:\n" + "\n".join(offenders),
        )

    def test_every_template_that_links_the_stylesheet_loads_the_tag_library(self):
        """{% versionedStatic %} without {% load static_tags %} is a
        TemplateSyntaxError at render time, not import time - so a page can
        ship broken if no test renders it."""
        offenders = []
        for template in templateFiles():
            source = template.read_text(encoding="utf-8")
            if "versionedStatic" in source and "{% load static_tags %}" not in source:
                offenders.append(str(template.relative_to(TEMPLATE_ROOT)))
        self.assertEqual(offenders, [], "Missing {% load static_tags %}:\n" + "\n".join(offenders))

    def test_the_check_actually_finds_the_stylesheet_links(self):
        """Both checks above pass trivially if the marker string ever changes."""
        linking = [t for t in templateFiles() if "output.css" in t.read_text(encoding="utf-8")]
        self.assertGreaterEqual(
            len(linking), 2, f"expected base.html and tree.html to link output.css, found {linking}"
        )
