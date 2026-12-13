# organizaciones/mixins.py
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404

from .models import Membresia, Organizacion


class OrganizacionMixin:
    """Aislamiento entre organizaciones, en un solo lugar.

    - Toma la organización del slug de la URL (/o/<slug>/...).
    - Un usuario anónimo va al inicio de sesión.
    - Quien no es miembro recibe 404: ni siquiera sabe que el objeto existe.
    - Un miembro sin el rol necesario recibe 403.
    - get_queryset() solo devuelve objetos de esta organización, así que un
      objeto de otra organización también responde 404.
    """

    roles_permitidos = None  # None: cualquier miembro
    seccion = ""  # pestaña activa del menú de la organización
    campo_organizacion = "organizacion"  # ruta al campo, p. ej. "evento__organizacion"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        self.organizacion = get_object_or_404(
            Organizacion, slug=kwargs["slug"], estado=Organizacion.Estado.APROBADA
        )
        self.membresia = Membresia.objects.filter(
            organizacion=self.organizacion, usuario=request.user
        ).first()
        if self.membresia is None:
            raise Http404("No perteneces a esta organización.")
        if self.roles_permitidos and self.membresia.rol not in self.roles_permitidos:
            raise PermissionDenied
        if not self.tiene_permiso():
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def tiene_permiso(self):
        """Reglas por objeto (el dueño, el responsable). Por omisión, ninguna."""
        return True

    @property
    def es_dueno(self):
        return self.organizacion.dueno_id == self.request.user.pk

    @property
    def es_organizador(self):
        return self.membresia.rol == Membresia.Rol.ORGANIZADOR

    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .filter(**{self.campo_organizacion: self.organizacion})
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["organizacion"] = self.organizacion
        context["membresia"] = self.membresia
        context["es_dueno"] = self.es_dueno
        context["es_organizador"] = self.es_organizador
        context["seccion"] = self.seccion
        return context


class SoloOrganizadorMixin(OrganizacionMixin):
    roles_permitidos = [Membresia.Rol.ORGANIZADOR]


class SoloDuenoMixin(SoloOrganizadorMixin):
    """Regla por objeto: solo el dueño de la organización."""

    def tiene_permiso(self):
        return self.es_dueno
