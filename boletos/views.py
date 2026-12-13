# boletos/views.py
import json
import logging
import uuid

import stripe
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Count
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.views.generic import DetailView, ListView

from eventos.views import VistaDetalleEvento
from organizaciones.mixins import SoloOrganizadorMixin

from .forms import FormularioCompra
from .models import Compra
from .servicios import (
    CompraRechazada,
    apartar,
    cancelar,
    cliente_stripe,
    crear_sesion_de_pago,
    procesar_evento_de_stripe,
    tipos_con_disponibles,
)

logger = logging.getLogger(__name__)


class VistaComprar(LoginRequiredMixin, VistaDetalleEvento):
    """Recibe el formulario de la página del evento; si hay error, la vuelve a mostrar."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        self.object = evento = self.get_object()
        form = FormularioCompra(request.POST, request.FILES, tipos=tipos_con_disponibles(evento))
        if form.is_valid():
            try:
                compra = apartar(
                    request.user, evento, form.cantidades(), form.cleaned_data["metodo"],
                    form.cleaned_data.get("credencial"),
                )
                return redirect(crear_sesion_de_pago(compra, request))
            except CompraRechazada as error:
                form.add_error(None, str(error))
        return self.render_to_response(self.get_context_data(form=form), status=400)


class VistaMisCompras(LoginRequiredMixin, ListView):
    template_name = "boletos/mis_compras.html"
    context_object_name = "compras"
    paginate_by = 10

    def get_queryset(self):
        return (
            Compra.objects.filter(usuario=self.request.user)
            .select_related("evento__sede")
            .annotate(cantidad=Count("boletos"))
        )


class VistaDetalleCompra(LoginRequiredMixin, DetailView):
    template_name = "boletos/detalle_compra.html"
    context_object_name = "compra"

    def get_queryset(self):
        # Una compra ajena responde 404, aunque se conozca su UUID.
        return Compra.objects.filter(usuario=self.request.user).select_related("evento__sede")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["boletos"] = self.object.boletos.select_related("tipo")
        context["regreso"] = self.request.GET.get("pago")
        return context


class VistaCancelarCompra(LoginRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, pk):
        compra = get_object_or_404(Compra, pk=pk, usuario=request.user)
        if cancelar(compra):
            if compra.estado == Compra.Estado.APARTADA and compra.stripe_sesion:
                try:  # que ya no se pueda pagar esa sesión
                    cliente_stripe().v1.checkout.sessions.expire(compra.stripe_sesion)
                except stripe.StripeError:
                    logger.warning("No se pudo cerrar la sesión %s", compra.stripe_sesion)
            messages.success(request, "Cancelamos tu apartado y liberamos los lugares.")
        else:
            messages.error(request, "Esta compra ya no se puede cancelar.")
        return redirect(compra)


@csrf_exempt
@require_POST
def webhook_stripe(request):
    try:
        cliente_stripe().construct_event(
            request.body,
            request.headers.get("Stripe-Signature", ""),
            settings.STRIPE_WEBHOOK_SECRET,
        )
    except (ValueError, stripe.SignatureVerificationError):
        return HttpResponseBadRequest()
    # La firma es válida: leemos el mismo cuerpo como diccionario.
    procesar_evento_de_stripe(json.loads(request.body))
    return HttpResponse()


# ---------- Dentro de la organización ----------


class VistaVentas(SoloOrganizadorMixin, ListView):
    model = Compra
    template_name = "boletos/ventas.html"
    context_object_name = "compras"
    campo_organizacion = "evento__organizacion"
    seccion = "ventas"
    paginate_by = 20

    def get_queryset(self):
        compras = (
            super()
            .get_queryset()
            .select_related("usuario", "evento")
            .annotate(cantidad=Count("boletos"))
        )
        if evento := self.request.GET.get("evento"):
            compras = compras.filter(evento__pk=evento) if _es_uuid(evento) else compras.none()
        if estado := self.request.GET.get("estado"):
            compras = compras.filter(estado=estado)
        return compras

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["eventos"] = self.organizacion.eventos.order_by("-inicio")
        context["estados"] = Compra.Estado.choices
        return context


def _es_uuid(valor):
    try:
        uuid.UUID(valor)
    except ValueError:
        return False
    return True


class VistaCredencial(SoloOrganizadorMixin, View):
    """La credencial es privada: solo la descarga un organizador de esa organización."""

    def get(self, request, slug, pk):
        compra = get_object_or_404(Compra, pk=pk, evento__organizacion=self.organizacion)
        if not compra.credencial:
            raise Http404("Esta compra no tiene credencial.")
        return FileResponse(compra.credencial.open("rb"), as_attachment=False)
