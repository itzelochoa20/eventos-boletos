# eventos/views.py
from django.conf import settings
from django.contrib import messages
from django.db.models import Case, F, Min, When
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views import View
from django.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    FormView,
    ListView,
    UpdateView,
)

from boletos.forms import FormularioCompra
from boletos.servicios import boletos_de_la_persona, tipos_con_disponibles
from organizaciones.mixins import OrganizacionMixin, SoloOrganizadorMixin
from organizaciones.models import Organizacion

from .forms import (
    FormularioAsientos,
    FormularioCambioEstado,
    FormularioEvento,
    FormularioSede,
    FormularioTipoBoleto,
)
from .models import (
    Evento,
    Sede,
    TipoBoleto,
    TransicionInvalida,
    cambiar_estado,
    generar_asientos,
    transiciones_disponibles,
)

ESTADOS_PUBLICOS = [
    Evento.Estado.PUBLICADO,
    Evento.Estado.ACCESO_ABIERTO,
    Evento.Estado.FINALIZADO,
    Evento.Estado.CANCELADO,
]


def con_precio_desde(eventos):
    """Agrega el precio más bajo vigente (con preventa si aún aplica) en una consulta."""
    ahora = timezone.now()
    return eventos.annotate(
        precio_desde=Min(
            Case(
                When(
                    tipos_boleto__fin_preventa__gt=ahora,
                    then=F("tipos_boleto__precio_preventa"),
                ),
                default=F("tipos_boleto__precio"),
            )
        )
    )


# ---------- Páginas públicas ----------


class VistaCartelera(ListView):
    template_name = "eventos/cartelera.html"
    context_object_name = "eventos"

    def get_queryset(self):
        eventos = Evento.objects.filter(
            estado__in=[Evento.Estado.PUBLICADO, Evento.Estado.ACCESO_ABIERTO],
            fin__gt=timezone.now(),
            organizacion__estado=Organizacion.Estado.APROBADA,
        ).select_related("sede", "organizacion")
        return con_precio_desde(eventos).order_by("inicio")


class VistaDetalleEvento(DetailView):
    template_name = "eventos/detalle_evento.html"
    context_object_name = "evento"

    def get_queryset(self):
        # Un borrador no existe para el público.
        return Evento.objects.filter(
            estado__in=ESTADOS_PUBLICOS,
            organizacion__estado=Organizacion.Estado.APROBADA,
        ).select_related("sede", "organizacion")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        form = kwargs.get("form") or FormularioCompra(tipos=tipos_con_disponibles(self.object))
        context["form"] = form
        context["tipos"] = form.tipos
        context["pide_credencial"] = any(tipo.requiere_credencial for tipo in form.tipos)
        context["maximo"] = settings.MAXIMO_BOLETOS_POR_EVENTO
        if self.request.user.is_authenticated:
            context["ya_tiene"] = boletos_de_la_persona(self.request.user, self.object)
        return context


# ---------- Dentro de la organización ----------


class VistaEventosOrg(OrganizacionMixin, ListView):
    model = Evento
    template_name = "eventos/org_eventos.html"
    context_object_name = "eventos"
    seccion = "eventos"

    def get_queryset(self):
        return super().get_queryset().select_related("sede", "responsable")


class VistaNuevoEvento(SoloOrganizadorMixin, CreateView):
    form_class = FormularioEvento
    template_name = "eventos/formulario.html"
    seccion = "eventos"
    extra_context = {"titulo_pagina": "Nuevo evento"}

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organizacion"] = self.organizacion
        return kwargs

    def form_valid(self, form):
        form.instance.organizacion = self.organizacion
        form.instance.responsable = self.request.user
        evento = form.save()
        messages.success(
            self.request,
            "Creamos el evento como borrador. Agrega sus tipos de boleto y publícalo.",
        )
        return redirect(evento.url_organizacion())


class VistaEventoOrg(OrganizacionMixin, DetailView):
    model = Evento
    template_name = "eventos/org_evento.html"
    context_object_name = "evento"
    seccion = "eventos"

    def get_queryset(self):
        return super().get_queryset().select_related("sede", "responsable")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        evento = self.object
        context["tipos"] = evento.tipos_boleto.all()
        context["historial"] = evento.historial.select_related("usuario")
        context["transiciones"] = transiciones_disponibles(evento, self.membresia.rol)
        context["puede_editar"] = puede_editar(self, evento)
        return context


def puede_editar(vista, evento):
    """Regla por objeto: el responsable del evento o el dueño de la organización."""
    return (
        vista.es_organizador
        and evento.estado in EventoEditableMixin.estados_editables
        and (evento.responsable_id == vista.request.user.pk or vista.es_dueno)
    )


