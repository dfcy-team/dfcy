"""Order-level warehouse evidence from original fee sheets, never from a file name."""
from collections import Counter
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
    documents = Counter()
    unlinked = {}
    billing_scope = set()
    for sheet in reader.sheets:
        if sheet not in {'极风订单', '库内操作费', '出库费用', '一件代发出库费用'} and not sheet.strip().endswith('仓库清单'):
            continue
        if sheet in reader.oversized and sheet != '极风订单':
            continue
        for header, cells in islice(reader.rows(sheet, billing_evidence=True), 4):
            columns = {text(v): k for k, v in cells.items()}
            number = columns.get({'库内操作费': '参考号', '出库费用': '平台单号'}.get(sheet, '平台订单号'))
            warehouse = columns.get('仓库名称') or columns.get('仓库')
            bridge = not number and sheet.strip().endswith('仓库清单') and {'业务单号', '业务类型'} <= columns.keys()
            if (number or bridge) and warehouse:
                break
        else:
            continue
        if bridge:
            doc, kind = columns['业务单号'], columns['业务类型']
            for n, row in reader.rows(sheet, {doc, kind, warehouse}, billing_evidence=True):
                value = text(row.get(doc))
                if n > header and value and text(row.get(kind)) == '一件代发订单':
                    documents[value] += 1
                    billing_scope.add(text(row.get(warehouse)))
                    if text(row.get(warehouse)) == '恒置':
                        unlinked[value] = (sheet, n)
            continue
        fields = {'tracking': '运单号', 'parcel': '包裹号', 'erp': 'ERP包裹号',
                  'package_status': '包裹状态', 'store': '店铺', 'platform': '平台',
                  'shipped': '发货时间', 'document': '单号', 'billed': '计费时间'}
        cols = {k: columns[v] for k, v in fields.items() if v in columns}
        for n, row in reader.rows(sheet, {number, warehouse, *cols.values()}, billing_evidence=True):
            external = text(row.get(number))
            document = text(row.get(cols.get('document')))
            if document and n > header:
                documents[document] += 1
            if n <= header or external not in orders or not text(row.get(warehouse)):
                continue
            for fact in orders[external]:
                if sheet in {'库内操作费', '出库费用'} and (sheet != fact['sheet'] or n not in fact['source_rows']):
                    continue
                ev = fact.setdefault('billing_evidence', dict(warehouse=text(row[warehouse]), order=external,
                                                              sheet=sheet, row=n))
                if ev['warehouse'] != text(row[warehouse]):
                    ev['conflict'] = True
                    ev['warehouse_conflict'] = True
                if sheet == '出库费用' and 'tracking' in cols:
                    ev['tracking'] = text(row.get(cols['tracking']))
                if document and sheet.strip().endswith('仓库清单'):
                    ev.update(document=document, tracking=text(row.get(cols.get('tracking'))),
                              billed=text(row.get(cols.get('billed'))))
                    if ev['row'] != n or ev['sheet'] != sheet:
                        ev['multiple_documents'] = True
                if sheet == '极风订单':
                    shipment = {key: text(row.get(col)) for key, col in cols.items()}
                    if ev.setdefault('shipment', shipment) != shipment:
                        ev['multiple_shipments'] = True
                if sheet == '极风订单' and reservation(external):
                    for key, col in cols.items():
                        value = text(row.get(col))
                        if value and ev.setdefault(key, value) != value:
                            ev['conflict'] = True
                    if ev.get('tracking'):
                        fact['tracking_numbers'] = [ev['tracking']]
                    fact['raw_platform'] = ev.get('platform', '')
                    fact['raw_store'] = ev.get('store', '')
    if billing_scope:
        facts[0]['billing_scope'] = sorted(billing_scope)
    if unlinked:
        facts[0]['unlinked_documents'] = {k: v for k, v in unlinked.items() if documents[k] == 1}
    for group in orders.values():
        for fact in group:
            ev = fact.get('billing_evidence') or {}
            if ev.get('document') and documents[ev['document']] != 1:
                ev['multiple_documents'] = True
            if len(group) > 1:
                ev['multiple_fees'] = True
    # Settlement fees can inherit only a single, fully evidenced billing warehouse.
    evidence = [f.get('billing_evidence') or {} for f in facts if f['kind'] == 'order']
    names = {e.get('warehouse') for e in evidence}
    if len(names) == 1 and None not in names and not any(e.get('conflict') for e in evidence):
        for fact in facts:
            if fact['kind'] == 'other' and not fact['raw_warehouse']:
                fact['billing_evidence'] = {'warehouse': next(iter(names)), 'scope': 'single_warehouse'}
