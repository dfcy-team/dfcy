"""Order-level warehouse evidence from original fee sheets, never from a file name."""
from itertools import islice

from .warehouse_bill_matching import reservation
from .warehouse_bill_parser import text


def attach_billing_evidence(reader, facts):
    orders = {}
    for fact in facts:
        if fact['kind'] == 'order' and fact['external_order_id']:
            orders.setdefault(fact['external_order_id'], []).append(fact)
    if not orders:
        return
    for sheet in reader.sheets:
        if sheet not in {'极风订单', '库内操作费', '出库费用', '一件代发出库费用'} and not sheet.strip().endswith('仓库清单'):
            continue
        if sheet in reader.oversized and sheet != '极风订单':
            continue
        for header, cells in islice(reader.rows(sheet, billing_evidence=True), 4):
            columns = {text(v): k for k, v in cells.items()}
            number = columns.get({'库内操作费': '参考号', '出库费用': '平台单号'}.get(sheet, '平台订单号'))
            warehouse = columns.get('仓库名称') or columns.get('仓库')
            if number and warehouse:
                break
        else:
            continue
        fields = {'tracking': '运单号', 'parcel': '包裹号', 'erp': 'ERP包裹号',
                  'package_status': '包裹状态', 'store': '店铺', 'platform': '平台'}
        cols = {k: columns[v] for k, v in fields.items() if v in columns}
        for n, row in reader.rows(sheet, {number, warehouse, *cols.values()}, billing_evidence=True):
            external = text(row.get(number))
            if n <= header or external not in orders or not text(row.get(warehouse)):
                continue
            for fact in orders[external]:
                if sheet in {'库内操作费', '出库费用'} and (sheet != fact['sheet'] or n not in fact['source_rows']):
                    continue
                ev = fact.setdefault('billing_evidence', dict(warehouse=text(row[warehouse]), order=external,
                                                              sheet=sheet, row=n))
                if ev['warehouse'] != text(row[warehouse]):
                    ev['conflict'] = True
                if sheet == '极风订单' and reservation(external):
                    for key, col in cols.items():
                        value = text(row.get(col))
                        if value and ev.setdefault(key, value) != value:
                            ev['conflict'] = True
                    if ev.get('tracking'):
                        fact['tracking_numbers'] = [ev['tracking']]
                    fact['raw_platform'] = ev.get('platform', '')
                    fact['raw_store'] = ev.get('store', '')
    # Settlement fees can inherit only a single, fully evidenced billing warehouse.
    evidence = [f.get('billing_evidence') or {} for f in facts if f['kind'] == 'order']
    names = {e.get('warehouse') for e in evidence}
    if len(names) == 1 and None not in names and not any(e.get('conflict') for e in evidence):
        for fact in facts:
            if fact['kind'] == 'other' and not fact['raw_warehouse']:
                fact['billing_evidence'] = {'warehouse': next(iter(names)), 'scope': 'single_warehouse'}
