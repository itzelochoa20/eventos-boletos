# eventos/admin.py
from django.contrib import admin
from django.utils.html import format_html

from .models import Asiento, CambioEstadoEvento, Evento, Sede, TipoBoleto


class TipoBoletoInline(admin.TabularInline):
    model = TipoBoleto
    extra = 0


class CambioEstadoInline(admin.TabularInline):
    model = CambioEstadoEvento
    extra = 0
    can_delete = False
    fields = ["fecha", "usuario", "de", "a", "comentario"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False  # el historial solo lo escribe el flujo de estados


@admin.register(Sede)
class SedeAdmin(admin.ModelAdmin):
    list_display = ["nombre", "ciudad", "organizacion"]
    list_filter = ["ciudad", "organizacion"]
    search_fields = ["nombre", "ciudad", "direccion"]
    list_select_related = ["organizacion"]


@admin.register(Evento)
class EventoAdmin(admin.ModelAdmin):
    list_display = ["vista_previa", "titulo", "organizacion", "sede", "inicio", "estado"]
    list_display_links = ["vista_previa", "titulo"]
    list_filter = ["estado", "organizacion", "inicio"]
    search_fields = ["titulo", "sede__nombre", "organizacion__nombre"]
    list_select_related = ["organizacion", "sede"]
    date_hierarchy = "inicio"
    readonly_fields = ["vista_previa", "estado"]  # el estado cambia solo con el flujo
    autocomplete_fields = ["responsable"]
    inlines = [TipoBoletoInline, CambioEstadoInline]

    @admin.display(description="Imagen")
    def vista_previa(self, obj):
        if obj.miniatura:
            return format_html('<img src="{}" width="80" alt="">', obj.miniatura.url)
        return "—"


@admin.register(CambioEstadoEvento)
class CambioEstadoEventoAdmin(admin.ModelAdmin):
    list_display = ["evento", "de", "a", "usuario", "fecha"]
    list_filter = ["a"]
    search_fields = ["evento__titulo", "usuario__email", "comentario"]
    list_select_related = ["evento", "usuario"]


@admin.register(Asiento)
class AsientoAdmin(admin.ModelAdmin):
    list_display = ["__str__", "tipo"]
    list_filter = ["tipo__evento"]
    search_fields = ["tipo__evento__titulo", "tipo__nombre"]
    list_select_related = ["tipo__evento"]
