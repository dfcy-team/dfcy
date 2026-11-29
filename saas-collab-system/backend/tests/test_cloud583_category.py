from apps.sales_management.category_inventory import CategoryQuery, category_scope_ids
from apps.sales_management.spu_inventory import group_product_rows, summarize_variants


def test_blank_category_selection_is_empty_filter():
    query = CategoryQuery(data={'category_ids': ''})
    assert query.is_valid(), query.errors
    assert query.validated_data['category_ids'] == set()


def test_category_and_explicit_selection_use_intersection_in_tenant_catalog():
    # The view builds this map from ProductCategory.objects.filter(tenant_id=actor.tenant_id).
    categories = {10: {'parent_id': None}, 11: {'parent_id': 10},
                  20: {'parent_id': None}, 21: {'parent_id': 20}}
    assert category_scope_ids(categories, 10, {20}) == set()
    assert category_scope_ids(categories, 10, {10}) == {10, 11}
    assert category_scope_ids(categories, None, {20}) == {20, 21}


def test_unknown_variant_stock_remains_incomplete_not_zero():
    summary = summarize_variants([
        {'code': 'SKU-A', 'available': None, 'sales': 2},
        {'code': 'SKU-B', 'available': 0, 'sales': 0},
    ])
    assert summary['inventory_complete'] is False
    assert summary['unknown_stock_sku_count'] == 1
    assert summary['available'] == 0


def test_spu_rows_have_deterministic_code_order():
    products = [
        {'id': 2, 'spu_id': 20, 'sku_code': 'B-1', 'spu__spu_code': 'SPU-B'},
        {'id': 1, 'spu_id': 10, 'sku_code': 'A-1', 'spu__spu_code': 'SPU-A'},
    ]
    rows = group_product_rows(products, {}, {})
    assert [row['code'] for row in rows] == ['SPU-A', 'SPU-B']
