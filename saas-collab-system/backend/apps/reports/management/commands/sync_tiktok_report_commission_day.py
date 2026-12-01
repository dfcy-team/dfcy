import json
from datetime import date

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.influencers.tiktok_shop_dataset import DatasetError
from apps.reports.tiktok_commission_daily import run_day


class Command(BaseCommand):
    help = 'Collect one TikTok weekly-report commission day; dry run unless --apply.'

    def add_arguments(self, parser):
        for key in ('actor-id', 'tenant-id', 'store-id'):
            parser.add_argument('--' + key, type=int, required=True)
        parser.add_argument('--date', required=True, help='Completed store-local business date.')
        parser.add_argument('--max-pages', type=int, default=10)
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        try:
            actor = get_user_model().objects.get(pk=options['actor_id'], tenant_id=options['tenant_id'], is_active=True)
            result = run_day(actor=actor, store_id=options['store_id'], day=date.fromisoformat(options['date']),
                             apply=options['apply'], max_pages=options['max_pages'])
        except DatasetError as exc:
            raise CommandError(str(exc)) from None
        except Exception:
            raise CommandError('tiktok_commission_day_sync_failed') from None
        self.stdout.write(json.dumps(result))
