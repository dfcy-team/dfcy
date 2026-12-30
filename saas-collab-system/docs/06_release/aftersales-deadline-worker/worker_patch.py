"""Apply only to a private source copy of the verified worker baseline."""
from hashlib import sha256

BASES = {
    'warehouse-orders': 'a4e0a49846e46c95c092166d1ea2f5b5f25e9205eb61d689128f1458c4079a97',
    'sync-history': '3c26932b380072218068b80422831a2a2bab44ae4d0c20f3e4dbc61e460bf2a0',
}


def candidate(source, queue):
    if sha256(source).hexdigest() != BASES[queue]:
        raise ValueError('Worker source changed')
    text = source.decode()
    start = text.index('def calendar_deadline(value):')
    end = text.index('\n\n', start)
    text = text[:start] + 'def calendar_deadline(value):\n    return value + timedelta(days=14)' + text[end:]
    text = text.replace('import calendar\n', '').replace('from datetime import UTC\nfrom zoneinfo import ZoneInfo', 'from datetime import timedelta')
    old = """        if case.pending_since is None:
            case.pending_since = now
            case.due_at = calendar_deadline(now)
        if complete:
            state = 'received'
        elif case.due_at and now >= case.due_at:
            state = 'failed'
            case.timed_out_at = case.timed_out_at or now"""
    new = """        if case.pending_since is None and not case.refund_id:
            case.pending_since = now
            case.due_at = calendar_deadline(now)
        # Legacy workers cannot distinguish a manual decision from a lookup result.
        # Keep existing decisions for the full reconciler, even on a full receipt.
        if previous in ('failed', 'waived', 'review'):
            state = previous
        elif complete and case.allocations.filter(line__receipt__received_at__isnull=True).exists():
            state = 'arrived'
        elif complete:
            state = 'received'
        elif not case.pending_since or not case.due_at or now >= case.due_at:
            # Only the full R15 reconciler can verify post-deadline warehouse evidence.
            state = 'review'"""
    if text.count(old) != 1:
        raise ValueError('Unexpected state machine')
    return text.replace(old, new).encode()
