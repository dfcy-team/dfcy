"""Pure row partitioning for SPU-owner inventory reminders."""
import math


def partition_no_sales_rows(
    rows,
    sku_spu,
    owners_by_spu,
    channels_by_user,
    inventory_allows,
):
    """Return each eligible stock row in the slices of its authorized owners.

    ``channels_by_user`` contains exact (country, platform_type) pairs. Rows
    with no platform declaration represent shared country stock and are
    attached once, with the recipient's permitted platform labels.
    """
    result = {}
    seen_indices = {}

    for index, row in enumerate(rows):
        sku_id = row.get("sku_id")
        if isinstance(sku_id, bool) or not isinstance(sku_id, int):
            continue

        try:
            on_hand = float(row.get("on_hand"))
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(on_hand) or isinstance(row.get("on_hand"), bool) or on_hand <= 0 or row.get("turnover", {}).get("status") != "no_sales":
            continue

        spu_id = sku_spu.get(sku_id)
        if spu_id is None:
            continue
        owners = owners_by_spu.get(spu_id, ())
        if isinstance(owners, (str, bytes)):
            owners = (owners,)

        country = row.get("country_code")
        declared = row.get("platform_types")
        if declared is None:
            declared = row.get("platform_type")
        if declared is None:
            row_platforms = None
        elif isinstance(declared, str):
            row_platforms = {declared}
        else:
            row_platforms = set(declared)

        unique_owners = {}
        for user_id in owners:
            unique_owners.setdefault(str(user_id), user_id)
        for user_key, user_id in unique_owners.items():
            if user_key in seen_indices and index in seen_indices[user_key]:
                continue
            permitted = channels_by_user.get(user_id)
            if permitted is None:
                permitted = channels_by_user.get(user_key, ())
            platforms = {
                platform
                for pair_country, platform in permitted
                if pair_country == country
                and (row_platforms is None or platform in row_platforms)
            }
            if not platforms or not inventory_allows(user_id, row, spu_id):
                continue

            user_slice = result.setdefault(
                user_key, {"row_indices": [], "platforms_by_row": {}}
            )
            user_seen = seen_indices.setdefault(user_key, set())
            if index in user_seen:
                continue
            user_seen.add(index)
            user_slice["row_indices"].append(index)
            user_slice["platforms_by_row"][str(index)] = sorted(platforms)

    return result
