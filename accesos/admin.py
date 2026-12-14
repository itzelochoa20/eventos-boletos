# accesos/admin.py
from django.contrib import admin

from .models import RegistroAcceso


@admin.register(RegistroAcceso)
class RegistroAccesoAdmin(admin.ModelAdmin):
    list_display = ["fecha", "evento", "codigo", "resultado", "registrado_por"]
    list_filter = ["resultado", "evento__organizacion", "evento"]
    search_fields = ["codigo", "motivo", "registrado_por__email", "boleto__titular__email"]
    list_select_related = ["evento", "registrado_por"]
    date_hierarchy = "fecha"

    def has_add_permission(self, request):
        return False  # solo se registra desde la puerta

    def has_change_permission(self, request, obj=None):
        return False  # la bitácora no se edita
