"""Pagination and ordering on the two event list views.

Both lists used to render every row in the table on one page. Pagination is
the visible half of this change; **ordering is the half that makes it
correct**, and most of this file exists to pin that.

Paginating an unordered queryset is undefined: the database may return rows in
a different order for the LIMIT/OFFSET query behind page 2 than it did for
page 1, so a row can appear twice while another is never shown. Django warns
about this (UnorderedObjectListWarning) rather than failing, which is exactly
the kind of bug that ships. Each view therefore declares an explicit
`ordering` ending in a unique column.
"""
import datetime
import warnings

from django.core.paginator import UnorderedObjectListWarning
from django.test import TestCase
from django.urls import reverse

from tools.eventViews import EVENTS_PER_PAGE
from tools.models import DelegatedEvents, EventOwners, PostedEvents
from tools.tests.support import LoginClientMixin, UserFactory, fastHashing

FUTURE = datetime.datetime(2030, 1, 1, tzinfo=datetime.UTC)
BASE_START = datetime.datetime(2030, 7, 1, 23, 0, tzinfo=datetime.UTC)


def _commonEventFields(**overrides):
    fields = dict(
        timezone="US/Central",
        locationName="Little Walnut Creek Library",
        streetAddress="835 W Rundberg Ln",
        city="Austin", state="TX", zip="78758", country="US",
        description="Chapter reading group",
        instructions="Look for the red banner",
        zoomRequired=True,
        eventType=2,
        reason="",
    )
    fields.update(overrides)
    return fields


@fastHashing
class PostedEventListPaginationTests(LoginClientMixin, TestCase):
    """PostedEventListView: paginate_by + ordering ["-start", "-id"]."""

    def setUp(self):
        self.owner = EventOwners.objects.create(
            name="Education Committee", isPermanent=True, expiration=FUTURE,
        )
        self.viewer = UserFactory.make("viewer", perms=("viewPublishedEventList",))
        self.loginAs(self.viewer)
        self.url = reverse("event-list")

    def makeEvents(self, count, **overrides):
        """Ascending start times, so "newest first" is the exact reverse of
        creation order - which makes an accidentally-unordered page obvious
        rather than coincidentally right."""
        created = []
        for index in range(count):
            start = BASE_START + datetime.timedelta(days=index)
            created.append(PostedEvents.objects.create(**_commonEventFields(
                title=f"Event {index:03d}",
                start=start,
                end=start + datetime.timedelta(hours=1),
                dateCreated=start, datePublished=start,
                anManageLink="", anShareLink="", gCalLink="", zoomLink="",
                zoomAccount="events@austindsa.org",
                status=PostedEvents.Status.PUBLISHED,
                owner=self.owner, creator=self.viewer,
                **overrides,
            )))
        return created

    def test_a_short_list_is_not_paginated_and_shows_no_pager(self):
        self.makeEvents(3)
        response = self.client.get(self.url)
        self.assertFalse(response.context["is_paginated"])
        # The pager must not render at all under one page - a "Page 1 of 1"
        # control is noise, and the partial is responsible for suppressing it.
        self.assertNotContains(response, "pagination-summary")

    def test_a_full_page_exactly_at_the_limit_is_still_one_page(self):
        self.makeEvents(EVENTS_PER_PAGE)
        response = self.client.get(self.url)
        self.assertFalse(response.context["is_paginated"])
        self.assertEqual(len(response.context["object_list"]), EVENTS_PER_PAGE)

    def test_one_row_over_the_limit_splits_into_two_pages(self):
        self.makeEvents(EVENTS_PER_PAGE + 1)
        response = self.client.get(self.url)
        self.assertTrue(response.context["is_paginated"])
        self.assertEqual(len(response.context["object_list"]), EVENTS_PER_PAGE)
        self.assertEqual(response.context["paginator"].num_pages, 2)
        self.assertContains(response, "pagination-summary")

        second = self.client.get(self.url, {"page": 2})
        self.assertEqual(len(second.context["object_list"]), 1)

    def test_pages_partition_the_rows_with_no_repeats_and_nothing_missing(self):
        """The property pagination actually has to deliver. Walking every page
        must yield each event exactly once - this is what an unordered
        queryset silently breaks."""
        total = EVENTS_PER_PAGE * 2 + 7
        self.makeEvents(total)

        seen = []
        for pageNumber in range(1, 4):
            response = self.client.get(self.url, {"page": pageNumber})
            seen.extend(event.id for event in response.context["object_list"])

        self.assertEqual(len(seen), total)
        self.assertEqual(len(set(seen)), total, "a row appeared on two pages")
        self.assertEqual(set(seen), set(PostedEvents.objects.values_list("id", flat=True)))

    def test_rows_are_ordered_newest_event_first_across_the_page_boundary(self):
        self.makeEvents(EVENTS_PER_PAGE + 5)
        starts = []
        for pageNumber in (1, 2):
            response = self.client.get(self.url, {"page": pageNumber})
            starts.extend(event.start for event in response.context["object_list"])
        self.assertEqual(starts, sorted(starts, reverse=True))

    def test_events_sharing_a_start_time_still_paginate_deterministically(self):
        """Why the ordering ends in "-id": "-start" alone is not unique, and a
        tie spanning a page boundary reintroduces the duplicate/missing-row bug
        on exactly the rows most likely to exist (a batch published together)."""
        for index in range(EVENTS_PER_PAGE + 4):
            PostedEvents.objects.create(**_commonEventFields(
                title=f"Simultaneous {index:03d}",
                start=BASE_START, end=BASE_START + datetime.timedelta(hours=1),
                dateCreated=BASE_START, datePublished=BASE_START,
                anManageLink="", anShareLink="", gCalLink="", zoomLink="",
                zoomAccount="events@austindsa.org",
                status=PostedEvents.Status.PUBLISHED,
                owner=self.owner, creator=self.viewer,
            ))

        seen = []
        for pageNumber in (1, 2):
            response = self.client.get(self.url, {"page": pageNumber})
            seen.extend(event.id for event in response.context["object_list"])
        self.assertEqual(len(set(seen)), EVENTS_PER_PAGE + 4)
        # Descending id within the tie, per ordering ["-start", "-id"].
        self.assertEqual(seen, sorted(seen, reverse=True))

    def test_pagination_emits_no_unordered_queryset_warning(self):
        """Django's own detector for the bug this ordering prevents. Asserting
        on it means removing `ordering` fails a test instead of printing a
        warning nobody reads."""
        self.makeEvents(EVENTS_PER_PAGE + 1)
        with warnings.catch_warnings():
            warnings.simplefilter("error", UnorderedObjectListWarning)
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

    def test_per_row_edit_permission_still_resolves_on_a_paginated_page(self):
        """get_context_data attaches viewerCanEdit by iterating
        context["object_list"], which under pagination is a *sliced* queryset.
        That only survives to the template because the queryset caches its
        results - if it ever re-executed, the template would iterate fresh
        model instances with the attribute missing and every Edit link would
        silently disappear."""
        self.makeEvents(EVENTS_PER_PAGE + 1)
        response = self.client.get(self.url, {"page": 2})
        rows = list(response.context["object_list"])
        self.assertEqual(len(rows), 1)
        for row in rows:
            self.assertTrue(hasattr(row, "viewerCanEdit"))

    def test_an_out_of_range_page_is_404_not_a_silently_empty_table(self):
        self.makeEvents(3)
        response = self.client.get(self.url, {"page": 99})
        self.assertEqual(response.status_code, 404)


