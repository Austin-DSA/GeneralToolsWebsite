from django.apps import AppConfig
from django.db.models.signals import post_migrate


def _syncEventLeadGroupPermissions(sender, **kwargs):
    """post_migrate hook: reconcile the "Event Leads" group's permissions
    against EVENT_LEAD_PERMISSIONS every time `manage.py migrate` runs.

    This is deliberately a signal hook, not a data migration - a data
    migration granting a new permission to a group silently no-ops, because
    post_migrate is what creates the Permission rows in the first place, and
    it fires strictly AFTER all migrations finish. So a data migration would
    run before the permission it wants to grant exists.

    Connected with sender=self (the tools AppConfig) below, so this only
    fires once, on the "tools" app's own post_migrate dispatch. By that point
    django.contrib.auth's create_permissions receiver has already run and
    created this app's Permission rows: INSTALLED_APPS lists
    "django.contrib.auth" before "tools" (settings.py), so auth's AppConfig
    connects its post_migrate receiver first, and Django's migrate command
    dispatches signal receivers in connection order for a given send().
    """
    from .models import syncEventLeadGroupPermissions
    syncEventLeadGroupPermissions()


class ToolsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "tools"

    def ready(self):
        post_migrate.connect(
            _syncEventLeadGroupPermissions,
            sender=self,
            dispatch_uid="tools.sync_event_lead_group_permissions",
        )
