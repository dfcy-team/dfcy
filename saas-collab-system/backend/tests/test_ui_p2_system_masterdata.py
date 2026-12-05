import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.accounts.models import CustomUser, InternalUserProfile
from apps.audit.models import OperationLog
from apps.finance.models import FinanceAuditLog
from apps.integrations.credential_service import reference_fingerprint, rotate_config_references
from apps.integrations.models import PlatformIntegrationConfig
from apps.masterdata.models import (
    CountrySiteMaster,
    PlatformMaster,
    PlatformSiteMaster,
    StatusChoices,
    StoreMaster,
    SupplierMaster,
    WarehouseMaster,
)
from apps.permissions.models import DataScope, Permission, Role, UserRole
from apps.permissions.role_catalog import sync_tenant_administrator_role
from apps.permissions.ui_p2_scopes import filter_master_data
from apps.suppliers.models import SupplierTask
from apps.tenants.models import Department, Tenant


pytestmark = pytest.mark.django_db


def create_user(tenant, username, user_type=CustomUser.UserType.INTERNAL, **kwargs):
    return CustomUser.objects.create_user(
        username=username,
        password="not-a-real-password",
        tenant=tenant,
        user_type=user_type,
        **kwargs,
    )


def grant(user, *permission_codes, scope_type=DataScope.ScopeType.ALL, scope_config=None):
    role = Role.objects.create(tenant=user.tenant, code=f"role-{user.username}", name=f"Role {user.username}")
    for code in permission_codes:
        permission, _ = Permission.objects.get_or_create(
            code=code,
            defaults={"name": code, "module": code.split(".")[0], "action": code.split(".", 1)[1]},
        )
        role.permissions.add(permission)
    UserRole.objects.create(tenant=user.tenant, user=user, role=role)
    DataScope.objects.create(
        tenant=user.tenant,
        role=role,
        scope_type=scope_type,
        config=scope_config or {},
    )
    return role


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def test_system_user_directory_is_tenant_filtered_and_masked():
    tenant = Tenant.objects.create(name="Tenant A", code="ui-p2-a")
    other = Tenant.objects.create(name="Tenant B", code="ui-p2-b")
    viewer = create_user(tenant, "directory-viewer")
    create_user(tenant, "visible-user", email="visible@example.com", phone="13800138000")
    create_user(other, "hidden-user", email="hidden@example.com", phone="13900139000")
    grant(viewer, "system.users.view")

    response = client_for(viewer).get("/api/internal/system/users/")

    assert response.status_code == 200
    assert response.data["success"] is True
    usernames = {item["username"] for item in response.data["data"]["results"]}
    assert usernames == {"directory-viewer", "visible-user"}
    visible = next(item for item in response.data["data"]["results"] if item["username"] == "visible-user")
    assert visible["email_masked"] == "v***@example.com"
    assert visible["phone_masked"] == "***8000"
    assert "email" not in visible and "phone" not in visible


def test_tenant_administrator_directory_is_complete_and_query_count_is_page_bounded():
    tenant = Tenant.objects.create(name="Admin tenant", code="ui-p2-admin-directory")
    other = Tenant.objects.create(name="Other tenant", code="ui-p2-admin-directory-other")
    Permission.objects.update_or_create(
        code="system.users.view",
        defaults={"name": "View users", "module": "system", "action": "users.view"},
    )
    administrator = create_user(tenant, "tenant-directory-admin")
    administrator_role = sync_tenant_administrator_role(tenant)
    UserRole.objects.create(tenant=tenant, user=administrator, role=administrator_role)
    for index in range(24):
        create_user(tenant, f"tenant-directory-user-{index:02d}")
    create_user(other, "foreign-directory-user")
    client = client_for(administrator)

    with CaptureQueriesContext(connection) as one_row_queries:
        one_row = client.get("/api/internal/system/users/?page=1&page_size=1")
    with CaptureQueriesContext(connection) as full_page_queries:
        full_page = client.get("/api/internal/system/users/?page=1&page_size=100")

    assert one_row.status_code == 200
    assert full_page.status_code == 200
    usernames = {item["username"] for item in full_page.data["data"]["results"]}
    assert full_page.data["data"]["count"] == 25
    assert "tenant-directory-admin" in usernames
    assert "tenant-directory-user-23" in usernames
    assert "foreign-directory-user" not in usernames
    # Page size may change the amount of serialized data, but it must not add
    # permission queries per row. Allow a small backend-specific margin while
    # keeping the regression independent from an exact SQL count.
    assert len(full_page_queries) <= len(one_row_queries) + 2


