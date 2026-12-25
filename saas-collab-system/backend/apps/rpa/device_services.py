"""Import trusted, tenant-scoped exports without activating cutover."""
import hashlib
import re

from django.db import transaction
from django.utils import timezone
from . import integration_v1 as api
from .models import RPAAgent, RPAStoreBinding, RPATool


@transaction.atomic
def reconcile(*, tenant_id, records, apply=False):
    results = []
    for row in records:
        api.exact(row, "tenant_id agent_id store_id environment_ref seller_ref")
        api.require(row["tenant_id"] == tenant_id and api.ident(row["store_id"]), "FORBIDDEN")
        agents = RPAAgent.objects.filter(tenant_id=tenant_id, pk=row["agent_id"], execution_mode="production")
        agent = (agents.select_for_update() if apply else agents).first()
        api.require(agent, "FORBIDDEN")
        qs = RPAStoreBinding.objects.filter(agent=agent)
        existing = qs.filter(store_id=row["store_id"]).first()
        environment = row["environment_ref"] or None
        seller = row["seller_ref"] or ""
        api.require((environment is None or api.ident(environment)) and (not seller or api.ident(seller)))
        if existing:
            state = "unchanged" if (existing.environment_ref,existing.seller_ref) == (environment,seller) else "conflict"
        elif environment and qs.filter(environment_ref=environment).exists():
            state = "conflict"
        else:
            state = "pending"
            if apply:
                RPAStoreBinding.objects.create(agent=agent, store_id=row["store_id"], environment_ref=environment,
                    seller_ref=seller, history=[{"source":"legacy","version":1}])
        results.append(dict(store_id=row["store_id"],agent_id=agent.pk,state=state))
    return results


def _unique_mall(pages, shop, code):
    # Trusted station GetBrowserList pages (limit=100), including the final short page.
    api.require(type(pages) is list and 1 <= len(pages) <= 50
                and all(type(p) is list and len(p) == 100 for p in pages[:-1])
                and type(pages[-1]) is list and len(pages[-1]) < 100)
    rows = [row for page in pages for row in page]
    matches = []
    for row in rows:
        api.exact(row, "mall_id mall_name platform_name")
        api.require(isinstance(row["mall_name"], str) and isinstance(row["platform_name"], str))
        if row["platform_name"].lower() != "lazada后台-菲律宾":
            continue
        name = re.sub(r"\s+", "", row["mall_name"]).upper()
        number = re.fullmatch(r"(?:LAZADA|LZ)([1-9][0-9]*)(?:号店)?PH(?:[(（][^()（）]*[)）])?", name)
        if number and "LZ" + number[1] + "PH" == code.upper():
            matches.append(row)
    api.require(len(matches) == 1 and matches[0]["mall_name"] == shop
                and sum(row["mall_name"] == shop for row in rows) == 1, "NO_BINDING")
    mall = matches[0]["mall_id"]
    api.require(type(mall) in (int, str) and mall and str(mall).strip()
                and sum(str(row["mall_id"]) == str(mall) for row in rows) == 1, "NO_BINDING")
    return str(mall)


