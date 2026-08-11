"""The idempotent Event Leads group-permission sync (Full CRUD on Events plan
§4.6) - models.syncEventLeadGroupPermissions(), the sync_event_lead_group
management command, and the tools/apps.py post_migrate hook that wires it in
automatically on every `manage.py migrate`.

Two known traps motivate this feature and are pinned by name here:

1. _grantEventLeadRole only seeds the group's permissions the FIRST time the
   group is created (`if created:`) - so a permission added to
   EVENT_LEAD_PERMISSIONS after the group already exists (the normal prod
   case) never reaches it without this sync.
2. A data migration granting a new permission to a group silently no-ops,
   because post_migrate creates the Permission rows only AFTER all migrations
   finish - which is exactly why this is a post_migrate hook/management
   command instead.
"""
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TestCase

from tools import permissions
from tools.apps import _syncEventLeadGroupPermissions
from tools.models import EVENT_LEAD_PERMISSIONS, EVENT_LEAD_ROLE_GROUP, syncEventLeadGroupPermissions
from tools.tests.support import UserFactory, fastHashing, refetchForPerms


def _codenames(group):
    return set(group.permissions.values_list("codename", flat=True))


def _expectedCodenames():
    return {name.split(".")[1] for name in EVENT_LEAD_PERMISSIONS}


class SyncEventLeadGroupPermissionsFunctionTests(TestCase):
    def test_noop_when_group_does_not_exist(self):
        self.assertFalse(Group.objects.filter(name=EVENT_LEAD_ROLE_GROUP).exists())
        result = syncEventLeadGroupPermissions()
        self.assertIsNone(result)
        # Deliberately does NOT create the group - see the function's
        # docstring for why (some tests assume it doesn't appear on its own).
        self.assertFalse(Group.objects.filter(name=EVENT_LEAD_ROLE_GROUP).exists())

    def test_grants_new_permissions_to_a_group_that_already_existed(self):
        # This is THE trap: simulate a prod group created before editEvent/
        # cancelEvent existed (or before this sync existed at all) - just the
        # bare group, no permissions, not created via _grantEventLeadRole.
        preexisting = Group.objects.create(name=EVENT_LEAD_ROLE_GROUP)
        self.assertEqual(_codenames(preexisting), set())

        result = syncEventLeadGroupPermissions()

        self.assertEqual(result.id, preexisting.id)
        preexisting.refresh_from_db()
        self.assertEqual(_codenames(preexisting), _expectedCodenames())
        # editEvent/cancelEvent specifically, since those are the new ones.
        self.assertIn("editEvent", _codenames(preexisting))
        self.assertIn("cancelEvent", _codenames(preexisting))

    def test_second_run_is_a_noop(self):
        Group.objects.create(name=EVENT_LEAD_ROLE_GROUP)
        syncEventLeadGroupPermissions()
        firstRunCodenames = _codenames(Group.objects.get(name=EVENT_LEAD_ROLE_GROUP))

        result = syncEventLeadGroupPermissions()

        secondRunCodenames = _codenames(Group.objects.get(name=EVENT_LEAD_ROLE_GROUP))
        self.assertEqual(firstRunCodenames, secondRunCodenames)
        self.assertEqual(secondRunCodenames, _expectedCodenames())
        self.assertEqual(result.id, Group.objects.get(name=EVENT_LEAD_ROLE_GROUP).id)

    def test_never_removes_a_hand_added_permission(self):
        # Additive only (.add(), never .set()) - an admin-added extra
        # permission on this group must survive a sync.
        group = Group.objects.create(name=EVENT_LEAD_ROLE_GROUP)
        extra = permissions.getRequestablePermissions().get(codename="manageLinkTree")
        group.permissions.add(extra)

        syncEventLeadGroupPermissions()

        group.refresh_from_db()
        self.assertIn("manageLinkTree", _codenames(group))
        self.assertTrue(_expectedCodenames().issubset(_codenames(group)))

    @fastHashing
    def test_existing_members_gain_the_new_permissions_after_sync(self):
        # The actual user-facing consequence of the trap: an Event Lead who
        # joined before editEvent/cancelEvent existed must gain them once the
        # group is reconciled, without being re-added to anything.
        group = Group.objects.create(name=EVENT_LEAD_ROLE_GROUP)
        lead = UserFactory.make("existinglead", groups=[group])
        lead = refetchForPerms(lead)
        self.assertFalse(lead.has_perm(permissions.EDIT_EVENT))

        syncEventLeadGroupPermissions()

        lead = refetchForPerms(lead)
        self.assertTrue(lead.has_perm(permissions.EDIT_EVENT))
        self.assertTrue(lead.has_perm(permissions.CANCEL_EVENT))
        self.assertTrue(lead.has_perm(permissions.PUBLISH_EVENT))


class SyncEventLeadGroupCommandTests(TestCase):
    def test_command_reports_no_group_and_does_not_create_one(self):
        call_command("sync_event_lead_group")
        self.assertFalse(Group.objects.filter(name=EVENT_LEAD_ROLE_GROUP).exists())

    def test_command_reconciles_an_existing_group(self):
        Group.objects.create(name=EVENT_LEAD_ROLE_GROUP)
        call_command("sync_event_lead_group")
        group = Group.objects.get(name=EVENT_LEAD_ROLE_GROUP)
        self.assertEqual(_codenames(group), _expectedCodenames())


class PostMigrateHookTests(TestCase):
    """The signal receiver tools/apps.py wires to post_migrate. Not exercised
    via a real `manage.py migrate` in-test (too heavy / risks the shared test
    DB) - called directly, which is exactly what Django does when the signal
    fires, modulo the sender/kwargs Django also passes."""

    def test_hook_delegates_to_the_sync_function(self):
        group = Group.objects.create(name=EVENT_LEAD_ROLE_GROUP)
        _syncEventLeadGroupPermissions(sender=None)
        group.refresh_from_db()
        self.assertEqual(_codenames(group), _expectedCodenames())

    def test_hook_is_a_noop_with_no_group_and_does_not_raise(self):
        _syncEventLeadGroupPermissions(sender=None)  # must not raise
        self.assertFalse(Group.objects.filter(name=EVENT_LEAD_ROLE_GROUP).exists())


class EventLeadPermissionsRegistrationTests(TestCase):
    def test_edit_and_cancel_event_are_registered_tools_permissions(self):
        codenames = set(permissions.getRequestablePermissions().values_list("codename", flat=True))
        self.assertIn("editEvent", codenames)
        self.assertIn("cancelEvent", codenames)

    def test_edit_and_cancel_event_are_in_the_event_lead_bundle(self):
        self.assertIn(permissions.EDIT_EVENT, EVENT_LEAD_PERMISSIONS)
        self.assertIn(permissions.CANCEL_EVENT, EVENT_LEAD_PERMISSIONS)