def test_system_permission_resolution_cache_never_survives_the_request():
    tenant = Tenant.objects.create(name="Cache tenant", code="ui-p2-request-cache")
    viewer = create_user(tenant, "request-cache-viewer")
    role = grant(viewer, "system.users.view")
    client = client_for(viewer)

    with CaptureQueriesContext(connection) as queries:
        first = client.get("/api/internal/system/users/?page_size=1")

    assert first.status_code == 200
    data_scope_queries = [
        query["sql"] for query in queries if "permissions_datascope" in query["sql"].lower()
    ]
    assert len(data_scope_queries) == 1

    role.permissions.clear()
    second = client.get("/api/internal/system/users/?page_size=1")

    assert second.status_code == 403


def test_permission_catalog_accepts_the_optimized_page_size_only_up_to_500():
    tenant = Tenant.objects.create(name="Catalog tenant", code="ui-p2-catalog-page-size")
    viewer = create_user(tenant, "catalog-viewer")
    grant(viewer, "system.roles.view")
    client = client_for(viewer)

    assert client.get("/api/internal/system/permissions/?page_size=500").status_code == 200
    assert client.get("/api/internal/system/permissions/?page_size=501").status_code == 400


def test_system_user_create_edit_masks_contacts_and_protects_business_links():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-user-contract")
    manager = create_user(tenant, "contract-manager")
    department = Department.objects.create(tenant=tenant, name="运营部")
    other_department = Department.objects.create(tenant=tenant, name="客服部")
    grant(manager, "system.users.manage")
    client = client_for(manager)

    response = client.post(
        "/api/internal/system/users/",
        {
            "username": "contract-user",
            "full_name": "张三",
            "email": "zhangsan@example.com",
            "phone": "13800138000",
            "initial_password": "not-a-real-password",
            "user_type": CustomUser.UserType.INTERNAL,
            "department_id": department.pk,
            "department_ids": [department.pk, other_department.pk],
        },
        format="json",
    )
    assert response.status_code == 201
    user = CustomUser.objects.get(username="contract-user")
    assert response.data["data"]["email_masked"] == "z***@example.com"
    assert response.data["data"]["phone_masked"] == "***8000"
    assert "email" not in response.data["data"] and "phone" not in response.data["data"]

    response = client.patch(
        f"/api/internal/system/users/{user.pk}/",
        {"full_name": "李四", "email": "lisi@example.com", "phone": "13900139000"},
        format="json",
    )
    assert response.status_code == 200
    user.refresh_from_db()
    assert (user.full_name, user.email, user.phone) == ("李四", "lisi@example.com", "13900139000")
    assert response.data["data"]["email_masked"] == "l***@example.com"
    assert response.data["data"]["phone_masked"] == "***9000"

    FinanceAuditLog.objects.create(
        tenant=tenant, actor=user, action="test", object_type="test", object_id="1"
    )
    response = client.delete(f"/api/internal/system/users/{user.pk}/")
    assert response.status_code == 409
    assert CustomUser.objects.filter(pk=user.pk).exists()

    deletable = create_user(tenant, "contract-deletable")
    response = client.delete(f"/api/internal/system/users/{deletable.pk}/")
    assert response.status_code == 200
    assert not CustomUser.objects.filter(pk=deletable.pk).exists()
    assert OperationLog.objects.filter(
        tenant=tenant,
        user=manager,
        module="system",
        action="user_delete",
        object_type="user",
        object_id=str(deletable.pk),
    ).exists()

    response = client.delete(f"/api/internal/system/users/{manager.pk}/")
    assert response.status_code == 409
    assert CustomUser.objects.filter(pk=manager.pk).exists()


def test_user_manager_cannot_control_tenant_admin_but_platform_can_cross_tenant():
    actor_tenant = Tenant.objects.create(name="Platform tenant", code="ui-p2-privileged-platform")
    target_tenant = Tenant.objects.create(name="Target tenant", code="ui-p2-privileged-target")
    manager = create_user(target_tenant, "privileged-manager")
    target_admin = create_user(target_tenant, "privileged-admin")
    retained_admin = create_user(target_tenant, "privileged-retained-admin")
    admin_role = sync_tenant_administrator_role(target_tenant)
    UserRole.objects.create(tenant=target_tenant, user=target_admin, role=admin_role)
    UserRole.objects.create(tenant=target_tenant, user=retained_admin, role=admin_role)
    grant(manager, "system.users.manage")
    platform = create_user(actor_tenant, "privileged-platform", is_superuser=True)
    manager_client = client_for(manager)
    target_url = f"?tenant_id={target_tenant.pk}"

    assert manager_client.post(
        f"/api/internal/system/users/{target_admin.pk}/password-reset/",
        {"new_password": "another-valid-password", "confirm_password": "another-valid-password"},
        format="json",
    ).status_code == 403
    assert manager_client.post(
        f"/api/internal/system/users/{target_admin.pk}/status/",
        {"is_active": False},
        format="json",
    ).status_code == 403
    assert manager_client.delete(f"/api/internal/system/users/{target_admin.pk}/").status_code == 403

    tenant_admin_client = client_for(retained_admin)
    same_tenant_reset = tenant_admin_client.post(
        f"/api/internal/system/users/{target_admin.pk}/password-reset/",
        {"new_password": "tenant-admin-reset-password", "confirm_password": "tenant-admin-reset-password"},
        format="json",
    )
    assert same_tenant_reset.status_code == 200
    target_admin.refresh_from_db()
    assert target_admin.check_password("tenant-admin-reset-password")

    platform_client = client_for(platform)
    reset = platform_client.post(
        f"/api/internal/system/users/{target_admin.pk}/password-reset/{target_url}",
        {"new_password": "another-valid-password", "confirm_password": "another-valid-password"},
        format="json",
    )
    assert reset.status_code == 200
    target_admin.refresh_from_db()
    assert target_admin.check_password("another-valid-password")
    deactivated = platform_client.post(
        f"/api/internal/system/users/{target_admin.pk}/status/{target_url}",
        {"is_active": False},
        format="json",
    )
    assert deactivated.status_code == 200
    deleted = platform_client.delete(
        f"/api/internal/system/users/{target_admin.pk}/{target_url}"
    )
    assert deleted.status_code == 200
    assert not CustomUser.objects.filter(pk=target_admin.pk).exists()


