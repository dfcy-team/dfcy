import json

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.influencers.tiktok_fixed_commission_trial import fetch_fixed_commission
from apps.influencers.tiktok_shop_dataset import DatasetError
from apps.influencers.tiktok_video_sync import fingerprint
from .export_tiktok_shop_dataset import resolve_export_scope


class Command(BaseCommand):
    help = 'Read-only fixed-commission reconciliation for one shop and at most seven completed days.'

    def add_arguments(self, parser):
        for key in ('actor-id', 'tenant-id', 'store-id'):
            parser.add_argument('--' + key, type=int, required=True)
        parser.add_argument('--start-date', required=True)
        parser.add_argument('--end-date', required=True, help='Inclusive shop-local end date')
        parser.add_argument('--max-pages', type=int, default=10)

    def handle(self, *args, **options):
        def resolve():
            actor = get_user_model().objects.get(pk=options['actor_id'], tenant_id=options['tenant_id'])
            auths, _ = resolve_export_scope(actor, [options['store_id']], 0)
            return auths[0]

        try:
            auth = resolve()
            frozen = fingerprint(auth)

            def guard():
                if fingerprint(resolve()) != frozen:
                    raise DatasetError('fixed_commission_binding_changed')

            result = fetch_fixed_commission(auth, options['start_date'], options['end_date'],
                                            guard=guard, max_pages=options['max_pages'])
        except DatasetError as exc:
            raise CommandError(str(exc)) from None
        except Exception:
            raise CommandError('fixed_commission_trial_failed') from None
        self.stdout.write(json.dumps(result))
