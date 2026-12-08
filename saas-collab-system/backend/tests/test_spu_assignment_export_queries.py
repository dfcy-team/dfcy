import csv
import io

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.accounts.models import CustomUser
from apps.products.models import ProductSPU, ProductSPUAssignment
from apps.products.views import product_spu_export
from apps.tenants.models import Tenant
from apps.permissions.models import Permission, Role, UserRole, DataScope


@pytest.mark.django_db
def test_csv_export_assignment_fields_do_not_introduce_per_spu_queries():
    tenant = Tenant.objects.create(name="Assignment export", code="assignment-export")
    actor = CustomUser.objects.create_user(username="assignment-export-root", tenant=tenant, user_type="internal")
    permission, _ = Permission.objects.get_or_create(code="products.master.view", defaults={"name":"View products", "module":"products", "action":"master.view"})
    role = Role.objects.create(tenant=tenant, code="export-reader", name="Export reader")
    role.permissions.add(permission)
    UserRole.objects.create(tenant=tenant, user=actor, role=role)
    DataScope.objects.create(tenant=tenant, role=role, scope_type="all", config={})
    factory = APIRequestFactory()

    def add_spu(index):
        spu = ProductSPU.objects.create(tenant=tenant, spu_code=f"EXPORT-{index}", product_name=f"Product {index}")
        assignment = ProductSPUAssignment.objects.create(spu=spu, leader=actor)
        assignment.owners.add(actor)

    def export():
        request = factory.get("/api/internal/products/spus/export/")
        force_authenticate(request, user=actor)
        with CaptureQueriesContext(connection) as queries:
            response = product_spu_export(request)
            assert response.status_code == 200
            rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        import json,re
        from collections import Counter
        from pathlib import Path
        counts=Counter(re.sub(r"\b\d+\b", "?", row["sql"]) for row in queries.captured_queries)
        import os
        target=Path(os.environ["PYTHONPATH"])/f"csv-query-diagnostic-{len(rows)}.json"
        target.write_text(json.dumps(dict(counts),indent=2),encoding="utf-8")
        return len(queries), rows

    add_spu(0)
    first_count, first_rows = export()
    for index in range(1, 8):
        add_spu(index)
    many_count, many_rows = export()
    assert many_count <= first_count + 1, {"counts": (first_count, many_count)}
    assert len(first_rows) == 2
    assert len(many_rows) == 9
    assert first_rows[0] == many_rows[0]
    assert len(many_rows[0]) == 14
