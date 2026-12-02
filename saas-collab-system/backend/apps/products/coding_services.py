import hashlib
import re

from django.core.exceptions import ValidationError
from django.db import transaction

from .models import ProductCategory, ProductCodeSequence, ProductSKU, ProductSPU


SEASONS = (
    {"code": "1", "name": "春", "english_name": "Spring"},
    {"code": "2", "name": "夏", "english_name": "Summer"},
    {"code": "3", "name": "秋", "english_name": "Autumn"},
    {"code": "4", "name": "冬", "english_name": "Winter"},
    {"code": "5", "name": "春秋", "english_name": "Spring & Autumn"},
)
# ``SEASONS`` remains the legacy display/options contract for older clients.
# New product creation uses the tenant attribute dictionary, whose one-digit
# namespace also reserves ``0`` for the default/unset value.
SEASON_CODES = {item["code"] for item in SEASONS}
ATTRIBUTE_CODES = set("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ")
SPEC_VALUE_PATTERN = re.compile(r"^[0-9]+(?:\.[0-9]+)?(?:cm|mm|kg|m|inch)$", re.IGNORECASE)
SKU_CODE_MAX_LENGTH = 80


def category_path(category, *, allow_l2_leaf=False):
    if allow_l2_leaf and category.level == ProductCategory.Level.L2:
        if (
            not category.parent_id
            or category.parent.level != ProductCategory.Level.L1
            or category.parent.tenant_id != category.tenant_id
            or not category.parent.is_active
        ):
            raise ValidationError("L2 category must belong to an L1 category.")
        if category.children.exists():
            raise ValidationError("L2 category must be a leaf category.")
        return category.parent, category, None
    if category.level != ProductCategory.Level.L3 or not category.parent_id or not category.parent.parent_id:
        raise ValidationError("SPU must use a complete L1/L2/L3 leaf category.")
    l2 = category.parent
    l1 = l2.parent
    if (
        l2.tenant_id != category.tenant_id
        or l1.tenant_id != category.tenant_id
        or not l2.is_active
        or not l1.is_active
    ):
        raise ValidationError("Category ancestors must be active and belong to the same tenant.")
    return l1, l2, category


@transaction.atomic
def allocate_spu_code(*, tenant, category, season_code, allow_l2_leaf=False):
    if category.tenant_id != tenant.id or not category.is_active:
        raise ValidationError("Category must be active and belong to the current tenant.")
    season_code = str(season_code or "").strip().upper()
    if season_code not in ATTRIBUTE_CODES:
        raise ValidationError("Unsupported attribute code.")
    l1, l2, l3 = category_path(category, allow_l2_leaf=allow_l2_leaf)
    sequence, _ = ProductCodeSequence.objects.select_for_update().get_or_create(
        tenant=tenant,
        l1_code=l1.code,
        l2_code=l2.code,
        l3_code=l3.code if l3 else "",
        season_code=season_code,
        defaults={"current_value": 0},
    )
    # A category can be moved after products have been created.  Existing
    # products retain their original identifiers, while newly generated codes
    # use the category's new path.  Synchronize the sequence with persisted
    # SPU codes before incrementing so a stale/missing sequence row cannot
    # recreate an already-used code (manual imports are covered too).
    prefix = f"{l1.code}{l2.code}{l3.code if l3 else ''}{season_code}"
    highest_used = sequence.current_value
    for existing_code in ProductSPU.objects.filter(
        tenant=tenant,
        spu_code__startswith=prefix,
    ).values_list("spu_code", flat=True):
        suffix = existing_code[len(prefix):]
        if len(suffix) == 3 and suffix.isdigit():
            highest_used = max(highest_used, int(suffix))

    next_value = highest_used + 1
    if next_value > 999:
        raise ValidationError("This category and attribute code has exhausted its 001-999 SPU sequence.")
    sequence.current_value = next_value
    sequence.save(update_fields=["current_value", "updated_at"])
    return f"{prefix}{next_value:03d}", (l1.code, l2.code, l3.code if l3 else "")


