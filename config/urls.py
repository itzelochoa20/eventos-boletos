from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path(settings.ADMIN_URL, admin.site.urls),
    path("cuentas/", include("allauth.urls")),
    path("", include("organizaciones.urls")),
    path("", include("eventos.urls")),
    path("", include("boletos.urls")),
    path("", include("accesos.urls")),
    path("", include("paginas.urls")),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

if "debug_toolbar" in settings.INSTALLED_APPS:
    from debug_toolbar.toolbar import debug_toolbar_urls

    urlpatterns += debug_toolbar_urls()
