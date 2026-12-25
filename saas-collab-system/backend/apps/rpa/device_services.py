"""Import trusted, tenant-scoped exports without activating cutover."""
from django.db import transaction
from . import integration_v1 as api
from .models import RPAAgent, RPAStoreBinding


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


def legacy_identity(agent, store_id):
    """Read the original environment and current authorization without changing either."""
    from django.utils import timezone
    from apps.integrations.models import MarketplaceStoreAuthorization
    from .models import RPATool

    tools = RPATool.objects.filter(tenant_id=agent.tenant_id, status="active", code__startswith="lazada-flash-")
    tool = tools.filter(code=f"lazada-flash-{store_id}").first()
    if not tool or tool.config.get("agent_id") != agent.pk:
        return None
    mall = tool.config.get("mall")
    if not isinstance(mall, str) or not mall.strip() or len(mall) > 120:
        return None
    if tools.exclude(pk=tool.pk).filter(config__mall=mall).exists():
        return None
    auths = list(MarketplaceStoreAuthorization.objects.select_related("integration_config").filter(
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
    return mall, auth.platform_store_id


def source_current(binding):
    if not any(item.get("op") == "takeover" for item in binding.history):
        return True
    return legacy_identity(binding.agent, binding.store_id) == (binding.environment_ref, binding.seller_ref)
