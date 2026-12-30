"""WSGI config for the backend project."""
import os
from importlib import import_module

from django.conf import settings
from django.core.wsgi import get_wsgi_application


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

application = get_wsgi_application()
# Load URL modules once per web worker before its first request pays the import cost.
import_module(settings.ROOT_URLCONF)
