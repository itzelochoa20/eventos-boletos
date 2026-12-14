# accesos/views.py
from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView

from boletos.models import Boleto, Compra
from eventos.models import Evento
from organizaciones.mixins import OrganizacionMixin

from .models import RegistroAcceso
from .servicios import registrar_acceso


class FormularioAcceso(forms.Form):
    codigo = forms.CharField(label="Código del boleto", max_length=40)


class VistaAcceso(OrganizacionMixin, TemplateView):
    """Personal de acceso y organizadores: cualquier miembro de la organización."""

    template_name = "accesos/acceso.html"
    seccion = "eventos"

    def tiene_permiso(self):
        self.evento = get_object_or_404(
            Evento.objects.select_related("sede"), pk=self.kwargs["pk"],
            organizacion=self.organizacion,
        )
        self.evento.organizacion = self.organizacion  # ya la tenemos: sin otra consulta
        return True

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["evento"] = self.evento
        context["form"] = kwargs.get("form") or FormularioAcceso()
        context["registros"] = self.evento.accesos.select_related(
            "registrado_por", "boleto__tipo"
        )[:15]
        context["entraron"] = self.evento.accesos.filter(
            resultado=RegistroAcceso.Resultado.ACEPTADO
        ).count()
        context["vendidos"] = Boleto.objects.filter(
            tipo__evento=self.evento, compra__estado=Compra.Estado.PAGADA
        ).count()
        context["abierto"] = self.evento.estado == Evento.Estado.ACCESO_ABIERTO
        return context

    def post(self, request, *args, **kwargs):
        form = FormularioAcceso(request.POST)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(form=form))
        registro = registrar_acceso(self.evento, form.cleaned_data["codigo"], request.user)
        if registro.aceptado:
            messages.success(request, registro.motivo)
        else:
            messages.error(request, f"Rechazado. {registro.motivo}")
        return redirect("acceso", slug=self.organizacion.slug, pk=self.evento.pk)
