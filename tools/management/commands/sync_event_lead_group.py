"""Idempotently reconcile the "Event Leads" role group's permissions against
EVENT_LEAD_PERMISSIONS (tools/models.py).

Closes a trap that has bitten this repo before: `_grantEventLeadRole` only
seeds the group's permission bundle the FIRST time the group is created
(`if created:`). In prod the group already exists, so a permission added to
EVENT_LEAD_PERMISSIONS after the fact (e.g. editEvent/cancelEvent) never
reaches existing Event Leads - only a superuser could use the new feature.

Safe to run repeatedly. A no-op if the "Event Leads" group doesn't exist yet -
there is nothing to reconcile; the group is created with the full CURRENT
permission set the first time someone is granted an event owner through the
access-request flow (see models.grantTo / _grantEventLeadRole).

Also wired as a post_migrate hook (tools/apps.py) so a normal deploy
(`manage.py migrate`) fixes this automatically without a manual step. This
command exists for an explicit/manual run or to confirm the current state.

    python manage.py sync_event_lead_group
"""

from django.core.management.base import BaseCommand

from tools.models import EVENT_LEAD_ROLE_GROUP, syncEventLeadGroupPermissions


class Command(BaseCommand):
    help = "Reconcile the 'Event Leads' group's permissions against EVENT_LEAD_PERMISSIONS."

    def handle(self, *args, **options):
        group = syncEventLeadGroupPermissions()
        if group is None:
            self.stdout.write(self.style.WARNING(
                f"No '{EVENT_LEAD_ROLE_GROUP}' group exists yet - nothing to reconcile. "
                "It will be created with the full current permission set the first time "
                "someone is granted an event owner through the access-request flow."
            ))
            return
        self.stdout.write(self.style.SUCCESS(
            f"Reconciled '{EVENT_LEAD_ROLE_GROUP}' group - it now holds "
            f"{group.permissions.count()} permission(s)."
        ))
        for perm in group.permissions.order_by("codename"):
            self.stdout.write(f"  - tools.{perm.codename}")