class EventoEditableMixin(SoloOrganizadorMixin):
    """Para cambiar un evento: organizador, y además su responsable o el dueño."""

    estados_editables = [Evento.Estado.BORRADOR, Evento.Estado.PUBLICADO]
    seccion = "eventos"

    def tiene_permiso(self):
        # Primero el 404: el evento tiene que ser de esta organización.
        self.evento = get_object_or_404(
            Evento, pk=self.kwargs["evento"], organizacion=self.organizacion
        )
        return self.evento.responsable_id == self.request.user.pk or self.es_dueno

    def get(self, request, *args, **kwargs):
        if self.evento.estado not in self.estados_editables:
            return self.no_editable()
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        if self.evento.estado not in self.estados_editables:
            return self.no_editable()
        return super().post(request, *args, **kwargs)

    def no_editable(self):
        messages.error(
            self.request,
            f"Un evento {self.evento.get_estado_display().lower()} ya no se puede modificar.",
        )
        return redirect(self.evento.url_organizacion())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["evento"] = self.evento
        return context

    def get_success_url(self):
        return self.evento.url_organizacion()


class VistaEditarEvento(EventoEditableMixin, UpdateView):
    form_class = FormularioEvento
    template_name = "eventos/formulario.html"
    extra_context = {"titulo_pagina": "Editar evento"}

    def get_object(self, queryset=None):
        return self.evento

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organizacion"] = self.organizacion
        return kwargs

    def form_valid(self, form):
        messages.success(self.request, "Guardamos los cambios del evento.")
        return super().form_valid(form)


class VistaNuevoTipo(EventoEditableMixin, CreateView):
    form_class = FormularioTipoBoleto
    template_name = "eventos/formulario.html"
    extra_context = {"titulo_pagina": "Nuevo tipo de boleto"}

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["evento"] = self.evento
        return kwargs

    def form_valid(self, form):
        messages.success(self.request, f"Agregamos el boleto «{form.instance.nombre}».")
        return super().form_valid(form)


class VistaEditarTipo(EventoEditableMixin, UpdateView):
    form_class = FormularioTipoBoleto
    template_name = "eventos/formulario.html"
    extra_context = {"titulo_pagina": "Editar tipo de boleto"}

    def get_object(self, queryset=None):
        return get_object_or_404(self.evento.tipos_boleto, pk=self.kwargs["pk"])

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["evento"] = self.evento
        return kwargs


class VistaEliminarTipo(EventoEditableMixin, DeleteView):
    template_name = "eventos/eliminar_tipo.html"
    estados_editables = [Evento.Estado.BORRADOR]  # publicado ya pudo vender

    def get_object(self, queryset=None):
        return get_object_or_404(self.evento.tipos_boleto, pk=self.kwargs["pk"])

    def form_valid(self, form):
        messages.success(self.request, f"Eliminamos el boleto «{self.object.nombre}».")
        return super().form_valid(form)


class VistaAsientos(EventoEditableMixin, FormView):
    """Módulo +3: genera la tabla de asientos numerados de una zona (solo en borrador)."""

    form_class = FormularioAsientos
    template_name = "eventos/asientos.html"
    estados_editables = [Evento.Estado.BORRADOR]  # publicado ya pudo vender asientos

    def get_tipo(self):
        return get_object_or_404(self.evento.tipos_boleto, pk=self.kwargs["pk"])

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["tipo"] = tipo = self.get_tipo()
        filas = {}
        for asiento in tipo.asientos.all():
            filas.setdefault(asiento.fila, []).append(asiento)
        context["filas"] = filas
        return context

    def form_valid(self, form):
        tipo = self.get_tipo()
        generar_asientos(tipo, form.cleaned_data["filas"], form.cleaned_data["por_fila"])
        messages.success(
            self.request,
            f"La zona «{tipo.nombre}» ahora tiene {tipo.cupo} asientos numerados.",
        )
        return redirect(self.request.path)


class VistaCambiarEstado(OrganizacionMixin, View):
    http_method_names = ["post"]

    def post(self, request, slug, pk):
        evento = get_object_or_404(Evento, pk=pk, organizacion=self.organizacion)
        form = FormularioCambioEstado(request.POST)
        if not form.is_valid():
            messages.error(request, "Cambio de estado no válido.")
            return redirect(evento.url_organizacion())
        try:
            cambio = cambiar_estado(
                evento, form.cleaned_data["a"], self.membresia, form.cleaned_data["comentario"]
            )
        except TransicionInvalida as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"El evento quedó «{cambio.get_a_display()}».")
        return redirect(evento.url_organizacion())


# ---------- Sedes ----------


class VistaSedes(SoloOrganizadorMixin, ListView):
    model = Sede
    template_name = "eventos/sedes.html"
    context_object_name = "sedes"
    seccion = "sedes"


class SedeFormMixin(SoloOrganizadorMixin):
    model = Sede
    form_class = FormularioSede
    template_name = "eventos/formulario.html"
    seccion = "sedes"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organizacion"] = self.organizacion
        return kwargs

    def form_valid(self, form):
        form.instance.organizacion = self.organizacion
        form.save()
        messages.success(self.request, f"Guardamos la sede «{form.instance.nombre}».")
        return redirect("sedes", slug=self.organizacion.slug)


class VistaNuevaSede(SedeFormMixin, CreateView):
    extra_context = {"titulo_pagina": "Nueva sede"}


class VistaEditarSede(SedeFormMixin, UpdateView):
    extra_context = {"titulo_pagina": "Editar sede"}
