from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.core.exceptions import ValidationError as DjangoValidationError

from apps.supply_chain.cost_models import HistoricalShipmentTaxRevision, ShipmentPayableTax
from apps.supply_chain.historical_tax_projection import current_tax, latest_tax_rows
from apps.supply_chain import historical_tax, costs, services
from apps.supply_chain.models import domain_write, BusinessEvent
from tests.test_supply_chain_v2_costs import pilot
from tests.test_supply_chain_v2_foundation import world


@pytest.mark.django_db
def test_append_only_revision_overrides_imported_snapshot_in_cost_projections(world):
    actor, api, shipment = pilot(world)
    with domain_write():
        imported = ShipmentPayableTax.objects.create(
            tenant=world['tenant'], created_by=actor, shipment=shipment,
            taxable_amount=Decimal('10'), tax_rate=Decimal('6'),
            added_tax_amount=Decimal('0.60'), reason='imported snapshot')
        revision = HistoricalShipmentTaxRevision.objects.create(
            tenant=world['tenant'], created_by=actor, shipment=shipment,
            sequence=1, taxable_amount=Decimal('12'), personal_amount=Decimal('8'),
            tax_rate=Decimal('13'), added_tax_amount=Decimal('1.56'),
            source_version=shipment.version, reason='verified correction', request_key='vm629-projection')

    assert current_tax(shipment).pk == revision.pk
    assert latest_tax_rows(world['tenant'].pk, [shipment.pk])[shipment.pk].pk == revision.pk
    assert imported.added_tax_amount == Decimal('0.60')
    with pytest.raises(ValidationError, match='不能改写'):
        imported.reason = 'mutated'
        imported.save()
    with pytest.raises(ValidationError, match='不能改写'):
        revision.reason = 'mutated'
        revision.save()


@pytest.mark.django_db
def test_projection_is_tenant_scoped(world):
    actor, api, shipment = pilot(world)
    rows = latest_tax_rows(world['tenant'].pk + 999999, [shipment.pk])
    assert shipment.pk not in rows


@pytest.mark.django_db
def test_other_tenant_manager_cannot_save_tax_revision(world):
    from apps.tenants.models import Tenant
    from tests.test_supply_chain_v2_foundation import internal_user
    from rest_framework.exceptions import NotFound
    actor, api, shipment = pilot(world)
    _mark_imported(actor, shipment)
    outsider = internal_user({'tenant': Tenant.objects.create(name='Other tax tenant', code='other-tax')},
                             username='other-tax-manager')
    with pytest.raises(NotFound):
        historical_tax.save(outsider, shipment.pk, _body(actor, shipment), 'vm629-cross-tenant-tax')
    assert not HistoricalShipmentTaxRevision.objects.filter(shipment=shipment).exists()


@pytest.mark.django_db
def test_save_updates_real_classification_atomically(world):
    from apps.supply_chain.payable_classifications import classification_data, save_classification
    actor, api, shipment = pilot(world)
    _mark_imported(actor, shipment)
    due = Decimal(costs.payment_summary(actor, 'shipment', shipment.pk)['summary']['due_amount'])
    save_classification(actor, 'shipment', shipment.pk, {
        'expected_version': 0, 'expected_source_version': shipment.version,
        'expected_payable_amount': due, 'currency': 'CNY',
        'corporate_amount': due, 'personal_amount': Decimal('0'),
        'reason': '确认历史单据币种',
    }, 'vm629-tax-initial-classification')
    shipment.refresh_from_db()
    body = _body(actor, shipment)
    saved = historical_tax.save(actor, shipment.pk, body, 'vm629-tax-real-classification')
    state = classification_data(actor, 'shipment', shipment.pk)
    assert Decimal(state['corporate_amount']) == Decimal('13.20')
    assert Decimal(state['personal_amount']) == Decimal('8')
    assert Decimal(state['payable_amount']) == Decimal('21.20')
    assert state['currency'] == 'CNY' and state['stale'] is False
    assert current_tax(shipment).pk == saved.pk


def _mark_imported(actor, shipment):
    with domain_write():
        services._event(actor, shipment, 'historical_imported', 'vm629-import',
                        {'shipment_id': shipment.pk})


def _body(actor, shipment, *, expected_version=0, taxable='12', personal='8', rate='10'):
    summary = costs.payment_summary(actor, 'shipment', shipment.pk)['summary']
    return {'expected_source_version': shipment.version, 'expected_version': expected_version,
            'taxable_amount': taxable, 'personal_amount': personal, 'tax_rate': rate,
            'reason': '核对历史单据原始税额'}


def _stub_classification(monkeypatch):
    from apps.supply_chain import payable_classifications
    monkeypatch.setattr(payable_classifications, 'classification_data',
                        lambda *args, **kwargs: {'currency': 'CNY', 'version': 0})
    monkeypatch.setattr(payable_classifications, 'save_classification', lambda *args, **kwargs: None)


@pytest.mark.django_db
def test_save_is_idempotent_and_readback_projects_latest_revision(world, monkeypatch):
    actor, api, shipment = pilot(world)
    _stub_classification(monkeypatch)
    _mark_imported(actor, shipment)
    body = _body(actor, shipment)
    first = historical_tax.save(actor, shipment.pk, body, 'vm629-tax-save')
    second = historical_tax.save(actor, shipment.pk, body, 'vm629-tax-save')
    assert first.pk == second.pk
    assert HistoricalShipmentTaxRevision.objects.filter(shipment=shipment).count() == 1
    assert current_tax(shipment).pk == first.pk
    assert first.sequence == 1 and first.added_tax_amount == Decimal('1.20')
    shipment.refresh_from_db()
    assert shipment.version == body['expected_source_version'] + 1


@pytest.mark.django_db
def test_save_rejects_stale_source_and_revision_version(world, monkeypatch):
    from rest_framework.exceptions import ValidationError as APIValidationError
    actor, api, shipment = pilot(world)
    _stub_classification(monkeypatch)
    _mark_imported(actor, shipment)
    body = _body(actor, shipment)
    first = historical_tax.save(actor, shipment.pk, body, 'vm629-tax-v1')
    stale_source = {**body, 'expected_version': 1}
    with pytest.raises((APIValidationError, DjangoValidationError)):
        historical_tax.save(actor, shipment.pk, stale_source, 'vm629-stale-source')
    stale_revision = _body(actor, shipment, expected_version=0)
    stale_revision['expected_source_version'] = shipment.version
    with pytest.raises((APIValidationError, DjangoValidationError)):
        historical_tax.save(actor, shipment.pk, stale_revision, 'vm629-stale-revision')
    assert list(HistoricalShipmentTaxRevision.objects.filter(shipment=shipment).values_list('pk', flat=True)) == [first.pk]


@pytest.mark.django_db
def test_save_rejects_tax_below_paid_floor(world, monkeypatch):
    from rest_framework.exceptions import ValidationError as APIValidationError
    actor, api, shipment = pilot(world)
    _stub_classification(monkeypatch)
    _mark_imported(actor, shipment)
    original = costs.payment_summary

    def with_paid_floor(*args, **kwargs):
        data = original(*args, **kwargs)
        data['summary']['paid_amount'] = '9999'
        return data

    monkeypatch.setattr(costs, 'payment_summary', with_paid_floor)
    with pytest.raises((APIValidationError, DjangoValidationError)):
        historical_tax.save(actor, shipment.pk, _body(actor, shipment), 'vm629-paid-floor')
    assert not HistoricalShipmentTaxRevision.objects.filter(shipment=shipment).exists()