def test_system_user_directory_enforces_permission_bound_own_scope():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-own-scope")
    viewer = create_user(tenant, "scope-viewer")
    create_user(tenant, "other-user")
    grant(viewer, "system.users.view", scope_type=DataScope.ScopeType.OWN)

    response = client_for(viewer).get("/api/internal/system/users/")

    assert response.status_code == 200
    assert [item["username"] for item in response.data["data"]["results"]] == ["scope-viewer"]


def test_declared_permission_without_data_scope_is_rejected():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-missing-scope")
    viewer = create_user(tenant, "missing-scope-viewer")
    permission, _ = Permission.objects.get_or_create(
        code="system.users.view",
        defaults={"name": "View users", "module": "system", "action": "users.view"},
    )
    role = Role.objects.create(tenant=tenant, name="Missing scope", code="missing-scope")
    role.permissions.add(permission)
    UserRole.objects.create(tenant=tenant, user=viewer, role=role)

    response = client_for(viewer).get("/api/internal/system/users/")

    assert response.status_code == 403


def test_department_and_role_queries_enforce_department_scope():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-department-scope")
    department = Department.objects.create(tenant=tenant, name="Allowed department")
    other_department = Department.objects.create(tenant=tenant, name="Other department")
    viewer = create_user(tenant, "department-viewer")
    coworker = create_user(tenant, "department-coworker")
    secondary_only = create_user(tenant, "department-secondary-only")
    outsider = create_user(tenant, "department-outsider")
    InternalUserProfile.objects.create(tenant=tenant, user=viewer, department=department)
    InternalUserProfile.objects.create(tenant=tenant, user=coworker, department=department)
    secondary_profile = InternalUserProfile.objects.create(tenant=tenant, user=secondary_only)
    secondary_profile.departments.set([department])
    InternalUserProfile.objects.create(tenant=tenant, user=outsider, department=other_department)
    grant(
        viewer,
        "system.organization.view",
        "system.roles.view",
        "system.users.view",
        scope_type=DataScope.ScopeType.DEPARTMENT,
    )
    allowed_role = Role.objects.create(tenant=tenant, name="Allowed role", code="allowed-role")
    secondary_role = Role.objects.create(tenant=tenant, name="Secondary role", code="secondary-role")
    blocked_role = Role.objects.create(tenant=tenant, name="Blocked role", code="blocked-role")
    UserRole.objects.create(tenant=tenant, user=coworker, role=allowed_role)
    UserRole.objects.create(tenant=tenant, user=secondary_only, role=secondary_role)
    UserRole.objects.create(tenant=tenant, user=outsider, role=blocked_role)
    client = client_for(viewer)

    departments = client.get("/api/internal/system/departments/").data["data"]["results"]
    assert [item["id"] for item in departments] == [department.pk]
    roles = client.get("/api/internal/system/roles/").data["data"]["results"]
    role_codes = {item["code"] for item in roles}
    assert "allowed-role" in role_codes
    assert "secondary-role" in role_codes
    assert "blocked-role" not in role_codes
    users = client.get("/api/internal/system/users/").data["data"]["results"]
    assert {item["username"] for item in users} >= {"department-coworker", "department-secondary-only"}
    assert "department-outsider" not in {item["username"] for item in users}


def test_security_operations_requires_all_scope():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-security-scope")
    viewer = create_user(tenant, "scoped-security-viewer")
    grant(viewer, "security.operations.view", scope_type=DataScope.ScopeType.OWN)

    response = client_for(viewer).get("/api/internal/system/security-operations/")

    assert response.status_code == 403


