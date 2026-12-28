from dataclasses import dataclass


@dataclass(frozen=True)
class InviteEvidence:
    recipients: frozenset[str]
    collaboration_count: int
    complete: bool


def collect_target_invites(*, product_id, start_epoch, end_epoch, search, detail, max_pages=3, max_details=12):
    """Discover targeted-invitation recipients. This is not evidence of IM or offline outreach."""
    if not product_id or start_epoch >= end_epoch:
        raise ValueError("Invalid invitation evidence scope")
    invitations = {}
    recipients = set()
    for status in ("VALID", "CANCELING", "COMPLETED"):
        token = ""
        cursors = set()
        seen = set()
        totals = set()
        for _ in range(max_pages):
            data = search(product_id, status, token)
            items = data.get("target_collaborations")
            total = data.get("total_count")
            if type(total) is int and total >= 0:
                totals.add(total)
            if not isinstance(items, list):
                return InviteEvidence(frozenset(), 0, False)
            for item in items:
                key = item.get("id")
                stamp = item.get("create_time")
                if not isinstance(key, str) or not key or key in seen or type(stamp) is not int:
                    return InviteEvidence(frozenset(), 0, False)
                seen.add(key)
                if start_epoch <= stamp < end_epoch:
                    if invitations.setdefault(key, stamp) != stamp or len(invitations) > max_details:
                        return InviteEvidence(frozenset(), 0, False)
            token = data.get("next_page_token") or ""
            if not token:
                if totals != {len(seen)}:
                    return InviteEvidence(frozenset(), 0, False)
                break
            if token in cursors:
                return InviteEvidence(frozenset(), 0, False)
            cursors.add(token)
        else:
            return InviteEvidence(frozenset(), 0, False)
    for key in sorted(invitations):
        row = detail(key)
        products = row.get("products")
        creators = row.get("creators")
        count = row.get("creator_invited_count")
        if (row.get("id") != key or not isinstance(products, list) or len(products) != 1
                or products[0].get("id") != product_id or row.get("product_count") != 1
                or not isinstance(creators, list) or type(count) is not int or count != len(creators)):
            # A multi-product collaboration does not prove that each recipient belongs to this product.
            return InviteEvidence(frozenset(), len(invitations), False)
        identities = [actor.get("creator_open_id") for actor in creators]
        if any(not isinstance(actor, str) or not actor.strip() for actor in identities) or len(set(identities)) != count:
            return InviteEvidence(frozenset(), len(invitations), False)
        recipients.update(identities)
    return InviteEvidence(frozenset(recipients), len(invitations), True)
