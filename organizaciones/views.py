# organizaciones/views.py
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views import View
from django.views.generic import CreateView, FormView, ListView, TemplateView

from boletos.panel import FormularioPeriodo, indicadores
from eventos.models import Evento

from .correos import enviar_aviso
from .forms import FormularioInvitacion, FormularioOrganizacion, FormularioRol
from .mixins import OrganizacionMixin, SoloDuenoMixin, SoloOrganizadorMixin
from .models import Invitacion, Membresia, Organizacion


def slug_disponible(nombre):
    base = slugify(nombre)[:120] or "organizacion"
    slug, numero = base, 2
    while Organizacion.objects.filter(slug=slug).exists():
        slug = f"{base}-{numero}"
        numero += 1
    return slug


# ---------- Cualquier usuario con sesión ----------


class VistaMisOrganizaciones(LoginRequiredMixin, TemplateView):
    template_name = "organizaciones/mis_organizaciones.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        usuario = self.request.user
        context["membresias"] = (
            Membresia.objects.filter(
                usuario=usuario, organizacion__estado=Organizacion.Estado.APROBADA
            )
            .select_related("organizacion")
            .order_by("organizacion__nombre")
        )
        context["solicitudes"] = Organizacion.objects.filter(dueno=usuario).exclude(
            estado=Organizacion.Estado.APROBADA
        )
        return context


class VistaNuevaOrganizacion(LoginRequiredMixin, CreateView):
    form_class = FormularioOrganizacion
    template_name = "organizaciones/nueva_organizacion.html"

    @transaction.atomic
    def form_valid(self, form):
        organizacion = form.save(commit=False)
        organizacion.dueno = self.request.user
        organizacion.slug = slug_disponible(organizacion.nombre)
        organizacion.save()
        Membresia.objects.create(
            usuario=self.request.user,
            organizacion=organizacion,
            rol=Membresia.Rol.ORGANIZADOR,
        )
        messages.success(
            self.request,
            f"Registramos «{organizacion.nombre}». Un administrador de la plataforma "
            "la revisará; te avisaremos por correo cuando esté aprobada.",
        )
        return redirect("mis_organizaciones")


class VistaInvitacion(LoginRequiredMixin, View):
    """Aceptar una invitación: el enlace sirve una sola vez."""

    template_name = "organizaciones/invitacion.html"

    def motivo_rechazo(self, invitacion):
        usuario = self.request.user
        if invitacion.usada:
            return "Esta invitación ya se usó."
        if invitacion.vencida:
            fecha = timezone.localtime(invitacion.vence).strftime("%d/%m/%Y %H:%M")
            return f"Esta invitación venció el {fecha}. Pide una nueva."
        if invitacion.organizacion.estado != Organizacion.Estado.APROBADA:
            return "La organización ya no está disponible."
        if invitacion.correo.lower() != usuario.email.lower():
            return (
                f"Esta invitación es para {invitacion.correo}. "
                "Inicia sesión con esa cuenta para aceptarla."
            )
        if invitacion.organizacion.membresias.filter(usuario=usuario).exists():
            return f"Ya eres miembro de {invitacion.organizacion}."
        return None

    def get(self, request, pk):
        invitacion = get_object_or_404(
            Invitacion.objects.select_related("organizacion"), pk=pk
        )
        return render(
            request,
            self.template_name,
            {"invitacion": invitacion, "motivo": self.motivo_rechazo(invitacion)},
        )

    def post(self, request, pk):
        with transaction.atomic():
            # select_for_update: si se abre el enlace dos veces a la vez,
            # la segunda petición espera y ya la encuentra usada.
            invitacion = get_object_or_404(
                Invitacion.objects.select_for_update().select_related("organizacion"),
                pk=pk,
            )
            motivo = self.motivo_rechazo(invitacion)
            if motivo:
                messages.error(request, motivo)
                return redirect("invitacion", pk=pk)
            Membresia.objects.create(
                usuario=request.user,
                organizacion=invitacion.organizacion,
                rol=invitacion.rol,
            )
            invitacion.aceptada_por = request.user
            invitacion.fecha_aceptada = timezone.now()
            invitacion.save()
        messages.success(
            request,
            f"Te uniste a {invitacion.organizacion} como "
            f"{invitacion.get_rol_display().lower()}.",
        )
        return redirect(invitacion.organizacion)


# ---------- Administración de la plataforma ----------


class VistaOrganizacionesPendientes(PermissionRequiredMixin, ListView):
    permission_required = "organizaciones.aprobar_organizacion"
    template_name = "organizaciones/pendientes.html"
    context_object_name = "organizaciones"

    def get_queryset(self):
        return Organizacion.objects.filter(
            estado=Organizacion.Estado.PENDIENTE
        ).select_related("dueno").order_by("creada")