def test_system_endpoints_reject_missing_permission_external_and_rpa():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-permission")
    plain_internal = create_user(tenant, "plain-internal")
    external = create_user(tenant, "external-user", CustomUser.UserType.EXTERNAL)
    rpa = create_user(tenant, "rpa-user", CustomUser.UserType.RPA)

    for user in (plain_internal, external, rpa):
        assert client_for(user).get("/api/internal/system/users/").status_code == 403
        assert client_for(user).get("/api/internal/master-data/platforms/").status_code == 403


def test_view_permissions_cannot_execute_system_or_master_data_writes():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-view-only")
    viewer = create_user(tenant, "view-only-user")
    grant(viewer, "system.users.view", "masterdata.view")
    client = client_for(viewer)

    assert client.get("/api/internal/system/users/").status_code == 200
    assert client.get("/api/internal/master-data/platforms/").status_code == 200
    assert client.post(
        "/api/internal/system/users/",
        {"username": "blocked-user", "initial_password": "not-a-real-password"},
        format="json",
    ).status_code == 403
    assert client.post(
        "/api/internal/master-data/platforms/",
        {"code": "blocked-platform", "name": "Blocked", "platform_type": "other"},
        format="json",
    ).status_code == 403


def test_department_uniqueness_and_cross_tenant_parent_are_enforced():
    tenant = Tenant.objects.create(name="Tenant A", code="ui-p2-department-a")
    other = Tenant.objects.create(name="Tenant B", code="ui-p2-department-b")
    manager = create_user(tenant, "org-manager")
    grant(manager, "system.organization.view", "system.organization.manage")
    client = client_for(manager)

    created = client.post("/api/internal/system/departments/", {"name": "Operations", "status": "active"}, format="json")
    assert created.status_code == 201
    duplicate = client.post("/api/internal/system/departments/", {"name": "Operations", "status": "active"}, format="json")
    assert duplicate.status_code == 400

    from apps.tenants.models import Department

    foreign_parent = Department.objects.create(tenant=other, name="Foreign")
    cross_tenant = client.post(
        "/api/internal/system/departments/",
        {"name": "Invalid child", "parent_id": foreign_parent.pk, "status": "active"},
        format="json",
    )
    assert cross_tenant.status_code == 400