def legacy_identity(agent, store_id, binding=None, *, pages=None):
    """Read the original environment and current authorization without changing either."""
    from apps.integrations.models import MarketplaceStoreAuthorization

    tools = RPATool.objects.filter(tenant_id=agent.tenant_id, status="active", code__startswith="lazada-flash-")
    tool = tools.filter(code=f"lazada-flash-{store_id}").first()
    if not tool or tool.config.get("agent_id") != agent.pk:
        return None
    mall = tool.config.get("mall")
    auths = list(MarketplaceStoreAuthorization.objects.select_related("integration_config", "store").filter(
        tenant_id=agent.tenant_id, store_id=store_id, store__tenant_id=agent.tenant_id, store__status="active",
        store__platform__tenant_id=agent.tenant_id, store__platform__platform_type="lazada",
        store__code__iregex=r"^LZ[1-9][0-9]*PH$", platform="lazada", status="active")[:2])
    if len(auths) != 1:
        return None
    auth = auths[0]
    cfg = auth.integration_config
    if (cfg.tenant_id != agent.tenant_id or cfg.status != "verified" or cfg.platform != "lazada"
            or auth.revoked_at or (auth.expires_at and auth.expires_at <= timezone.now())
            or auth.region.lower() != "ph" or not auth.platform_store_id.isdigit()
            or len(auth.platform_store_id) > 120 or tool.config.get("seller", auth.platform_store_id) != auth.platform_store_id):
        return None
    if "mall" not in tool.config:
        shop = tool.config.get("shop")
        if not isinstance(shop, str) or not shop or tools.exclude(pk=tool.pk).filter(config__shop=shop).exists():
            return None
        if pages is not None:
            mall = _unique_mall(pages, shop, auth.store.code)
        elif binding and binding.history:
            proof = binding.history[0]
            if (proof.get("source") != "station_inventory" or proof.get("tool") != tool.pk
                    or proof.get("shop_hash") != hashlib.sha256(shop.encode()).hexdigest()):
                return None
            mall = binding.environment_ref
    if not isinstance(mall, str) or not mall.strip() or len(mall) > 120:
        return None
    if tools.exclude(pk=tool.pk).filter(config__mall=mall).exists():
        return None
    return mall, auth.platform_store_id


def source_current(binding):
    if not any(item.get("op") == "takeover" for item in binding.history):
        return True
    return legacy_identity(binding.agent, binding.store_id, binding) == (binding.environment_ref, binding.seller_ref)

@transaction.atomic
def stage_legacy_binding(*, actor, agent_id, store_id, pages):
    """Internal import only. No client-facing endpoint accepts inventory or environment IDs."""
    from apps.accounts.models import CustomUser
    from apps.audit.services import write_operation_log
    from apps.permissions.services import check_user_permission, get_permission_data_scopes

    code = "rpa.bindings.manage"
    api.require(isinstance(store_id, str) and re.fullmatch(r"[1-9][0-9]{0,17}", store_id))
    api.require(actor.is_active and actor.user_type == CustomUser.UserType.INTERNAL
                and check_user_permission(actor, code) and api.get_module_status("rpa") == "enabled", "FORBIDDEN")
    scopes = get_permission_data_scopes(actor, code)
    api.require(any(s["scope_type"] == "all" or (s["scope_type"] == "custom"
                    and agent_id in (s.get("config") or {}).get("rpa_device_ids", [])
                    and int(store_id) in (s.get("config") or {}).get("store_ids", [])) for s in scopes), "FORBIDDEN")
    agent = RPAAgent.objects.select_for_update().filter(tenant=actor.tenant, pk=agent_id, status="active",
        execution_mode="production", revoked_at=None, identity_version__gt=0).exclude(device_digest="").first()
    api.require(agent, "FORBIDDEN")
    tool = RPATool.objects.select_for_update().filter(tenant=actor.tenant, code=f"lazada-flash-{store_id}").first()
    api.require(tool and "mall" not in tool.config, "NO_BINDING")
    identity = legacy_identity(agent, store_id, pages=pages)
    api.require(identity, "NO_BINDING")
    mall, seller = identity
    rows = agent.rpastorebinding_set.select_for_update()
    api.require(not rows.exclude(store_id=store_id).filter(environment_ref=mall).exists(), "DUPLICATE_CONFLICT")
    b = rows.filter(store_id=store_id).first()
    if b:
        api.require(not b.takeover and b.status == "pending" and b.platform == "lazada"
                    and (b.environment_ref, b.seller_ref) == identity
                    and legacy_identity(agent, store_id, b) == identity, "DUPLICATE_CONFLICT")
    else:
        proof = dict(source="station_inventory", tool=tool.pk, at=timezone.now().isoformat(),
                     shop_hash=hashlib.sha256(tool.config["shop"].encode()).hexdigest())
        b = RPAStoreBinding.objects.create(agent=agent, store_id=store_id, environment_ref=mall,
                                           seller_ref=seller, history=[proof])
        write_operation_log(tenant=actor.tenant, user=actor, module="rpa_management", action="binding.stage",
            object_type="RPAStoreBinding", object_id=str(b.pk), after_data=dict(device_id=agent.pk, store_id=store_id))
    return dict(store_id=store_id, version=b.version, status=b.status, takeover=b.takeover)
