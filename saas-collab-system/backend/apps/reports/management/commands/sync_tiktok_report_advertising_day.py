import json
from datetime import date

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from rest_framework.exceptions import ValidationError

from apps.reports.tiktok_advertising_daily import run_day


class Command(BaseCommand):
    help = 'Collect GMV Max creative and live details for one advertiser-local day; dry run by default.'

    def add_arguments(self, parser):
        for key in ('actor-id', 'tenant-id', 'mapping-id'):
            parser.add_argument('--' + key, type=int, required=True)
        parser.add_argument('--date', required=True)
        parser.add_argument('--max-requests', type=int, default=30)
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        try:
            actor = get_user_model().objects.get(pk=options['actor_id'], tenant_id=options['tenant_id'], is_active=True)
            result = run_day(actor=actor, mapping_id=options['mapping_id'], day=date.fromisoformat(options['date']),
                             apply=options['apply'], max_requests=options['max_requests'])
        except ValidationError as exc:
            raise CommandError(str(exc.detail)) from None
        except Exception:
            raise CommandError('tiktok_advertising_day_sync_failed') from None
        self.stdout.write(json.dumps(result))
