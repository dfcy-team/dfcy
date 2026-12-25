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