def build_specification(category, spec_values):
    dimensions = category.spec_dimensions or []
    if not dimensions:
        raise ValidationError("The selected L3 category has no specification dimensions configured.")
    if not isinstance(spec_values, dict):
        raise ValidationError("spec_values must be an object keyed by dimension code.")
    expected = [item.get("code") for item in dimensions]
    if any(not code for code in expected) or len(set(expected)) != len(expected):
        raise ValidationError("Category specification dimensions are invalid.")
    extra = set(spec_values) - set(expected)
    if extra:
        raise ValidationError(f"Unknown specification dimensions: {', '.join(sorted(extra))}.")
    values = []
    normalized = {}
    for dimension in dimensions:
        code = dimension["code"]
        value = str(spec_values.get(code, "0")).strip()
        configured_values = {
            str(item).strip()
            for item in (dimension.get("values") or [])
            if str(item).strip()
        }
        # Existing tenants may have legacy dictionary values such as
        # ``90X200CM`` or ``2PCS-1``.  They are valid product specifications
        # even though they are not expressible as a single numeric value with
        # a unit.  Keep the unit-format fallback for new/custom values while
        # accepting values explicitly configured on the category.
        if (
            value != "0"
            and value not in configured_values
            and not SPEC_VALUE_PATTERN.fullmatch(value)
        ):
            raise ValidationError(
                f"Specification value for {code} must be a configured dictionary value or include a supported unit."
            )
        normalized[code] = value
        # ``0`` is the persisted sentinel for an optional, unselected
        # dimension. Keep it in ``normalized`` for compatibility, but do not
        # expose it in the human-facing specification string or SKU code.
        if value != "0":
            values.append(value)
    return "×".join(values), normalized


def build_sku_code(*, spu, color_code, spec_values):
    if not spu.category_node_id:
        raise ValidationError("SPU has no structured category; SKU code cannot be generated automatically.")
    specification, normalized = build_specification(spu.category_node, spec_values)
    # Join only meaningful segments.  Batch generation supports variants
    # without a colour and/or specification, so an empty optional dimension
    # must never leave a dangling hyphen in the persisted identifier.
    segments = [str(spu.spu_code).strip()]
    normalized_color = str(color_code or "").strip()
    if normalized_color:
        segments.append(normalized_color)
    if specification:
        segments.append(specification)
    return "-".join(segments), specification, normalized


def build_legacy_sku_code(*, spu, color_code, spec_values):
    """Return the pre-2.44.80 code for the same optional-spec combination.

    This is a lookup-only compatibility value.  It must never be written for
    a new SKU: old rows keep codes such as ``SPU-red-0`` while new rows omit
    the sentinel from their specification and code.
    """

    if not spu.category_node_id:
        return None
    dimensions = spu.category_node.spec_dimensions or []
    codes = [item.get("code") for item in dimensions if isinstance(item, dict) and item.get("code")]
    if not codes:
        return None
    values = [str((spec_values or {}).get(code, "0") or "0").strip() or "0" for code in codes]
    segments = [str(spu.spu_code).strip()]
    normalized_color = str(color_code or "").strip()
    if normalized_color:
        segments.append(normalized_color)
    if values:
        segments.append("×".join(values))
    return "-".join(segments)


def allocate_legacy_sku_code(*, tenant, base_code, legacy_sku_code, max_length=SKU_CODE_MAX_LENGTH):
    """Return a unique, stable code for an imported legacy SKU.

    The regular generated code remains untouched when it fits the column and
    is not already occupied.  Legacy imports can contain multiple old SKUs
    with the same colour/specification, however, so a colliding (or too long)
    base receives a deterministic ``-L<sha256>`` suffix derived from the old
    SKU.  The suffix is retried with a deterministic counter only for the
    exceedingly unlikely case that an existing row already owns that value.
    This keeps different legacy rows separate and makes a retry produce the
    same candidate after the first row has been persisted.
    """

    base_code = str(base_code or "")
    legacy_sku_code = str(legacy_sku_code or "").strip()
    if not legacy_sku_code:
        # This helper is only for legacy generation.  Keep direct/non-legacy
        # SKU behaviour unchanged while still protecting the DB column when a
        # caller explicitly opts into this helper.
        return base_code[:max_length]

    def available(candidate):
        return not ProductSKU.objects.filter(tenant=tenant, sku_code=candidate).exists()

    if len(base_code) <= max_length and available(base_code):
        return base_code

    # The first candidate is the production backfill format: it is short,
    # deterministic, and independent of row ordering.
    for attempt in range(1000):
        seed = legacy_sku_code if attempt == 0 else f"{legacy_sku_code}:{attempt}"
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:10].upper()
        suffix = f"-L{digest}"
        prefix_length = max(0, max_length - len(suffix))
        candidate = f"{base_code[:prefix_length]}{suffix}"
        if available(candidate):
            return candidate

    raise ValueError("Unable to allocate a unique legacy SKU code.")
