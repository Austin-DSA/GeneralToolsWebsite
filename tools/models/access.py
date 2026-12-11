"""
Defines the models for access management
"""
from django.db import models
from django.contrib.auth.models import AbstractUser, Group, Permission
from django.utils import timezone as djangoTimezone
from django.urls import reverse

import datetime
import pytz
from typing import Self

from .common import User, EventOwners
from tools.EventAutomation.EventAutomationDriver import EventInfo, EventTypes, EventHosts
from tools import permissions
from tools import utils
from tools.timezones import DateTimeWithAcceptedTimeZone

# Approving a committee (EventOwner) join grants the full event-lead capability
# through this managed role group. The EventOwner's authorizer list scopes which
# owner the member may act for; this group carries the page-level event
# permissions that the scoping is otherwise inert without. The lead bundle is
# publish + approve delegated events (plus the two list views needed to use them).
#
# Garrigan's call (2026-06): bundle committee membership with the lead capability
# for now, but keep the grant structured as two separable steps (see grantTo) so
# we can split them later - e.g. if enough non-lead members start joining that
# membership should stop implying publish/approve rights. To separate, stop
# granting EVENT_LEAD_ROLE_GROUP on join and grant the narrower publish-only
# "Event Publishers" group (and "Event Approvers" for approvers) instead.
EVENT_LEAD_ROLE_GROUP = "Event Leads"
EVENT_LEAD_PERMISSIONS = (
    permissions.PUBLISH_EVENT,
    permissions.VIEW_PUBLISHED_EVENTS,
    permissions.VIEW_DELEGATED_EVENTS,
    permissions.APPROVE_DELEGATED_EVENT,
)

# A member's request to join an event owner (committee), be added to a group,
# or be granted one of the custom tools.* permissions. Mirrors the
# DelegatedEvents request/approve pattern: the row is the request/audit record,
# approvers are reached by an emailed review link, and the actual grant happens
# on approval.
class AccessRequests(models.Model):
    class Status:
        REQUESTED = 0
        DENIED = 1
        APPROVED = 2

    requester = models.ForeignKey(
        User, on_delete=models.SET_NULL, blank=True, null=True,
        related_name="accessRequestsCreated",
    )

    # Exactly one of group / permission / owner is set - see clean().
    group = models.ForeignKey(
        Group, on_delete=models.SET_NULL, blank=True, null=True,
        related_name="accessRequests",
    )
    permission = models.ForeignKey(
        Permission, on_delete=models.SET_NULL, blank=True, null=True,
        related_name="accessRequests",
    )
    # Applying to join an event owner (committee): approval adds the requester
    # to owner.authorizers, and the owner's current authorizers are the peer
    # reviewers (see canBeReviewedBy). SET_NULL so an owner deleted in /admin/
    # leaves reviewed history intact, exactly like the group/permission targets.
    owner = models.ForeignKey(
        EventOwners, on_delete=models.SET_NULL, blank=True, null=True,
        related_name="accessRequests",
    )

    justification = models.TextField(
        help_text="Why the requester needs this access, e.g. 'I run events for the Anti-ICE campaign.'",
    )

    status = models.IntegerField(default=Status.REQUESTED)
    reviewer = models.ForeignKey(
        User, on_delete=models.SET_NULL, blank=True, null=True,
        related_name="accessRequestsReviewed",
    )
    reason = models.TextField(blank=True)

    dateCreated = models.DateTimeField(auto_now_add=True)
    dateReviewed = models.DateTimeField(null=True, blank=True, default=None)

    class Meta:
        verbose_name = "Access Request"

    def __str__(self) -> str:
        return f"{self.getRequesterName()} -> {self.getTargetDescription()} ({self.getStatusAsString()})"

    def clean(self):
        from django.core.exceptions import ValidationError

        targets = [
            self.group_id is not None,
            self.permission_id is not None,
            self.owner_id is not None,
        ]
        if sum(1 for t in targets if t) != 1:
            raise ValidationError(
                "An access request must target exactly one thing: a group, a permission, or an event owner."
            )

    def getStatusAsString(self) -> str:
        if self.status == AccessRequests.Status.REQUESTED:
            return "Requested"
        elif self.status == AccessRequests.Status.DENIED:
            return "Denied"
        elif self.status == AccessRequests.Status.APPROVED:
            return "Approved"
        else:
            return f"Unkown {self.status}"

    def getRequesterName(self) -> str:
        if self.requester is None:
            return ""
        return self.requester.getUserNameString()

    def getReviewerName(self) -> str:
        if self.reviewer is None:
            return ""
        return self.reviewer.getUserNameString()

    def getTargetDescription(self) -> str:
        if self.group is not None:
            return f"Group: {self.group.name}"
        if self.permission is not None:
            return f"Permission: {self.permission.name}"
        if self.owner is not None:
            return f"Event Owner: {self.owner.name}"
        return "Unknown target"

    def getUrl(self) -> str:
        return reverse("review-access-request", kwargs={"id": self.id})

    def getDateCreatedStr(self) -> str:
        """Rendered in the request's active timezone (the browser's, via
        TimezoneMiddleware) rather than raw UTC."""
        if not self.dateCreated:
            return ""
        return djangoTimezone.localtime(self.dateCreated).strftime(utils.DATE_TIME_FORMAT)

    def canBeReviewedBy(self, user) -> bool:
        """Approver rules: admins (superuser or approveAccessRequest holders)
        can review anything; existing members of the requested group - or
        existing authorizers of the requested event owner - can review requests
        for that group/owner; nobody reviews their own request."""
        if not user.is_authenticated or not user.is_active:
            return False
        if self.requester is not None and user.id == self.requester_id:
            return False
        if user.is_superuser or user.has_perm(permissions.APPROVE_ACCESS_REQUEST):
            return True
        if self.group_id is not None:
            return user.groups.filter(id=self.group_id).exists()
        if self.owner_id is not None:
            return self.owner.authorizers.filter(id=user.id).exists()
        return False

    def grantTo(self, requester) -> None:
        """Apply the requested access to the requester."""
        if self.group is not None:
            requester.groups.add(self.group)
        elif self.permission is not None:
            requester.user_permissions.add(self.permission)
        elif self.owner is not None:
            # Two deliberately separate steps (Garrigan's bundle-now-separable-later
            # call): (1) committee membership scopes which owner the member may act
            # for; (2) the event-lead role group confers the actual page-level
            # capability. Authorizer membership alone is inert without (2). To stop
            # bundling, drop step (2) or swap in a narrower role group.
            self.owner.authorizers.add(requester)        # (1) committee membership
            self._grantEventLeadRole(requester)          # (2) event-lead capability

    def _grantEventLeadRole(self, requester) -> None:
        """Add the requester to the managed event-lead role group, creating it
        with its permission bundle on first use. Kept distinct from the authorizer
        grant in grantTo so the two can be separated later (see EVENT_LEAD_ROLE_GROUP)."""
        roleGroup, created = Group.objects.get_or_create(name=EVENT_LEAD_ROLE_GROUP)
        if created:
            roleGroup.permissions.add(*Permission.objects.filter(
                codename__in=[name.split(".")[1] for name in EVENT_LEAD_PERMISSIONS],
                content_type__app_label="tools",
            ))
        requester.groups.add(roleGroup)