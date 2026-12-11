"""
Defines the models for the linktree
"""
import datetime
from django.db import models
from django.urls import reverse
from .common import User, EventOwners

# ---------------------------------------------------------------------------
# Link Tree
#
# A self-hosted replacement for the chapter's third-party "linktree" pages. A
# LinkTree is a public (or members-only) page of LinkTreeItems. Every outbound
# click and every QR scan is routed through the site (see linkTreeViews.go /
# qr_redirect) so usage is tracked and a printed QR code stays repointable.
#
# Items can be plain MANUAL links or WIKI links that surface Outline content
# (e.g. "the latest GBM agenda"). WIKI items are resolved out-of-band by the
# `sync_link_tree_wiki` management command, which writes the resolved url/label
# onto the item; the public page only ever reads that cache, so it never depends
# on Outline being reachable at request time.
# ---------------------------------------------------------------------------


class LinkTree(models.Model):
    class Visibility:
        PUBLIC = 0   # anyone, no login
        MEMBERS = 1  # login required

    VISIBILITY_CHOICES = (
        (Visibility.PUBLIC, "Public - anyone with the link"),
        (Visibility.MEMBERS, "Members only - requires login"),
    )

    slug = models.SlugField(
        max_length=80, unique=True,
        help_text="Used in the public URL, e.g. 'links' → /t/links/. Lowercase, no spaces.",
    )
    title = models.CharField(max_length=200)
    description = models.TextField(
        blank=True, help_text="Optional blurb shown under the title on the public page.",
    )
    visibility = models.IntegerField(choices=VISIBILITY_CHOICES, default=Visibility.PUBLIC)
    isActive = models.BooleanField(
        default=True, help_text="Uncheck to take the whole tree offline (returns 404).",
    )
    # Optional per-committee scoping, mirroring the EventOwners.authorizers
    # pattern used for events. Not enforced in v1 (the manageLinkTree permission
    # gates editing globally); reserved for future per-owner edit scoping.
    owner = models.ForeignKey(
        EventOwners, on_delete=models.SET_NULL, blank=True, null=True, related_name="linkTrees",
    )

    dateCreated = models.DateTimeField(auto_now_add=True)
    dateModified = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Link Tree"

    def __str__(self) -> str:
        return f"{self.title} (/t/{self.slug}/)"

    def getPublicUrl(self) -> str:
        return reverse("link-tree", kwargs={"slug": self.slug})

    def isMembersOnly(self) -> bool:
        return self.visibility == LinkTree.Visibility.MEMBERS

    def activeItems(self):
        """Active items in display order, honoring any visibility window.

        Filters the (prefetched) related set in Python so a single prefetch on
        the public view covers ordering and the time-window logic together.
        """
        now = datetime.datetime.now(datetime.UTC)
        visible = []
        for item in self.items.all():
            if not item.isActive:
                continue
            if item.visibleFrom is not None and now < item.visibleFrom:
                continue
            if item.visibleUntil is not None and now > item.visibleUntil:
                continue
            visible.append(item)
        return visible


