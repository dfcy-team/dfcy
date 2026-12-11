import uuid
from unittest.mock import patch

import pytest
from rest_framework.exceptions import ValidationError

from apps.discounts.models import Attempt, Batch
from apps.discounts.services import sync
from tests.test_discounts import shop, authorize


def test_quick_headers_do_not_join_a_pending_full_sync(shop):
    user, store, _ = shop
    authorize(user, store)
    full = Batch.objects.create(tenant=user.tenant, user=user, platform="shopee", source="sync", request_id=uuid.uuid4())
    Attempt.objects.create(batch=full, store=store, target={"op": "sync", "scope": "full"})
    with patch("apps.discounts.services.queue"):
        quick = sync(user, "shopee", [store.pk], uuid.uuid4(), scope="quick")
    assert quick.pk != full.pk
    assert quick.attempts.get().target["scope"] == "quick"
    assert full.attempts.get().status == "queued"


def test_same_scope_quick_request_joins_existing_batch(shop):
    user, store, _ = shop
    authorize(user, store)
    with patch("apps.discounts.services.queue"):
        first = sync(user, "shopee", [store.pk], uuid.uuid4(), scope="quick")
        duplicate = sync(user, "shopee", [store.pk], uuid.uuid4(), scope="quick")
    assert duplicate.pk == first.pk


def test_request_id_cannot_change_scope(shop):
    user, store, _ = shop
    authorize(user, store)
    key = uuid.uuid4()
    with patch("apps.discounts.services.queue"):
        sync(user, "shopee", [store.pk], key, scope="quick")
        with pytest.raises(ValidationError, match="请求编号"):
            sync(user, "shopee", [store.pk], key, scope="full")
