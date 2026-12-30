import json

from django.core.management.base import BaseCommand, CommandError

from apps.influencers.archive_gmv import refresh_archive_gmv
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "Reconcile the local affiliate GMV snapshot for one tenant. Read-only unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--tenant-id", type=int, required=True)
        parser.add_argument("--full", action="store_true")
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        tenant = Tenant.objects.filter(pk=options["tenant_id"]).first()
        if not tenant:
            raise CommandError("Unknown tenant")
        stats = refresh_archive_gmv(tenant, full=options["full"], dry_run=not options["apply"])
        self.stdout.write(json.dumps({"tenant_id": tenant.pk, **stats}, sort_keys=True))