class LinkTreeItem(models.Model):
    class Kind:
        MANUAL = 0          # a fixed url the maintainer types in
        WIKI = 1            # resolved from the Outline wiki by sync_link_tree_wiki
        SECTION_HEADER = 2  # a non-clickable heading that groups the items below it

    KIND_CHOICES = (
        (Kind.MANUAL, "Manual link"),
        (Kind.WIKI, "Wiki link (auto-surfaced from Outline)"),
        (Kind.SECTION_HEADER, "Section header (not a link)"),
    )

    class WikiMode:
        LATEST_MATCH = 0  # newest published doc whose title matches wikiQuery
        PINNED = 1        # one specific document, by id

    WIKI_MODE_CHOICES = (
        (WikiMode.LATEST_MATCH, "Latest matching document"),
        (WikiMode.PINNED, "Pinned document"),
    )

    tree = models.ForeignKey(LinkTree, on_delete=models.CASCADE, related_name="items")
    order = models.PositiveIntegerField(
        default=0, help_text="Lower numbers appear first.",
    )
    kind = models.IntegerField(
        choices=KIND_CHOICES, default=Kind.MANUAL,
        help_text="Manual link (you type the URL), wiki link (auto-pulled from Outline), "
        "or a section header (a non-clickable heading that groups the items below it).",
    )

    label = models.CharField(
        max_length=200, blank=True,
        help_text="Button text - or the heading text for a section header. For wiki "
        "links, leave blank to use the document's own title.",
    )
    subtitle = models.CharField(
        max_length=300, blank=True,
        help_text="Optional smaller line shown under the label.",
    )
    icon = models.CharField(
        max_length=8, blank=True,
        help_text="Optional emoji shown before the label, e.g. 📅 or 🗳️.",
    )
    isActive = models.BooleanField(
        default=True,
        help_text="Uncheck to hide this item from the page without deleting it.",
    )

    # Optional show/hide window (great for event-specific links). UTC in DB.
    visibleFrom = models.DateTimeField(
        null=True, blank=True,
        help_text="Optional: don't show the item before this time (UTC).",
    )
    visibleUntil = models.DateTimeField(
        null=True, blank=True,
        help_text="Optional: stop showing the item after this time (UTC).",
    )

    # --- MANUAL ---
    url = models.URLField(
        max_length=2000, blank=True,
        help_text="Destination URL. Used for manual links (ignored for wiki links and headers).",
    )

    # --- WIKI ---
    wikiMode = models.IntegerField(
        choices=WIKI_MODE_CHOICES, default=WikiMode.LATEST_MATCH,
        help_text="For wiki links: surface the newest document matching the query, "
        "or always link one specific pinned document.",
    )
    wikiQuery = models.CharField(
        max_length=200, blank=True,
        help_text="For 'latest matching': title text to search, e.g. 'GBM Agenda'.",
    )
    wikiCollectionId = models.CharField(
        max_length=100, blank=True,
        help_text="Optional Outline collection id to scope the search.",
    )
    pinnedWikiDocId = models.CharField(
        max_length=100, blank=True, help_text="For 'pinned': the Outline document id.",
    )

    # Cache written by sync_link_tree_wiki; read by the public page.
    resolvedUrl = models.TextField(
        blank=True,
        help_text="Auto-filled for wiki links by the sync command - the resolved document URL.",
    )
    resolvedLabel = models.CharField(
        max_length=300, blank=True,
        help_text="Auto-filled for wiki links by the sync command - the resolved document title.",
    )
    resolvedAt = models.DateTimeField(
        null=True, blank=True,
        help_text="When the wiki link was last resolved by the sync command.",
    )

    class Meta:
        verbose_name = "Link Tree Item"
        ordering = ["order", "id"]

    def __str__(self) -> str:
        return self.displayLabel() or f"Item {self.pk}"

    def isWiki(self) -> bool:
        return self.kind == LinkTreeItem.Kind.WIKI

    def isHeader(self) -> bool:
        return self.kind == LinkTreeItem.Kind.SECTION_HEADER

    def shouldDisplay(self) -> bool:
        """A header always shows; a link shows only once it has a destination."""
        return self.isHeader() or self.isResolved()

    def displayLabel(self) -> str:
        """What to show on the button - explicit label wins, else resolved title."""
        return self.label or (self.resolvedLabel if self.isWiki() else "")

    def destinationUrl(self) -> str | None:
        """The real URL to redirect to. None if a wiki item hasn't resolved yet."""
        if self.isWiki():
            return self.resolvedUrl or None
        return self.url or None

    def isResolved(self) -> bool:
        return self.destinationUrl() is not None

    def trackedUrl(self) -> str | None:
        """Site URL that logs a click then redirects (what the page links to).

        None for a section header - a header is not a link, so it has no tracked
        destination. Callers (and the template) gate on isHeader() before using
        this, and this makes that contract honest rather than relying on the
        template alone.
        """
        if self.isHeader():
            return None
        return reverse("link-go", kwargs={"item_id": self.pk})


