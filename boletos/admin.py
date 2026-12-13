# boletos/admin.py
from django.contrib import admin, messages

from .models import Boleto, Compra, EventoStripe


class BoletoInline(admin.TabularInline):
    model = Boleto
    extra = 0
    can_delete = False
    fields = ["codigo", "tipo", "precio", "titular"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Compra)
class CompraAdmin(admin.ModelAdmin):
    list_display = ["__str__", "usuario", "evento", "estado", "metodo", "total", "creada"]
    list_filter = ["estado", "metodo", "evento__organizacion", "creada"]
    search_fields = ["usuario__email", "evento__titulo", "boletos__codigo", "stripe_sesion"]
    list_select_related = ["usuario", "evento"]
    date_hierarchy = "creada"
    readonly_fields = [
        "usuario", "evento", "metodo", "total", "estado", "apartado_hasta", "stripe_sesion",
        "stripe_pago", "url_pago", "url_ficha", "creada", "pagada_en", "credencial",
    ]
    inlines = [BoletoInline]
    actions = ["cancelar_apartados"]

    @admin.action(description="Cancelar los apartados elegidos y liberar sus lugares")
    def cancelar_apartados(self, request, queryset):
        cambiadas = queryset.filter(estado__in=Compra.ESTADOS_APARTADO).update(
            estado=Compra.Estado.CANCELADA
        )
        self.message_user(
            request, f"Se cancelaron {cambiadas} apartados; las pagadas no se tocan.",
            messages.SUCCESS,
        )

    def has_add_permission(self, request):
        return False  # las compras solo se crean desde el sitio, con sus reglas


@admin.register(Boleto)
class BoletoAdmin(admin.ModelAdmin):
    list_display = ["codigo", "tipo", "titular", "compra"]
    list_filter = ["compra__estado", "tipo__evento"]
    search_fields = ["codigo", "titular__email"]
    list_select_related = ["tipo__evento", "titular", "compra__evento"]
    readonly_fields = ["codigo", "compra", "tipo", "precio", "titular"]


@admin.register(EventoStripe)
class EventoStripeAdmin(admin.ModelAdmin):
    list_display = ["id", "tipo", "recibido"]
    list_filter = ["tipo"]
    search_fields = ["id"]

    def has_change_permission(self, request, obj=None):
        return False
