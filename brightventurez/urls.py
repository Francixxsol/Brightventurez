from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.contrib.sitemaps.views import sitemap
from django.http import HttpResponse
from core.sitemaps import PublicPagesSitemap


def robots_txt(request):
    lines = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /admin/",
        "Disallow: /accounts/",
        "Disallow: /dashboard/",
        "Disallow: /data-vault/",
        "Disallow: /fund-wallet/",
        "Disallow: /payment/",
        "Disallow: /paystack/",
        "Disallow: /buy-data/",
        "Disallow: /buy-airtime/",
        "Disallow: /sell-data/",
        "Disallow: /transactions/",
        "Disallow: /change-password/",
        "Disallow: /api/",
        "",
        f"Sitemap: {settings.SITE_URL}/sitemap.xml",
        "",
    ]
    return HttpResponse("\n".join(lines), content_type="text/plain")


urlpatterns = [
    path("sitemap.xml", sitemap, {"sitemaps": {"pages": PublicPagesSitemap}}, name="django.contrib.sitemaps.views.sitemap"),
    path("robots.txt", robots_txt, name="robots_txt"),
    path("admin/", admin.site.urls),

    # Core app URLs
    path("", include(("core.urls", "core"), namespace="core")),

    # Django's built-in authentication views (for login, logout, password management)
    path("accounts/", include("django.contrib.auth.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)