"""The {% versionedStatic %} tag.

Guards the one property that matters: the stylesheet URL changes when the
stylesheet changes. Without it a browser serves its cached copy after a deploy
and every new rule is silently absent, which reads as a CSS bug rather than a
caching one.
"""

import hashlib
import re

from django.contrib.staticfiles import finders
from django.template import Context, Template
from django.test import SimpleTestCase, TestCase, override_settings

from tools.templatetags import static_tags

VERSION_QUERY = re.compile(r"\?v=([0-9a-f]{12})$")


def renderTag(path: str) -> str:
    return Template(
        "{%% load static_tags %%}{%% versionedStatic '%s' %%}" % path
    ).render(Context())


class VersionedStaticTagTests(SimpleTestCase):
    def setUp(self):
        # The tag memoizes per process; a leftover entry would let a test pass
        # on another test's fingerprint.
        static_tags._fingerprints.clear()

    def test_the_stylesheet_url_carries_a_version(self):
        url = renderTag("css/output.css")
        self.assertRegex(url, r"^/static/css/output\.css\?v=[0-9a-f]{12}$")

    def test_the_version_is_the_hash_of_the_file_contents(self):
        """Content, not mtime: a no-op rebuild or a fresh checkout must not
        invalidate an asset whose bytes did not change."""
        absolutePath = finders.find("css/output.css")
        self.assertIsNotNone(absolutePath, "css/output.css is not on the static path")
        with open(absolutePath, "rb") as handle:
            expected = hashlib.sha256(handle.read()).hexdigest()[:12]

        match = VERSION_QUERY.search(renderTag("css/output.css"))
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), expected)

    def test_different_files_get_different_versions(self):
        stylesheet = VERSION_QUERY.search(renderTag("css/output.css"))
        other = VERSION_QUERY.search(renderTag("css/custom.css"))
        self.assertIsNotNone(stylesheet)
        self.assertIsNotNone(other)
        self.assertNotEqual(stylesheet.group(1), other.group(1))

    def test_a_missing_file_still_renders_a_usable_url(self):
        """A fingerprint that cannot be computed is a caching problem. It must
        never take a page down with it."""
        url = renderTag("css/there-is-no-such-file.css")
        self.assertEqual(url, "/static/css/there-is-no-such-file.css")

    def test_a_missing_file_is_not_re_read_on_every_render(self):
        renderTag("css/there-is-no-such-file.css")
        self.assertIn("css/there-is-no-such-file.css", static_tags._fingerprints)

    @override_settings(DEBUG=True)
    def test_debug_does_not_memoize_so_a_local_rebuild_shows_up(self):
        """Under runserver the whole point is to see a Tailwind rebuild on the
        next reload. Memoizing there would recreate the stale-CSS bug locally,
        with a restart as the only cure."""
        renderTag("css/output.css")
        self.assertEqual(static_tags._fingerprints, {})


class StylesheetLinkRendersVersionedTests(TestCase):
    """base.html has to actually load the tag library - a missing
    {% load static_tags %} is a render-time TemplateSyntaxError, so it can only
    be caught by rendering a real page."""

    def test_a_real_page_links_the_stylesheet_with_a_version(self):
        response = self.client.get("/accounts/login/")
        self.assertEqual(response.status_code, 200)
        self.assertRegex(
            response.content.decode(),
            r'<link rel="stylesheet" href="/static/css/output\.css\?v=[0-9a-f]{12}"',
        )