class QRCode(models.Model):
    """A repointable, tracked QR code.

    The generated image encodes the site's /qr/<code>/ URL - NOT the destination.
    Scans hit qr_redirect, which logs the scan and 302s to the current target, so
    a printed code can be repointed in admin without reprinting and every scan is
    still counted. Exactly one of tree / item / rawUrl is the target.
    """

    code = models.SlugField(
        max_length=40, unique=True,
        help_text="Short token in the QR URL, e.g. 'spring-tabling' → /qr/spring-tabling/.",
    )
    label = models.CharField(
        max_length=200, help_text="Human label, e.g. 'Spring 2026 tabling flyer'.",
    )
    campaign = models.CharField(
        max_length=100, blank=True,
        help_text="Optional medium/source tag to break down scans, e.g. 'flyer' or 'table-tent'.",
    )

    tree = models.ForeignKey(
        LinkTree, on_delete=models.SET_NULL, blank=True, null=True, related_name="qrCodes",
    )
    item = models.ForeignKey(
        LinkTreeItem, on_delete=models.SET_NULL, blank=True, null=True, related_name="qrCodes",
    )
    rawUrl = models.URLField(
        max_length=2000, blank=True, help_text="Target an arbitrary URL instead of a tree/item.",
    )

    isActive = models.BooleanField(default=True)
    createdBy = models.ForeignKey(
        User, on_delete=models.SET_NULL, blank=True, null=True, related_name="qrCodesCreated",
    )
    dateCreated = models.DateTimeField(auto_now_add=True)
    dateModified = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "QR Code"

    def __str__(self) -> str:
        return f"{self.label} (/qr/{self.code}/)"

    def clean(self):
        # Enforce exactly one target so a scan is never ambiguous. Runs in admin
        # (via ModelForm validation) and on any full_clean() call.
        from django.core.exceptions import ValidationError

        targets = [self.tree_id is not None, self.item_id is not None, bool(self.rawUrl)]
        chosen = sum(1 for t in targets if t)
        if chosen != 1:
            raise ValidationError(
                "A QR code must point at exactly one target: a link tree, a link tree item, or a raw URL."
            )

    def scanUrl(self) -> str:
        """Site URL the QR image encodes; logs a scan then redirects."""
        return reverse("qr-redirect", kwargs={"code": self.code})

    def resolveTarget(self):
        """The single source of truth for a QR code's target taxonomy.

        Returns ``(destinationUrl, tree, item)`` where destinationUrl is where a
        scan should 302 (or None if not yet resolvable), and tree/item are the
        objects to attribute the scan to in analytics. Centralizing this here
        means a new target type is added in exactly one place - the view and any
        other caller just consume the tuple.
        """
        if self.tree is not None:
            return self.tree.getPublicUrl(), self.tree, None
        if self.item is not None:
            return self.item.destinationUrl(), self.item.tree, self.item
        return (self.rawUrl or None), None, None

    def targetUrl(self) -> str | None:
        """Just the redirect destination (tree page > item dest > raw url)."""
        return self.resolveTarget()[0]


class LinkEvent(models.Model):
    """Append-only, privacy-first click/scan log.

    Deliberately stores NO raw IP: visitorHash is a salted, daily-rotating digest
    of IP+user-agent, good only for rough same-day unique counts and useless as a
    cross-day identifier. destinationUrl is snapshotted so analytics survive later
    edits to the item/QR target.
    """

    class Source:
        WEB = 0  # a click on the public tree page
        QR = 1   # a QR scan

    SOURCE_CHOICES = (
        (Source.WEB, "Web click"),
        (Source.QR, "QR scan"),
    )

    tree = models.ForeignKey(
        LinkTree, on_delete=models.SET_NULL, blank=True, null=True, related_name="events",
    )
    item = models.ForeignKey(
        LinkTreeItem, on_delete=models.SET_NULL, blank=True, null=True, related_name="events",
    )
    qr = models.ForeignKey(
        QRCode, on_delete=models.SET_NULL, blank=True, null=True, related_name="events",
    )

    source = models.IntegerField(choices=SOURCE_CHOICES)
    occurredAt = models.DateTimeField(auto_now_add=True, db_index=True)

    destinationUrl = models.TextField(blank=True)
    visitorHash = models.CharField(max_length=16, blank=True)
    uaFamily = models.CharField(max_length=40, blank=True)
    referrerHost = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name = "Link Event"
        indexes = [
            models.Index(fields=["tree", "occurredAt"]),
            models.Index(fields=["item", "occurredAt"]),
            models.Index(fields=["qr", "occurredAt"]),
        ]

    def __str__(self) -> str:
        return f"{self.get_source_display()} @ {self.occurredAt:%Y-%m-%d %H:%M}"