@fastHashing
class DelegatedEventListPaginationTests(LoginClientMixin, TestCase):
    """DelegatedEventListView: paginate_by + ordering ["-dateCreated", "-id"]."""

    def setUp(self):
        self.owner = EventOwners.objects.create(
            name="Education Committee", isPermanent=True, expiration=FUTURE,
        )
        self.viewer = UserFactory.make("viewer", perms=("viewDelegatedEventList",))
        self.loginAs(self.viewer)
        self.url = reverse("delegated-event-list")

    def makeRequests(self, count):
        for index in range(count):
            createdAt = BASE_START + datetime.timedelta(days=index)
            DelegatedEvents.objects.create(**_commonEventFields(
                title=f"Request {index:03d}",
                start=createdAt, end=createdAt + datetime.timedelta(hours=1),
                dateCreated=createdAt,
                status=DelegatedEvents.Status.REQUESTED,
                owner=self.owner, creator=self.viewer,
            ))

    def test_one_row_over_the_limit_splits_into_two_pages(self):
        self.makeRequests(EVENTS_PER_PAGE + 1)
        response = self.client.get(self.url)
        self.assertTrue(response.context["is_paginated"])
        self.assertEqual(len(response.context["object_list"]), EVENTS_PER_PAGE)
        self.assertContains(response, "pagination-summary")

    def test_rows_are_ordered_newest_request_first(self):
        self.makeRequests(EVENTS_PER_PAGE + 3)
        response = self.client.get(self.url)
        created = [event.dateCreated for event in response.context["object_list"]]
        self.assertEqual(created, sorted(created, reverse=True))

    def test_pages_partition_the_rows(self):
        total = EVENTS_PER_PAGE + 6
        self.makeRequests(total)
        seen = []
        for pageNumber in (1, 2):
            response = self.client.get(self.url, {"page": pageNumber})
            seen.extend(event.id for event in response.context["object_list"])
        self.assertEqual(len(set(seen)), total)

    def test_per_row_viewer_url_still_resolves_on_a_paginated_page(self):
        self.makeRequests(EVENTS_PER_PAGE + 1)
        response = self.client.get(self.url, {"page": 2})
        rows = list(response.context["object_list"])
        self.assertEqual(len(rows), 1)
        for row in rows:
            self.assertTrue(hasattr(row, "viewerUrl"))

    def test_pagination_emits_no_unordered_queryset_warning(self):
        self.makeRequests(EVENTS_PER_PAGE + 1)
        with warnings.catch_warnings():
            warnings.simplefilter("error", UnorderedObjectListWarning)
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
