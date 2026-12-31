"""Only explicitly provisioned tenant/store clients may receive review text."""
from hashlib import sha256

from django.conf import settings
from django.db import transaction
from rest_framework.exceptions import PermissionDenied, ValidationError

from .alerts import eligible
from .models import ProductReview, ReviewTranslation


def provider(store):
    return getattr(settings, "SALES_REVIEW_TRANSLATORS", {}).get((store.tenant_id, store.pk))


def translate(store, user, text, source, target):
    client = provider(store)
    if not client or not eligible(store, user.pk):
        raise PermissionDenied("本店未获翻译服务授权或人员权限已变化")
    try:
        result = client.translate_general(FormatType="text", SourceLanguage=source, TargetLanguage=target,
                                          Scene="general", SourceText=text)
        if str(result["Code"]) == "200":
            value = result["Data"]["Translated"]
            if isinstance(value, str) and value.strip():
                return value.strip()
    except Exception:
        pass
    raise ValidationError("翻译服务未返回有效译文，请重试")


def fill(store, user, selected, force):
    from .workspace import reuse_translations
    if force and (len(selected) != 1 or not provider(store)):
        raise ValidationError("重新翻译仅支持获授权店铺的单条评价")
    counts = dict(cached=0, copied=0, unavailable=1) if force else reuse_translations(store, selected)
    if not provider(store) or not counts["unavailable"]:
        return counts
    from .alerts import translation
    seen = {}
    counts.update(translated=0, failed=0)
    for pk in sorted(set(selected)):
        row = ProductReview.objects.filter(store=store, pk=pk, removed_at=None).select_related("translation").first()
        if not row:
            raise PermissionDenied()
        if not row.text.strip() or (not force and translation(row)[0]):
            continue
        digest = sha256(row.text.encode()).hexdigest()
        if digest not in seen:
            try:
                seen[digest] = translate(store, user, row.text, "auto", "zh")
            except ValidationError:
                seen[digest] = None
        value = seen[digest]
        with transaction.atomic():
            current = ProductReview.objects.select_for_update().filter(store=store, pk=pk, removed_at=None).first()
            if not current or current.text != row.text or not eligible(store, user.pk):
                continue
            if not value and translation(current)[0]:
                counts["failed"] += 1
                continue
            ReviewTranslation.objects.update_or_create(review=current, defaults=dict(
                source_digest=digest, failed=not value, chinese=value or ""))
            if value:
                counts["translated"] += 1
                counts["unavailable"] -= 1
            else:
                counts["failed"] += 1
    return counts