def test_role_permission_and_data_scope_update_is_audited():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-role")
    manager = create_user(tenant, "role-manager")
    grant(manager, "system.roles.view", "system.roles.manage", "masterdata.view")
    target = Role.objects.create(tenant=tenant, name="Buyer", code="buyer")
    Permission.objects.get_or_create(
        code="masterdata.view",
        defaults={"name": "View master data", "module": "masterdata", "action": "view"},
    )

    response = client_for(manager).put(
        f"/api/internal/system/roles/{target.pk}/permissions/",
        {"permission_codes": ["masterdata.view"], "scope_type": "all", "scope_config": {}},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["data"]["permission_codes"] == ["masterdata.view"]
    assert DataScope.objects.get(role=target).scope_type == DataScope.ScopeType.ALL
    audit = OperationLog.objects.get(tenant=tenant, action="role_permissions_update", object_id=str(target.pk))
    assert audit.after_data["data_scopes"] == [
        {"scope_type": "all", "config": {}}
    ]


def test_role_permission_update_rejects_permissions_the_manager_cannot_delegate():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-role-delegation")
    manager = create_user(tenant, "role-delegation-manager")
    grant(manager, "system.roles.view", "system.roles.manage")
    target = Role.objects.create(tenant=tenant, name="Buyer", code="buyer-delegation")
    restricted_permission, _ = Permission.objects.get_or_create(
        code="integrations.credential.rotate",
        defaults={"name": "Rotate credentials", "module": "integrations", "action": "credential.rotate"},
    )
    target.permissions.add(restricted_permission)

    response = client_for(manager).put(
        f"/api/internal/system/roles/{target.pk}/permissions/",
        {
            "permission_codes": [],
            "scope_type": "all",
            "scope_config": {},
        },
        format="json",
    )

    assert response.status_code == 403
    assert target.permissions.filter(code="integrations.credential.rotate").exists()


@pytest.mark.parametrize("legacy_scope_type", ["department", "department_tree", "own"])
def test_role_permission_update_rejects_legacy_scope_without_rewriting_existing_record(legacy_scope_type):
    tenant = Tenant.objects.create(name="Tenant", code=f"legacy-scope-{legacy_scope_type}")
    manager = create_user(tenant, f"legacy-manager-{legacy_scope_type}")
    grant(manager, "system.roles.view", "system.roles.manage")
    target = Role.objects.create(tenant=tenant, name="Legacy role", code=f"legacy-{legacy_scope_type}")
    existing = DataScope.objects.create(
        tenant=tenant,
        role=target,
        scope_type=legacy_scope_type,
        config={},
    )
    client = client_for(manager)

    listed = client.get("/api/internal/system/roles/")
    assert listed.status_code == 200
    row = next(item for item in listed.data["data"]["results"] if item["id"] == target.pk)
    assert row["data_scopes"] == [{"scope_type": legacy_scope_type, "config": {}}]

    response = client.put(
        f"/api/internal/system/roles/{target.pk}/permissions/",
        {"permission_codes": [], "scope_type": legacy_scope_type, "scope_config": {}},
        format="json",
    )
    assert response.status_code == 400
    existing.refresh_from_db()
    assert existing.scope_type == legacy_scope_type


def test_role_business_scope_accepts_tenant_objects_and_rejects_legacy_or_foreign_keys():
    tenant = Tenant.objects.create(name="Tenant", code="business-scope-tenant")
    other = Tenant.objects.create(name="Other", code="business-scope-other")
    manager = create_user(tenant, "business-scope-manager")
    grant(manager, "system.roles.view", "system.roles.manage")
    target = Role.objects.create(tenant=tenant, name="Business role", code="business-scope-role")
    platform = PlatformMaster.objects.create(
        tenant=tenant, code="local-platform", name="Local platform", platform_type="other"
    )
    foreign_platform = PlatformMaster.objects.create(
        tenant=other, code="foreign-platform", name="Foreign platform", platform_type="other"
    )
    client = client_for(manager)

    accepted = client.put(
        f"/api/internal/system/roles/{target.pk}/permissions/",
        {
            "permission_codes": [],
            "scope_type": "custom",
            "scope_config": {"platform_ids": [platform.pk]},
        },
        format="json",
    )
    assert accepted.status_code == 200
    assert DataScope.objects.get(role=target).config == {"platform_ids": [platform.pk]}

    legacy_key = client.put(
        f"/api/internal/system/roles/{target.pk}/permissions/",
        {
            "permission_codes": [],
            "scope_type": "custom",
            "scope_config": {"department_ids": [1]},
        },
        format="json",
    )
    assert legacy_key.status_code == 400

    foreign_key = client.put(
        f"/api/internal/system/roles/{target.pk}/permissions/",
        {
            "permission_codes": [],
            "scope_type": "custom",
            "scope_config": {"platform_ids": [foreign_platform.pk]},
        },
        format="json",
    )
    assert foreign_key.status_code == 400
    assert DataScope.objects.get(role=target).config == {"platform_ids": [platform.pk]}


def test_role_scope_options_return_only_target_tenant_business_dimensions():
    tenant = Tenant.objects.create(name="Tenant", code="scope-options-tenant")
    other = Tenant.objects.create(name="Other", code="scope-options-other")
    manager = create_user(tenant, "scope-options-manager")
    grant(manager, "system.roles.manage")

    platform = PlatformMaster.objects.create(
        tenant=tenant, code="platform", name="Platform", platform_type="other"
    )
    other_platform = PlatformMaster.objects.create(
        tenant=other, code="other-platform", name="Other platform", platform_type="other"
    )
    site = CountrySiteMaster.objects.create(
        tenant=tenant, code="ph", name="Philippines", country_code="PH", currency="PHP"
    )
    StoreMaster.objects.create(
        tenant=tenant,
        platform=platform,
        code="store",
        name="Store",
        country_code="PH",
        currency="PHP",
    )
    WarehouseMaster.objects.create(
        tenant=tenant,
        code="warehouse",
        name="Warehouse",
        country_code="PH",
        warehouse_type=WarehouseMaster.WarehouseType.OWNED,
    )
    SupplierMaster.objects.create(tenant=tenant, code="supplier", name="Supplier")
    CountrySiteMaster.objects.create(
        tenant=other, code="us", name="United States", country_code="US", currency="USD"
    )

    response = client_for(manager).get("/api/internal/system/role-scope-options/")

    assert response.status_code == 200
    data = response.data["data"]
    assert set(data) == {"platforms", "sites", "stores", "warehouses", "suppliers"}
    assert [item["id"] for item in data["platforms"]] == [platform.pk]
    assert [item["id"] for item in data["sites"]] == [site.pk]
    assert other_platform.pk not in {item["id"] for item in data["platforms"]}


def test_user_role_assignment_uses_users_manage_without_roles_view():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-role-assignment")
    manager = create_user(tenant, "user-role-manager")
    target = create_user(tenant, "role-target")
    grant(manager, "system.users.manage")
    assignable = Role.objects.create(tenant=tenant, name="Operator", code="operator")
    client = client_for(manager)

    options = client.get("/api/internal/system/user-role-options/?page=1&page_size=100")
    assigned = client.put(
        f"/api/internal/system/users/{target.pk}/roles/",
        {"role_codes": [assignable.code]},
        format="json",
    )

    assert options.status_code == 200
    assert assignable.code in {item["code"] for item in options.data["data"]["results"]}
    assert assigned.status_code == 200
    assert assigned.data["data"]["roles"] == [assignable.code]
    assert OperationLog.objects.filter(
        tenant=tenant,
        action="user_roles_update",
        object_id=str(target.pk),
    ).exists()


def test_role_options_exclude_undelegable_fields_before_pagination_and_save_still_rejects():
    tenant = Tenant.objects.create(name="Role option grants", code="role-option-grants")
    manager = create_user(tenant, "role-option-manager")
    target = create_user(tenant, "role-option-target")
    grant(manager, "system.users.manage")
    allowed = Role.objects.create(tenant=tenant, name="Z assignable", code="assignable")
    blocked = Role.objects.create(tenant=tenant, name="A blocked field role", code="blocked-field")
    field = Permission.objects.get(code="field.employee_readonly.products.id.view")
    blocked.permissions.add(field)
    client = client_for(manager)

    options = client.get("/api/internal/system/user-role-options/?page_size=1")
    assert options.status_code == 200
    result = options.data["data"]
    assert result["count"] == 2  # The manager's role and the empty assignable role.
    all_options = client.get("/api/internal/system/user-role-options/?page_size=100").data["data"]["results"]
    assert allowed.code in {item["code"] for item in all_options}
    assert blocked.code not in {item["code"] for item in all_options}
    rejected = client.put(f"/api/internal/system/users/{target.pk}/roles/", {"role_codes": [blocked.code]}, format="json")
    assert rejected.status_code == 403
    assert "无权转授" in rejected.data["message"]
    assert field.code not in rejected.data["message"]
    assert not UserRole.objects.filter(user=target).exists()


def test_tenant_administrator_options_and_save_include_field_role_but_stay_tenant_local():
    tenant = Tenant.objects.create(name="Admin field options", code="admin-field-options")
    other = Tenant.objects.create(name="Other field options", code="other-field-options")
    administrator = create_user(tenant, "field-option-admin")
    target = create_user(tenant, "field-option-admin-target")
    admin_role = sync_tenant_administrator_role(tenant)
    UserRole.objects.create(tenant=tenant, user=administrator, role=admin_role)
    field = Permission.objects.get(code="field.employee_readonly.products.id.view")
    assigned_role = Role.objects.create(tenant=tenant, name="Field operator", code="field-operator")
    assigned_role.permissions.add(field)
    foreign_role = Role.objects.create(tenant=other, name="Foreign field operator", code="foreign-field-operator")
    foreign_role.permissions.add(field)
    client = client_for(administrator)

    options = client.get("/api/internal/system/user-role-options/?page_size=100").data["data"]["results"]
    assert assigned_role.code in {item["code"] for item in options}
    assert foreign_role.code not in {item["code"] for item in options}
    assigned = client.put(f"/api/internal/system/users/{target.pk}/roles/", {"role_codes": [assigned_role.code]}, format="json")
    assert assigned.status_code == 200
    assert list(UserRole.objects.filter(user=target).values_list("role_id", flat=True)) == [assigned_role.pk]


def test_user_role_assignment_enforces_target_and_assignable_role_scopes():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-role-assignment-scope")
    manager = create_user(tenant, "scoped-role-manager")
    allowed_target = create_user(tenant, "allowed-role-target")
    blocked_target = create_user(tenant, "blocked-role-target")
    allowed_role = Role.objects.create(tenant=tenant, name="Allowed role", code="allowed-role")
    blocked_role = Role.objects.create(tenant=tenant, name="Blocked role", code="blocked-role")
    grant(
        manager,
        "system.users.manage",
        scope_type=DataScope.ScopeType.CUSTOM,
        scope_config={"user_ids": [allowed_target.pk], "role_ids": [allowed_role.pk]},
    )
    client = client_for(manager)

    options = client.get("/api/internal/system/user-role-options/")
    assert [item["code"] for item in options.data["data"]["results"]] == [allowed_role.code]
    assert client.put(
        f"/api/internal/system/users/{allowed_target.pk}/roles/",
        {"role_codes": [blocked_role.code]},
        format="json",
    ).status_code == 403
    assert client.put(
        f"/api/internal/system/users/{blocked_target.pk}/roles/",
        {"role_codes": [allowed_role.code]},
        format="json",
    ).status_code == 404
    assert client.put(
        f"/api/internal/system/users/{allowed_target.pk}/roles/",
        {"role_codes": [allowed_role.code]},
        format="json",
    ).status_code == 200


def test_role_collection_exposes_second_page_and_total_count():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-role-pagination")
    viewer = create_user(tenant, "role-pagination-viewer")
    grant(viewer, "system.roles.view")
    for index in range(25):
        Role.objects.create(tenant=tenant, name=f"Role {index:02d}", code=f"page-role-{index:02d}")

    response = client_for(viewer).get("/api/internal/system/roles/?page=2&page_size=20")

    assert response.status_code == 200
    assert response.data["data"]["count"] == 26
    assert len(response.data["data"]["results"]) == 6
    assert response.data["data"]["previous"] is not None
    assert response.data["data"]["next"] is None


def test_master_data_is_tenant_filtered_and_codes_are_unique_per_tenant():
    tenant = Tenant.objects.create(name="Tenant A", code="ui-p2-master-a")
    other = Tenant.objects.create(name="Tenant B", code="ui-p2-master-b")
    manager = create_user(tenant, "master-manager")
    grant(manager, "masterdata.view", "masterdata.manage")
    PlatformMaster.objects.create(tenant=other, code="demo-platform", name="Foreign", platform_type="other")
    client = client_for(manager)

    created = client.post(
        "/api/internal/master-data/platforms/",
        {"code": "demo-platform", "name": "Demo platform", "platform_type": "other"},
        format="json",
    )
    assert created.status_code == 201
    listed = client.get("/api/internal/master-data/platforms/")
    assert [item["code"] for item in listed.data["data"]["results"]] == ["demo-platform"]
    duplicate = client.post(
        "/api/internal/master-data/platforms/",
        {"code": "demo-platform", "name": "Duplicate", "platform_type": "other"},
        format="json",
    )
    assert duplicate.status_code == 400


def test_master_data_custom_scope_filters_list_detail_and_status_actions():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-master-scope")
    manager = create_user(tenant, "scoped-master-manager")
    allowed = PlatformMaster.objects.create(
        tenant=tenant, code="allowed-platform", name="Allowed", platform_type="other"
    )
    blocked = PlatformMaster.objects.create(
        tenant=tenant, code="blocked-platform", name="Blocked", platform_type="other"
    )
    grant(
        manager,
        "masterdata.view",
        "masterdata.manage",
        scope_type=DataScope.ScopeType.CUSTOM,
        scope_config={"platform_ids": [allowed.pk]},
    )
    client = client_for(manager)

    listed = client.get("/api/internal/master-data/platforms/")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.data["data"]["results"]] == [allowed.pk]
    assert client.get(f"/api/internal/master-data/platforms/{blocked.pk}/").status_code == 404
    assert client.post(
        f"/api/internal/master-data/platforms/{blocked.pk}/status/",
        {"status": "inactive"},
        format="json",
    ).status_code == 404
    allowed_status = client.post(
        f"/api/internal/master-data/platforms/{allowed.pk}/status/",
        {"status": "inactive"},
        format="json",
    )
    assert allowed_status.status_code == 200
    assert client.post(
        "/api/internal/master-data/platforms/",
        {"code": "new-platform", "name": "New", "platform_type": "other"},
        format="json",
    ).status_code == 403


