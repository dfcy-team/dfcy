from decimal import Decimal
from types import SimpleNamespace
import pytest
from rest_framework.exceptions import ValidationError

from apps.finance.summary_database import require_single_net_row, shopee_settlement


def test_shopee_claim_reimbursement_is_positive_shipping_component():
    income = {key: '0' for key in (
        'seller_return_refund voucher_from_seller seller_coin_cash_back buyer_paid_shipping_fee '
        'shipping_fee_discount_from_3pl shopee_shipping_rebate actual_shipping_fee reverse_shipping_fee '
        'seller_shipping_discount final_return_to_seller_shipping_fee commission_fee service_fee '
        'seller_transaction_fee order_ams_commission_fee seller_order_processing_fee withholding_tax '
        'cross_border_tax escrow_tax fbs_fee ads_escrow_top_up_fee_or_technical_support_fee campaign_fee '
        'sspl_fee sales_tax_on_lvg shipping_fee_sst return_handling_fee overseas_return_service_fee '
        'shipping_seller_protection_fee_amount lff_seller_protection_fee_amount reverse_shipping_fee_sst '
        'return_to_seller_shipping_fee_sst final_product_vat_tax final_shipping_vat_tax').split()}
    income.update(original_price='100', seller_discount='0', rsf_seller_protection_fee_claim_amount='5')
    sales, refund, fees, components, reason, schema = shopee_settlement(income, Decimal('105'))
    assert (sales, refund, fees, reason, schema) == (Decimal('100'), Decimal('0'), Decimal('5'), '', 'provider_original_discount')
    claim = next(item for item in components if item['field'] == 'rsf_seller_protection_fee_claim_amount')
    assert claim['amount'] == '5.000000' and claim['group'] == 'shipping'


def test_same_version_classified_fee_is_included_in_net_reconciliation():
    income = {'order_selling_price': '100', 'seller_return_refund': '0',
              'voucher_from_seller': '0', 'commission_fee': '0', 'seller_transaction_fee': '0',
              'order_ams_commission_fee': '0', 'seller_order_processing_fee': '0',
              'ads_escrow_top_up_fee_or_technical_support_fee': '0', 'actual_shipping_fee': '0',
              'reverse_shipping_fee': '0', 'buyer_paid_shipping_fee': '0', 'shopee_shipping_rebate': '0'}
    extra = [{'field': 'special_platform_fee', 'amount': '-5', 'group': 'other'}]
    sales, refund, fees, components, reason, schema = shopee_settlement(income, Decimal('95'), other_components=extra)
    assert sales == Decimal('100') and fees == Decimal('-5') and reason == ''
    assert components[-1] == extra[0]


@pytest.mark.parametrize('rows', [[], [SimpleNamespace(raw_fee_name='escrow_amount'), SimpleNamespace(raw_fee_name='escrow_amount')]])
def test_missing_or_duplicate_net_row_is_rejected(rows):
    with pytest.raises(ValidationError, match='净额缺失或重复'):
        require_single_net_row(rows, 'SHOP', 'ORDER')


def test_recent_actual_spend_retains_per_shop_prior_months():
    from apps.finance.summary_recent import merge_actual_spend_by_shop
    before = {'A': {'shop': 'A', 'monthly': [{'month': '2026-01'}], 'days': [{'date': '2026-01-03'}]},
              'B': {'shop': 'B', 'monthly': [{'month': '2026-01'}], 'days': [{'date': '2026-01-04'}]}}
    after = {'A': {'shop': 'A', 'monthly': [{'month': '2026-02'}], 'days': [{'date': '2026-02-03'}]},
             'B': {'shop': 'B', 'monthly': [{'month': '2026-02'}], 'days': [{'date': '2026-02-04'}]}}
    def merge(old, new):
        return old + new
    result = merge_actual_spend_by_shop(before, after, merge)
    assert [r['month'] for r in result['A']['monthly']] == ['2026-01', '2026-02']
    assert [r['date'] for r in result['B']['days']] == ['2026-01-04', '2026-02-04']


def _envelope(tenant=1, store=2, pk=3):
    return SimpleNamespace(tenant_id=tenant, store_id=store, pk=pk, payload_hash='synthetic-hash')


def _payload(*values):
    return {'responses': [{'payload': {'response': {'order_sn': 'ORDER', 'order_income': value}}} for value in values]}


