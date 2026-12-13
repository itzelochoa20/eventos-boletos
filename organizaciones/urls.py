# organizaciones/urls.py
from django.urls import path

from .views import (
    VistaCambiarRol,
    VistaInvitacion,
    VistaInvitar,
    VistaMiembros,
    VistaMisOrganizaciones,
    VistaNuevaOrganizacion,
    VistaOrganizacionesPendientes,
    VistaPanelOrganizacion,
    VistaQuitarMiembro,
    VistaResolverOrganizacion,
)

urlpatterns = [
    path("organizaciones/", VistaMisOrganizaciones.as_view(), name="mis_organizaciones"),
    path(
        "organizaciones/nueva/",
        VistaNuevaOrganizacion.as_view(),
        name="nueva_organizacion",
    ),
    path(
        "organizaciones/pendientes/",
        VistaOrganizacionesPendientes.as_view(),
        name="organizaciones_pendientes",
    ),
    path(
        "organizaciones/<slug:slug>/resolver/",
        VistaResolverOrganizacion.as_view(),
        name="resolver_organizacion",
    ),
    path("invitaciones/<uuid:pk>/", VistaInvitacion.as_view(), name="invitacion"),
    # Dentro de cada organización
    path("o/<slug:slug>/", VistaPanelOrganizacion.as_view(), name="panel_organizacion"),
    path("o/<slug:slug>/miembros/", VistaMiembros.as_view(), name="miembros"),
    path("o/<slug:slug>/miembros/invitar/", VistaInvitar.as_view(), name="invitar"),
    path(
        "o/<slug:slug>/miembros/<uuid:pk>/rol/",
        VistaCambiarRol.as_view(),
        name="cambiar_rol",
    ),
    path(
        "o/<slug:slug>/miembros/<uuid:pk>/quitar/",
        VistaQuitarMiembro.as_view(),
        name="quitar_miembro",
    ),
]
