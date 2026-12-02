"""Retain explicit platform rejection evidence without inventing report facts."""
from django.utils import timezone
from rest_framework.exceptions import ValidationError


class InvalidCampaignIds(ValidationError):
    def __init__(self, ids):
        self.ids = set(map(str, ids))
        super().__init__("Shopee rejected campaign IDs in this report request.")


def campaign_performance(client, endpoint, ids, query, records):
    from .models import ShopeeAdvertisingRecord
    from .shopee_advertising import _campaign_data, _identifier, _list

    kind = "hourly" if "hourly" in endpoint else "daily"
    metadata = {}
    auth = client.authorization
    if getattr(auth, "store_id", None):
        metadata = {r.campaign_id: dict(r.data) for r in ShopeeAdvertisingRecord.objects.filter(
            tenant_id=auth.tenant_id, store_id=auth.store_id, kind="campaign", campaign_id__in=ids
        ).only("campaign_id", "data")}
    current = {r["campaign_id"]: r for r in records if r["kind"] == "campaign"}
    for campaign_id, record in current.items():
        old = metadata.get(campaign_id, {})
        data = dict(record["data"])
        if data.get("campaign_status") == "deleted" and old.get("report_unavailable"):
            data.setdefault("report_unavailable", old["report_unavailable"])
        record["data"] = data
        metadata[campaign_id] = data

    def unavailable(campaign_id):
        data = metadata.get(campaign_id, {})
        evidence = data.get("report_unavailable") or {}
        return data.get("campaign_status") == "deleted" and evidence.get("reason") == "invalid_deleted_campaign" and evidence.get(kind) is True

    requested = [i for i in ids if not unavailable(i)]

    def fetch(selected):
        if not selected:
            return {"shop_id": auth.platform_store_id, "region": auth.region, "campaign_list": []}
        return client._ads_request(endpoint, {**query, "campaign_id_list": ",".join(selected)})

    try:
        return fetch(requested)
    except InvalidCampaignIds as exc:
        if not exc.ids or not exc.ids <= set(requested):
            raise
        unknown = exc.ids - metadata.keys()
        if unknown:
            settings = client._shop(client._ads_request("get_product_level_campaign_setting_info", {
                "campaign_id_list": ",".join(sorted(unknown)), "info_type_list": "1,2,3,4"}))
            for row in _list(settings.get("campaign_list")):
                campaign_id = _identifier(row.get("campaign_id"))
                if campaign_id not in unknown or campaign_id in metadata or not isinstance(row.get("common_info"), dict):
                    raise ValidationError("Shopee returned unexpected campaign settings.")
                metadata[campaign_id] = _campaign_data(row["common_info"])
        if any(metadata.get(i, {}).get("campaign_status") != "deleted" for i in exc.ids):
            raise
        # One bounded retry; another rejection is surfaced, never broadly skipped.
        result = fetch([i for i in requested if i not in exc.ids])
        for campaign_id in sorted(exc.ids):
            data = dict(metadata[campaign_id])
            data["report_unavailable"] = {**(data.get("report_unavailable") or {}),
                "reason": "invalid_deleted_campaign", kind: True, "checked_at": timezone.now().isoformat()}
            if campaign_id in current:
                current[campaign_id]["data"] = data
            else:
                records.append({"kind": "campaign", "campaign_id": campaign_id,
                    "record_key": f"campaign:{campaign_id}", "data": data})
        return result
