from django.test import RequestFactory, override_settings
from django.urls import resolve, reverse

from apps.sales_management import aftersales_read_routes as routes


def test_cold_routes_match_normal_views():
    run = routes.aftersales_read_routes(lambda req: req)
    for prefix in ("sales-management", "commerce"):
        for suffix in ("", "options/", "settings/", "receipts/"):
            path = f"/api/internal/{prefix}/aftersales/{suffix}"
            request = run(RequestFactory().get(path))
            assert request.urlconf == routes._ROUTES["config.urls"]
            fast = resolve(path, urlconf=request.urlconf)
            normal = resolve(path, urlconf="config.urls")
            assert fast.func is normal.func
            assert fast.route == normal.route
            assert fast.view_name == normal.view_name
            assert fast.kwargs == normal.kwargs
    for name in ("order-aftersales", "admin:index"):
        assert reverse(name, urlconf=routes._ROUTES["config.urls"]) == reverse(name, urlconf="config.urls")


def test_cold_routes_leave_other_requests_untouched():
    factory = RequestFactory()
    run = routes.aftersales_read_routes(lambda req: req)
    path = "/api/internal/commerce/aftersales/"
    for method in ("POST", "HEAD", "OPTIONS", "PATCH", "DELETE", "PUT"):
        assert not hasattr(run(factory.generic(method, path)), "urlconf")
    for other in ("sync/", "import/", "requests/", "settings/extra/", "../"):
        assert not hasattr(run(factory.get(path + other)), "urlconf")
    req = factory.get(path)
    req.urlconf = "custom.urls"
    assert run(req).urlconf == "custom.urls"
    with override_settings(ROOT_URLCONF="custom.urls"):
        assert not hasattr(run(factory.get(path)), "urlconf")


@override_settings(ROOT_URLCONF="apps.sales_reviews.cloud_urls")
def test_cloud_root_preserves_other_hotfixes(monkeypatch):
    import sys
    from types import ModuleType
    from django.urls import path

    cloud = ModuleType("apps.sales_reviews.cloud_urls")
    cloud.urlpatterns = [
        path("api/internal/commerce/reviews/", lambda r: None, name="cloud-review"),
        path("api/internal/marketing/flash-sales/", lambda r: None, name="cloud-flash"),
    ]
    monkeypatch.setitem(sys.modules, cloud.__name__, cloud)
    run = routes.aftersales_read_routes(lambda req: req)
    req = run(RequestFactory().get("/api/internal/commerce/aftersales/"))
    assert resolve(req.path, urlconf=req.urlconf).func is resolve(req.path, urlconf="config.urls").func
    for name in ("cloud-review", "cloud-flash"):
        url = reverse(name, urlconf=req.urlconf)
        assert resolve(url, urlconf=req.urlconf).view_name == name
        assert not hasattr(run(RequestFactory().get(url)), "urlconf")
