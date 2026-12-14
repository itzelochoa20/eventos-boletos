# boletos/admin.py
from django.contrib import admin, messages

from .models import Boleto, CodigoDescuento, Compra, EventoStripe, Transferencia


class BoletoInline(admin.TabularInline):
    model = Boleto
    extra = 0
    can_delete = False
    fields = ["codigo", "tipo", "asiento", "precio", "titular"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Compra)
class CompraAdmin(admin.ModelAdmin):
    list_display = ["__str__", "usuario", "evento", "estado", "metodo", "total", "creada"]
    list_filter = ["estado", "metodo", "evento__organizacion", "creada"]
    search_fields = [
        "usuario__email", "evento__titulo", "boletos__codigo", "stripe_sesion",
        "codigo_descuento__codigo",
    ]
    list_select_related = ["usuario", "evento"]
    date_hierarchy = "creada"
    readonly_fields = [
        "usuario", "evento", "metodo", "total", "estado", "apartado_hasta", "stripe_sesion",
        "stripe_pago", "url_pago", "url_ficha", "creada", "pagada_en", "credencial",
        "codigo_descuento", "descuento",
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


class TransferenciaInline(admin.TabularInline):
    model = Transferencia
    extra = 0
    can_delete = False
    fields = ["fecha", "de", "a", "codigo_anterior"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Boleto)
class BoletoAdmin(admin.ModelAdmin):
    list_display = ["codigo", "tipo", "asiento", "titular", "compra"]
    list_filter = ["compra__estado", "tipo__evento"]
    search_fields = ["codigo", "titular__email", "transferencias__codigo_anterior"]
    list_select_related = ["tipo__evento", "titular", "compra__evento", "asiento"]
    readonly_fields = [
        "codigo", "compra", "tipo", "asiento", "asiento_vendido", "precio", "descuento", "titular",
    ]
    inlines = [TransferenciaInline]


@admin.register(EventoStripe)
class EventoStripeAdmin(admin.ModelAdmin):
    list_display = ["id", "tipo", "recibido"]
    list_filter = ["tipo"]
    search_fields = ["id"]

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(CodigoDescuento)
class CodigoDescuentoAdmin(admin.ModelAdmin):
    list_display = ["codigo", "organizacion", "tipo", "valor", "valido_hasta", "usos_maximos", "activo"]
    list_filter = ["activo", "tipo", "organizacion"]
    search_fields = ["codigo", "organizacion__nombre"]
    list_select_related = ["organizacion"]
    filter_horizontal = ["tipos"]
    actions = ["desactivar"]

    @admin.action(description="Desactivar los códigos elegidos")
    def desactivar(self, request, queryset):
        cambiados = queryset.update(activo=False)
        self.message_user(request, f"Se desactivaron {cambiados} códigos.", messages.SUCCESS)