def test_escrow_rejects_conflicting_same_version_and_cleans_up(monkeypatch):
    from apps.finance import summary_escrow as module
    monkeypatch.setattr(module, 'load_raw_payload', lambda _: _payload({'original_price': '1'}, {'original_price': '2'}))
    index = module.EscrowIndex()
    with pytest.raises(ValidationError, match='冲突'):
        with index:
            index.load([_envelope()], {'original_price'}, tenant_id=1, store_ids={2})
    assert index.db is None
    assert not index.directory.name or not __import__('pathlib').Path(index.directory.name).exists()


@pytest.mark.parametrize('envelope', [_envelope(tenant=99), _envelope(store=99)])
def test_escrow_scope_rejected_before_payload_access(monkeypatch, envelope):
    from apps.finance import summary_escrow as module
    def forbidden(_):
        pytest.fail('Out-of-scope payload must not be read')
    monkeypatch.setattr(module, 'load_raw_payload', forbidden)
    with module.EscrowIndex() as index:
        with pytest.raises(ValidationError, match='租户或店铺'):
            index.load([envelope], {'original_price'}, tenant_id=1, store_ids={2})


def test_escrow_keeps_envelope_identity_unknown_fees_and_hash(monkeypatch):
    from apps.finance import summary_escrow as module
    monkeypatch.setattr(module, 'load_raw_payload', lambda e: _payload({'original_price': str(e.pk), 'unmapped_fee': '4'}))
    with module.EscrowIndex() as index:
        index.load([_envelope(pk=3), _envelope(pk=4)], {'original_price'}, tenant_id=1, store_ids={2})
        assert index.get((2, 'ORDER', 3))['income'] == {'original_price': '3'}
        assert index.get((2, 'ORDER', 4))['income'] == {'original_price': '4'}
        assert index.get((2, 'ORDER', 3))['unmapped_income'] == {'unmapped_fee': '4'}
        assert index.get((2, 'ORDER', 3))['payload_hash'] == 'synthetic-hash'
        assert index.get((2, 'ORDER', 99)) is None


@pytest.mark.django_db
def test_zero_amount_other_fee_components_keep_each_transaction_identity(db):
    """Identically named zero fees from different orders must not share row IDs."""
    from datetime import date, datetime, timezone
    from apps.finance.models import PlatformFinanceTransaction
    from apps.finance.summary_database import collect
    from tests.test_sales_management import create_run

    from apps.integrations.store_authorization_service import create_store_authorization
    from apps.masterdata.models import StoreMaster
    from tests.test_sales_management import create_scope, user_for
    tenant, platform, store, _ = create_scope('zero-fee-row-identity')
    platform.platform_type = 'lazada'
    platform.save(update_fields=['platform_type'])
    user = user_for(tenant, 'zero-fee-row-identity')
    run = create_run(user.tenant, 'finance_transaction', 'zero-fee-row-identity', platform='lazada')
    other_store = StoreMaster.objects.create(tenant=tenant, platform=platform, code='zero-fee-other',
        name='Zero fee other', country_code='PH', currency='PHP', timezone='Asia/Manila')
    stores = [store, other_store]
    authorizations = [create_store_authorization(
        tenant=tenant, integration_config=run.sync_job.integration_config, store=target,
        platform='lazada', region='PH', platform_store_id=f'zero-fee-store-{index}',
        merchant_subject_id=f'zero-fee-store-{index}', shop_cipher='',
        credential_id=f'zero-fee-credential-{index}', token_id=f'zero-fee-token-{index}',
        allow_live_references=True, scopes=[], actor=user,
    ) for index, target in enumerate(stores)]
    # Two transaction rows deliberately have the same component name and zero amount.
    records = []
    for index, order_id in enumerate(('ORDER-A', 'ORDER-B')):
        target_store = stores[index]
        records.append(PlatformFinanceTransaction(
            tenant=user.tenant, platform='lazada', store=target_store, source_run=run,
            authorization=authorizations[index], source_key=f'zero-other-{index}', external_order_id=order_id,
            raw_fee_name='shared_zero_fee', fee_code='other', fee_category='other',
            raw_amount=0, signed_amount=0, currency='PHP',
            occurred_at_utc=datetime(2026, 10, 5, tzinfo=timezone.utc),
            business_date=date(2026, 10, 5), match_status='matched',
            normalization_version='test', payload_hash='b' * 64,
        ))
    PlatformFinanceTransaction.objects.bulk_create(records)
    source = collect(user, {'stores': [target.pk for target in stores], 'from': '2026-10-01', 'to': '2026-10-31'})
    rows = [row for fact in source['facts'] for row in fact.get('rows', [])
            if row.get('name') == 'shared_zero_fee']
    assert {row['id'] for row in rows} == {record.pk for record in records}
