# organizaciones/admin.py
from django.contrib import admin, messages

from .models import Invitacion, Membresia, Organizacion


class MembresiaInline(admin.TabularInline):
    model = Membresia
    extra = 0
    autocomplete_fields = ["usuario"]


class InvitacionInline(admin.TabularInline):
    model = Invitacion
    extra = 0
    fields = ["correo", "rol", "invitada_por", "creada", "fecha_aceptada"]
    readonly_fields = ["invitada_por", "creada", "fecha_aceptada"]


@admin.register(Organizacion)
class OrganizacionAdmin(admin.ModelAdmin):
    list_display = ["nombre", "slug", "dueno", "estado", "creada"]
    list_filter = ["estado"]
    search_fields = ["nombre", "slug", "dueno__email"]
    prepopulated_fields = {"slug": ["nombre"]}
    autocomplete_fields = ["dueno"]
    inlines = [MembresiaInline, InvitacionInline]
    actions = ["aprobar"]

    @admin.action(
        description="Aprobar las organizaciones pendientes seleccionadas",
        permissions=["aprobar"],
    )
    def aprobar(self, request, queryset):
        aprobadas = queryset.filter(estado=Organizacion.Estado.PENDIENTE).update(
            estado=Organizacion.Estado.APROBADA
        )
        self.message_user(request, f"Se aprobaron {aprobadas} organizaciones.")
        if aprobadas < queryset.count():
            self.message_user(
                request, "Las que no estaban pendientes no cambiaron.", messages.WARNING
            )

    def has_aprobar_permission(self, request):
        return request.user.has_perm("organizaciones.aprobar_organizacion")


@admin.register(Membresia)
class MembresiaAdmin(admin.ModelAdmin):
    list_display = ["usuario", "organizacion", "rol", "creada"]
    list_filter = ["rol", "organizacion"]
    search_fields = ["usuario__email", "organizacion__nombre"]
    list_select_related = ["usuario", "organizacion"]


@admin.register(Invitacion)
class InvitacionAdmin(admin.ModelAdmin):
    list_display = ["correo", "organizacion", "rol", "creada", "fecha_aceptada"]
    list_filter = ["rol", "organizacion"]
    search_fields = ["correo", "organizacion__nombre"]
    list_select_related = ["organizacion"]
    readonly_fields = ["aceptada_por", "fecha_aceptada"]