def test_store_rejects_platform_outside_tenant_scope():
    tenant = Tenant.objects.create(name="Tenant A", code="ui-p2-store-scope-a")
    other = Tenant.objects.create(name="Tenant B", code="ui-p2-store-scope-b")
    manager = create_user(tenant, "store-manager")
    grant(manager, "masterdata.view", "masterdata.manage")
    foreign_platform = PlatformMaster.objects.create(
        tenant=other, code="foreign-platform", name="Foreign", platform_type="other"
    )

    response = client_for(manager).post(
        "/api/internal/master-data/stores/",
        {
            "platform_id": foreign_platform.pk,
            "code": "invalid-store",
            "name": "Invalid store",
            "country_code": "SG",
            "currency": "SGD",
        },
        format="json",
    )

    assert response.status_code == 400


def test_parent_business_scope_includes_platform_site_store_and_warehouse_descendants():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-parent-scope")
    manager = create_user(tenant, "parent-scope-manager")
    platform = PlatformMaster.objects.create(tenant=tenant, code="parent", name="Parent", platform_type="other")
    platform_site = PlatformSiteMaster.objects.create(
        tenant=tenant, platform=platform, site_code="sg", name="Singapore", country_code="SG"
    )
    store = StoreMaster.objects.create(
        tenant=tenant, platform=platform, platform_site=platform_site,
        code="parent-store", name="Store", country_code="SG", currency="SGD",
    )
    warehouse = WarehouseMaster.objects.create(
        tenant=tenant, service_platform=platform, code="parent-warehouse", name="Warehouse",
        country_code="SG", warehouse_type="platform", owner_store=store,
    )
    grant(
        manager,
        "masterdata.view",
        scope_type=DataScope.ScopeType.CUSTOM,
        scope_config={"platform_ids": [platform.pk]},
    )

    assert filter_master_data(
        manager, PlatformSiteMaster.objects.all(), "masterdata.view", "platform-sites"
    ).filter(pk=platform_site.pk).exists()
    assert filter_master_data(
        manager, StoreMaster.objects.all(), "masterdata.view", "stores"
    ).filter(pk=store.pk).exists()
    assert filter_master_data(
        manager, WarehouseMaster.objects.all(), "masterdata.view", "warehouses"
    ).filter(pk=warehouse.pk).exists()