class VistaResolverOrganizacion(PermissionRequiredMixin, View):
    permission_required = "organizaciones.aprobar_organizacion"
    http_method_names = ["post"]

    def post(self, request, slug):
        accion = request.POST.get("accion")
        nuevos = {
            "aprobar": Organizacion.Estado.APROBADA,
            "rechazar": Organizacion.Estado.RECHAZADA,
        }
        if accion not in nuevos:
            messages.error(request, "Acción no válida.")
            return redirect("organizaciones_pendientes")
        # Solo se resuelve desde "pendiente", aunque la petición se envíe a mano.
        cambiadas = Organizacion.objects.filter(
            slug=slug, estado=Organizacion.Estado.PENDIENTE
        ).update(estado=nuevos[accion])
        if not cambiadas:
            get_object_or_404(Organizacion, slug=slug)
            messages.error(request, "Esa organización ya estaba resuelta.")
            return redirect("organizaciones_pendientes")
        organizacion = Organizacion.objects.select_related("dueno").get(slug=slug)
        enviar_aviso(
            "organizacion_resuelta",
            {
                "organizacion": organizacion,
                "url": request.build_absolute_uri(reverse("mis_organizaciones")),
            },
            [organizacion.dueno.email],
        )
        messages.success(
            request, f"«{organizacion}» quedó {organizacion.get_estado_display().lower()}."
        )
        return redirect("organizaciones_pendientes")


# ---------- Dentro de una organización (/o/<slug>/) ----------


class VistaPanelOrganizacion(OrganizacionMixin, TemplateView):
    """Organizadores: indicadores de ventas y asistencia. Personal de acceso: eventos de hoy."""

    template_name = "organizaciones/panel.html"
    seccion = "panel"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        hoy = timezone.localdate()
        context["eventos_hoy"] = self.organizacion.eventos.filter(
            estado__in=[Evento.Estado.PUBLICADO, Evento.Estado.ACCESO_ABIERTO],
            inicio__date__lte=hoy, fin__date__gte=hoy,
        ).order_by("inicio")
        if not self.es_organizador:
            return context
        datos = self.request.GET if "desde" in self.request.GET else FormularioPeriodo.inicial()
        form = FormularioPeriodo(datos, organizacion=self.organizacion)
        context["form"] = form
        if form.is_valid():
            context.update(
                indicadores(
                    self.organizacion, form.cleaned_data["desde"], form.cleaned_data["hasta"],
                    form.cleaned_data["evento"],
                )
            )
        return context


class VistaMiembros(SoloOrganizadorMixin, ListView):
    model = Membresia
    template_name = "organizaciones/miembros.html"
    context_object_name = "membresias"
    seccion = "miembros"

    def get_queryset(self):
        return super().get_queryset().select_related("usuario").order_by("usuario__email")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["invitaciones"] = self.organizacion.invitaciones.filter(
            fecha_aceptada__isnull=True
        )
        context["roles"] = Membresia.Rol.choices
        return context


class VistaInvitar(SoloDuenoMixin, FormView):
    form_class = FormularioInvitacion
    template_name = "organizaciones/invitar.html"
    seccion = "miembros"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organizacion"] = self.organizacion
        return kwargs

    def form_valid(self, form):
        try:
            invitacion = Invitacion.objects.create(
                organizacion=self.organizacion,
                correo=form.cleaned_data["correo"],
                rol=form.cleaned_data["rol"],
                invitada_por=self.request.user,
            )
        except IntegrityError:  # doble envío: la base de datos lo impide
            form.add_error("correo", "Ya hay una invitación pendiente para ese correo.")
            return self.form_invalid(form)
        enviar_aviso(
            "invitacion",
            {
                "invitacion": invitacion,
                "url": self.request.build_absolute_uri(
                    reverse("invitacion", args=[invitacion.pk])
                ),
            },
            [invitacion.correo],
        )
        messages.success(self.request, f"Enviamos la invitación a {invitacion.correo}.")
        return redirect("miembros", slug=self.organizacion.slug)


class VistaCambiarRol(SoloDuenoMixin, View):
    http_method_names = ["post"]

    def post(self, request, slug, pk):
        membresia = get_object_or_404(self.organizacion.membresias, pk=pk)
        form = FormularioRol(request.POST)
        if membresia.usuario_id == self.organizacion.dueno_id:
            messages.error(request, "El dueño siempre es organizador.")
        elif form.is_valid():
            membresia.rol = form.cleaned_data["rol"]
            membresia.save()
            messages.success(
                request,
                f"{membresia.usuario.email} ahora es {membresia.get_rol_display().lower()}.",
            )
        else:
            messages.error(request, "Rol no válido.")
        return redirect("miembros", slug=slug)


class VistaQuitarMiembro(SoloDuenoMixin, View):
    http_method_names = ["post"]

    def post(self, request, slug, pk):
        membresia = get_object_or_404(self.organizacion.membresias, pk=pk)
        if membresia.usuario_id == self.organizacion.dueno_id:
            messages.error(request, "No puedes quitar al dueño de la organización.")
        else:
            membresia.delete()
            messages.success(request, f"Quitaste a {membresia.usuario.email}.")
        return redirect("miembros", slug=slug)
