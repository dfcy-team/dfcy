"""Bounded, disposable index of exact provider settlement versions."""
import json
import os
import sqlite3
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import TemporaryDirectory

from rest_framework.exceptions import ValidationError

from apps.integrations.raw_services import load_raw_payload


class EscrowIndex:
    def __enter__(self):
        self.directory = TemporaryDirectory(prefix='finance-escrow-')
        path = Path(self.directory.name) / 'source.sqlite3'
        self.db = sqlite3.connect(path)
        os.chmod(path, 0o600)
        self.db.execute('PRAGMA journal_mode=OFF')
        self.db.execute('PRAGMA cache_size=-1024')
        self.db.execute('CREATE TABLE escrow (store INTEGER, order_id TEXT COLLATE BINARY, envelope INTEGER, value TEXT, PRIMARY KEY(store,order_id,envelope))')
        return self

    def load(self, envelopes, fields, *, tenant_id, store_ids):
        for envelope in envelopes:
            if envelope.tenant_id != tenant_id or envelope.store_id not in store_ids:
                raise ValidationError('结算原始来源不属于当前租户或店铺。')
            payload = load_raw_payload(envelope)
            for index, trace in enumerate(payload.get('responses') or []):
                body = (trace.get('payload') or {}).get('response') or {}
                if not body.get('order_sn') or not body.get('order_income'):
                    continue
                income = {k: str(v) if isinstance(v, (int, float, str)) else v
                          for k, v in body['order_income'].items()
                          if k in fields and not isinstance(v, (list, dict))}
                unmapped = {}
                for name, amount in body['order_income'].items():
                    if name in fields or not name.endswith(('_fee', '_amount', '_tax', '_rebate', '_claim')) or isinstance(amount, (bool, list, dict)):
                        continue
                    try:
                        number = Decimal(str(amount))
                    except InvalidOperation:
                        continue
                    if number.is_finite() and number:
                        unmapped[name] = str(amount)
                key = (envelope.store_id, str(body['order_sn']), envelope.pk)
                previous = self.get(key)
                if previous and (previous['income'] != income or previous.get('unmapped_income', {}) != unmapped):
                    raise ValidationError('同一来源订单结算响应冲突，未汇总。')
                if previous:
                    continue
                value = {'income': income, 'envelope_id': envelope.pk, 'response_index': index,
                         'payload_hash': envelope.payload_hash, 'basis': 'provider_raw', 'unmapped_income': unmapped}
                self.db.execute('INSERT INTO escrow VALUES (?,?,?,?)', (*key, json.dumps(value)))
            del payload
        self.db.commit()

    def get(self, key):
        row = self.db.execute('SELECT value FROM escrow WHERE store=? AND order_id=? AND envelope=?', key).fetchone()
        return json.loads(row[0]) if row else None

    def clear(self):
        if getattr(self, 'db', None) is not None:
            self.db.close()
            self.db = None
            self.directory.cleanup()

    def __exit__(self, *exc):
        self.clear()
