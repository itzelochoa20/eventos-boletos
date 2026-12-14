# boletos/views.py
import json
import logging
import uuid
from datetime import timedelta

import stripe
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Count, Exists, OuterRef, Prefetch, Q
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DetailView, FormView, ListView, UpdateView

from accesos.models import RegistroAcceso
from eventos.views import VistaDetalleEvento
from organizaciones.mixins import SoloOrganizadorMixin

from .forms import FormularioCompra, FormularioDescuento, FormularioTransferencia
from .models import Boleto, CodigoDescuento, Compra, Transferencia, ocupa_cupo
from .servicios import (
    CompraRechazada,
    apartar,
    cancelar,
    cliente_stripe,
    confirmar_sin_pago,
    crear_sesion_de_pago,
    TransferenciaRechazada,
    motivo_para_no_transferir,
    procesar_evento_de_stripe,
    tipos_con_disponibles,
    transferir,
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
                    form.cleaned_data.get("credencial"), codigo=form.cleaned_data["codigo"],
                    asientos=form.cleaned_data["asientos"],
                )
                if compra.total == 0:
                    confirmar_sin_pago(compra)
                    messages.success(request, "¡Listo! Tu código cubrió todo: estos son tus boletos.")
                    return redirect(compra)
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
        context["boletos"] = self.object.boletos.select_related("tipo", "asiento", "titular")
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


class VistaMisBoletos(LoginRequiredMixin, ListView):
    """Los boletos de los que soy titular (comprados o recibidos), con su historial."""

    template_name = "boletos/mis_boletos.html"
    context_object_name = "boletos"
    paginate_by = 20

    def get_queryset(self):
        usado = RegistroAcceso.objects.filter(
            boleto=OuterRef("pk"), resultado=RegistroAcceso.Resultado.ACEPTADO
        )
        return (
            Boleto.objects.filter(titular=self.request.user, compra__estado=Compra.Estado.PAGADA)
            .select_related("tipo__evento__sede", "asiento")
            .prefetch_related(
                Prefetch("transferencias", queryset=Transferencia.objects.select_related("de", "a"))
            )
            .annotate(usado=Exists(usado))
            .order_by("tipo__evento__inicio", "tipo__nombre", "asiento__fila", "asiento__numero")
        )


class VistaTransferir(LoginRequiredMixin, FormView):
    form_class = FormularioTransferencia
    template_name = "boletos/transferir.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            # Solo el titular: para cualquier otra persona el boleto no existe.
            self.boleto = get_object_or_404(
                Boleto.objects.select_related("tipo__evento", "compra", "asiento"),
                pk=kwargs["pk"], titular=request.user,
            )
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["boleto"] = self.boleto
        context["motivo"] = motivo_para_no_transferir(self.boleto)
        return context

    def form_valid(self, form):
        try:
            transferencia = transferir(self.boleto, self.request.user, form.cleaned_data["correo"])
        except TransferenciaRechazada as error:
            form.add_error("correo", str(error))
            return self.form_invalid(form)
        messages.success(
            self.request,
            f"Transferiste tu boleto a {transferencia.a.email}. Le enviamos su código nuevo.",
        )
        return redirect("mis_boletos")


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
            .select_related("usuario", "evento", "codigo_descuento")
            .annotate(cantidad=Count("boletos"))
        )
        if evento := self.request.GET.get("evento"):
            compras = compras.filter(evento__pk=evento) if _es_uuid(evento) else compras.none()
        if estado := self.request.GET.get("estado"):
            compras = compras.filter(estado=estado)
        if q := self.request.GET.get("q", "").strip():
            # Por correo, código de boleto (también uno anterior a una transferencia) o
            # código de descuento. Se filtra con pk__in para que el JOIN con boletos no
            # altere el conteo de boletos de cada compra.
            coincidencias = Compra.objects.filter(
                Q(usuario__email__icontains=q)
                | Q(boletos__codigo=q.upper())
                | Q(boletos__transferencias__codigo_anterior=q.upper())
                | Q(codigo_descuento__codigo__iexact=q)
            )
            compras = compras.filter(pk__in=coincidencias.values("pk"))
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


# ---------- Códigos de descuento (módulo +2) ----------


class VistaDescuentos(SoloOrganizadorMixin, ListView):
    model = CodigoDescuento
    template_name = "boletos/descuentos.html"
    context_object_name = "codigos"
    seccion = "descuentos"

    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .annotate(usos=Count("compras", filter=ocupa_cupo(prefijo="compras__")))
            .prefetch_related("tipos__evento")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["ahora"] = timezone.now()
        return context


class DescuentoFormMixin(SoloOrganizadorMixin):
    model = CodigoDescuento
    form_class = FormularioDescuento
    template_name = "eventos/formulario.html"
    seccion = "descuentos"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organizacion"] = self.organizacion
        return kwargs

    def form_valid(self, form):
        form.instance.organizacion = self.organizacion
        form.save()
        messages.success(self.request, f"Guardamos el código «{form.instance.codigo}».")
        return redirect("descuentos", slug=self.organizacion.slug)


class VistaNuevoDescuento(DescuentoFormMixin, CreateView):
    extra_context = {"titulo_pagina": "Nuevo código de descuento"}

    def get_initial(self):
        ahora = timezone.localtime().replace(second=0, microsecond=0)
        return {"valido_desde": ahora, "valido_hasta": ahora + timedelta(days=7), "usos_maximos": 50}


class VistaEditarDescuento(DescuentoFormMixin, UpdateView):
    extra_context = {"titulo_pagina": "Editar código de descuento"}
