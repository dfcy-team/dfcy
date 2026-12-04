import json
from django.core.management.base import BaseCommand, CommandError
from apps.commerce.models import RefundReturn
from apps.integrations.aftersales_history import lookup_history, save_history


class Command(BaseCommand):
    help = 'Look up one existing return history with bounded GET calls; save only with --apply.'

    def add_arguments(self, parser):
        parser.add_argument('--tenant-id', type=int, required=True)
        parser.add_argument('--return-id', type=int, required=True, help='Internal RefundReturn ID')
        parser.add_argument('--max-calls', type=int, default=6)
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        try:
            refund = RefundReturn.objects.select_related('platform', 'sales_order').get(
                pk=options['return_id'], tenant_id=options['tenant_id'])
            result = lookup_history(refund, max_calls=options['max_calls'])
            saved = save_history(refund, result) if options['apply'] else 0
        except Exception as exc:
            # Provider errors may contain authentication URLs or customer information.
            raise CommandError('History lookup failed (' + type(exc).__name__ + ').') from None
        self.stdout.write(json.dumps({'calls': result['calls'], 'complete': result['complete'],
            'event_count': len(result['events']), 'created': saved,
            'unusable_time_records': result.get('unusable_time_records', 0),
            'reason': result.get('reason'), 'applied': options['apply']}))
