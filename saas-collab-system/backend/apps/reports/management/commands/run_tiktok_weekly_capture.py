import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.reports.tiktok_weekly_capture import _subjects, parse_plan, run_capture


class Command(BaseCommand):
    help = 'Validate or run the isolated TikTok weekly report capture without starting Celery beat.'

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument('--check-scope', action='store_true')
        mode.add_argument('--run', action='store_true')

    def handle(self, *args, **options):
        try:
            plan = parse_plan(settings.TIKTOK_WEEKLY_CAPTURE_PLAN)
            stores, mappings = _subjects(plan)
        except ValueError as exc:
            raise CommandError('Invalid active TikTok weekly capture scope.') from exc
        if not get_user_model().objects.filter(
            pk=plan['actor_id'], tenant_id=plan['tenant_id'], is_active=True,
        ).exists():
            raise CommandError('The configured capture actor is not active in this tenant.')

        if options['check_scope']:
            result = {'status': 'scope_valid', 'enabled': settings.TIKTOK_WEEKLY_CAPTURE_ENABLED,
                      'stores': len(stores), 'mappings': len(mappings)}
        elif not settings.TIKTOK_WEEKLY_CAPTURE_ENABLED:
            raise CommandError('TikTok weekly capture is disabled.')
        else:
            result = run_capture()
        self.stdout.write(json.dumps(result, sort_keys=True))
        if result['status'] in {'failed', 'stopped', 'disabled', 'capture_claim_busy', 'capture_database_busy'}:
            raise CommandError('TikTok weekly capture did not finish.')
