"""Disposable, offline discount tests; never point these tests at a business DB."""
from .settlement_test import *  # noqa: F401,F403

CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
DISCOUNTS_LIVE_ENABLED = False
DISCOUNTS_WORKERS_ENABLED = False
DISCOUNTS_WRITE_ENABLED = False
DISCOUNTS_APPROVED_PLATFORMS = ()