def test_site_scope_includes_matching_platform_sites():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-site-platform-site")
    manager = create_user(tenant, "site-platform-site-manager")
    platform = PlatformMaster.objects.create(tenant=tenant, code="site-parent", name="Parent", platform_type="other")
    site = CountrySiteMaster.objects.create(
        tenant=tenant, code="sg", name="Singapore", country_code="SG", currency="SGD",
    )
    matching = PlatformSiteMaster.objects.create(
        tenant=tenant, platform=platform, site_code="sg", name="Singapore", country_code="SG",
    )
    blocked = PlatformSiteMaster.objects.create(
        tenant=tenant, platform=platform, site_code="us", name="United States", country_code="US",
    )
    grant(
        manager,
        "masterdata.view",
        scope_type=DataScope.ScopeType.CUSTOM,
        scope_config={"site_ids": [site.pk]},
    )

    visible_ids = set(filter_master_data(
        manager, PlatformSiteMaster.objects.all(), "masterdata.view", "platform-sites"
    ).values_list("pk", flat=True))
    assert matching.pk in visible_ids
    assert blocked.pk not in visible_ids


def test_platform_with_active_store_cannot_be_disabled():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-reference")
    manager = create_user(tenant, "reference-manager")
    grant(manager, "masterdata.view", "masterdata.manage")
    platform = PlatformMaster.objects.create(tenant=tenant, code="platform", name="Platform", platform_type="other")
    StoreMaster.objects.create(
        tenant=tenant,
        platform=platform,
        code="store",
        name="Store",
        country_code="SG",
        currency="SGD",
        status=StatusChoices.ACTIVE,
    )

    response = client_for(manager).post(
        f"/api/internal/master-data/platforms/{platform.pk}/status/",
        {"status": "inactive"},
        format="json",
    )

    assert response.status_code == 409
    platform.refresh_from_db()
    assert platform.status == StatusChoices.ACTIVE


