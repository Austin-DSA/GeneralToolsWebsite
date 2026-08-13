"""The {% versionedStatic %} tag: a {% static %} whose URL changes when the
file's bytes change.

Django's {% static %} emits a bare, permanently stable URL, and nothing in this
stack sends a Cache-Control header for static files. Browsers fall back to
heuristic freshness (RFC 9111 4.2.2 - roughly a fraction of the response's age)
and go on serving their stored copy for a while after a deploy. A rebuilt
output.css therefore reaches the server and stays invisible in the browser.

That failure mode is nasty because it is silent and it imitates a code bug
exactly: the new markup is in the DOM, the new rule is absent from the parsed
stylesheet, and the element renders unstyled. It cost a debugging session on
the duration row, where template, compiled CSS and deployed container were all
verified correct while the browser held a stylesheet from the previous deploy.

Appending a content hash makes the URL itself change whenever the file does,
which is the one thing a cache cannot ignore. Content, not mtime, so a
no-op rebuild (or a fresh git checkout, which rewrites every mtime) does not
pointlessly invalidate every asset.
"""

import hashlib
import logging

from django import template
from django.conf import settings
from django.contrib.staticfiles import finders
from django.contrib.staticfiles.storage import staticfiles_storage
from django.templatetags.static import static

# django.conf.settings here, not `import settings` as most of this app does.
# The raw module is the file on disk; the proxy is what the test runner and
# override_settings actually drive. Reading the module would make the DEBUG
# branch below untestable and would flip behaviour based on whoever's local
# devSecrets setup happens to be in the checkout.

register = template.Library()
logger = logging.getLogger(__name__)

# Read each file at most once per process. Static files cannot change under a
# running server in production (the image is immutable), so this is a plain
# dict rather than a cache with invalidation. Bypassed under DEBUG so a local
# Tailwind rebuild shows up on the next reload without restarting runserver.
_fingerprints: dict[str, str] = {}

_HASH_LENGTH = 12
_READ_CHUNK_BYTES = 65536


def _locate(path: str) -> str | None:
    """Absolute path of a static file, in dev layout or collected layout.

    finders.find() searches STATICFILES_DIRS, which is how this resolves under
    runserver and also in the container (the source tree ships in the image).
    staticfiles_storage is the fallback for a deployment that ever serves only
    from a collected STATIC_ROOT.
    """
    found = finders.find(path)
    if found:
        return found
    try:
        if staticfiles_storage.exists(path):
            return staticfiles_storage.path(path)
    except (NotImplementedError, ValueError):
        # A non-filesystem storage backend has no local path to hash.
        return None
    return None


def _fingerprint(path: str) -> str | None:
    absolutePath = _locate(path)
    if absolutePath is None:
        return None
    hasher = hashlib.sha256()
    try:
        with open(absolutePath, "rb") as handle:
            for chunk in iter(lambda: handle.read(_READ_CHUNK_BYTES), b""):
                hasher.update(chunk)
    except OSError as err:
        logger.warning("versionedStatic: could not read %s: %s", absolutePath, err)
        return None
    return hasher.hexdigest()[:_HASH_LENGTH]


@register.simple_tag
def versionedStatic(path: str) -> str:
    """Return the {% static %} URL for ``path`` plus a ?v=<content hash>.

    Degrades to a plain {% static %} URL if the file cannot be found or read -
    a missing fingerprint is a caching problem, never a reason to fail a page
    render.
    """
    url = static(path)

    if settings.DEBUG:
        fingerprint = _fingerprint(path)
    else:
        if path not in _fingerprints:
            computed = _fingerprint(path)
            if computed is None:
                # Cache the miss too: re-statting a file that is not there on
                # every render of every page is pure cost.
                _fingerprints[path] = ""
            else:
                _fingerprints[path] = computed
        fingerprint = _fingerprints[path] or None

    if fingerprint is None:
        logger.warning("versionedStatic: no fingerprint for %s, serving uncacheable URL", path)
        return url

    separator = "&" if "?" in url else "?"
    return f"{url}{separator}v={fingerprint}"
