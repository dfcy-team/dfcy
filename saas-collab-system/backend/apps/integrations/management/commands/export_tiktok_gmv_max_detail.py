import json
from datetime import date

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.integrations.gmv_max_detail_trial import read_day


class Command(BaseCommand):
    help = 'Read-only GMV Max creative or LIVE detail trial, one authorized mapping and day.'

    def add_arguments(self, parser):
        for key in ('actor-id', 'tenant-id', 'mapping-id'):
            parser.add_argument('--' + key, type=int, required=True)
        parser.add_argument('--date', required=True)
        parser.add_argument('--kind', choices=('creative', 'live'), required=True)
        parser.add_argument('--campaign-id', required=True)
        parser.add_argument('--product-id')

    def handle(self, *args, **options):
        try:
            actor = get_user_model().objects.get(pk=options['actor_id'], tenant_id=options['tenant_id'])
            result = read_day(actor=actor, mapping_id=options['mapping_id'], day=date.fromisoformat(options['date']),
                              kind=options['kind'], campaign_id=options['campaign_id'], product_id=options['product_id'])
        except Exception:
            raise CommandError('gmv_max_detail_trial_failed_no_data_assumed') from None
        self.stdout.write(json.dumps(result))