def test_supplier_with_active_task_cannot_be_disabled():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-supplier-reference")
    manager = create_user(tenant, "supplier-reference-manager")
    grant(manager, "masterdata.view", "masterdata.manage")
    supplier = SupplierMaster.objects.create(tenant=tenant, code="supplier", name="Supplier")
    SupplierTask.objects.create(
        tenant=tenant,
        supplier_id=supplier.pk,
        task_no="demo-task",
        sku_code="demo-sku",
        production_quantity=10,
        status=SupplierTask.Status.IN_PROGRESS,
    )

    response = client_for(manager).post(
        f"/api/internal/master-data/suppliers/{supplier.pk}/status/",
        {"status": "inactive"},
        format="json",
    )

    assert response.status_code == 409
    supplier.refresh_from_db()
    assert supplier.status == StatusChoices.ACTIVE


def test_supplier_contacts_are_never_returned_in_plaintext():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-supplier")
    manager = create_user(tenant, "supplier-manager")
    grant(manager, "masterdata.view", "masterdata.manage")
    SupplierMaster.objects.create(
        tenant=tenant,
        code="supplier",
        name="Supplier",
        contact_alias="Contact A",
        contact_email="contact@example.com",
        contact_phone="13800138888",
    )

    item = client_for(manager).get("/api/internal/master-data/suppliers/").data["data"]["results"][0]
    assert item["contact_email_masked"] == "c***@example.com"
    assert item["contact_phone_masked"] == "***8888"
    assert "contact_email" not in item and "contact_phone" not in item


def test_security_operations_exposes_only_credential_metadata():
    tenant = Tenant.objects.create(name="Tenant", code="ui-p2-security")
    viewer = create_user(tenant, "security-viewer")
    grant(viewer, "security.operations.view")
    config = PlatformIntegrationConfig.objects.create(
        tenant=tenant,
        platform="other",
        account_alias="demo-alias",
        environment="sandbox",
        status="disabled",
        created_by=viewer,
    )
    credential_id = "synthetic-credential-demo"
    token_id = "synthetic-token-demo"
    rotate_config_references(
        config,
        credential_id=credential_id,
        token_id=token_id,
        version=2,
        actor=viewer,
    )

    response = client_for(viewer).get("/api/internal/system/security-operations/")

    assert response.status_code == 200
    serialized = str(response.data)
    assert "demo-alias" in serialized
    assert reference_fingerprint(credential_id, token_id) in serialized
    assert credential_id not in serialized and token_id not in serialized
    assert response.data["data"]["credential_contract"] == "alias_fingerprint_reference_only"
