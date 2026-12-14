# eventos/urls.py
from django.urls import path

from .views import (
    VistaAsientos,
    VistaCambiarEstado,
    VistaCartelera,
    VistaDetalleEvento,
    VistaEditarEvento,
    VistaEditarSede,
    VistaEditarTipo,
    VistaEliminarTipo,
    VistaEventoOrg,
    VistaEventosOrg,
    VistaNuevaSede,
    VistaNuevoEvento,
    VistaNuevoTipo,
    VistaSedes,
)

urlpatterns = [
    # Públicas
    path("eventos/", VistaCartelera.as_view(), name="cartelera"),
    path("eventos/<uuid:pk>/", VistaDetalleEvento.as_view(), name="detalle_evento"),
    # Organización
    path("o/<slug:slug>/eventos/", VistaEventosOrg.as_view(), name="eventos_org"),
    path("o/<slug:slug>/eventos/nuevo/", VistaNuevoEvento.as_view(), name="nuevo_evento"),
    path("o/<slug:slug>/eventos/<uuid:pk>/", VistaEventoOrg.as_view(), name="evento_org"),
    path(
        "o/<slug:slug>/eventos/<uuid:evento>/editar/",
        VistaEditarEvento.as_view(),
        name="editar_evento",
    ),
    path(
        "o/<slug:slug>/eventos/<uuid:pk>/estado/",
        VistaCambiarEstado.as_view(),
        name="cambiar_estado_evento",
    ),
    path(
        "o/<slug:slug>/eventos/<uuid:evento>/boletos/nuevo/",
        VistaNuevoTipo.as_view(),
        name="nuevo_tipo",
    ),
    path(
        "o/<slug:slug>/eventos/<uuid:evento>/boletos/<int:pk>/editar/",
        VistaEditarTipo.as_view(),
        name="editar_tipo",
    ),
    path(
        "o/<slug:slug>/eventos/<uuid:evento>/boletos/<int:pk>/eliminar/",
        VistaEliminarTipo.as_view(),
        name="eliminar_tipo",
    ),
    path(
        "o/<slug:slug>/eventos/<uuid:evento>/boletos/<int:pk>/asientos/",
        VistaAsientos.as_view(),
        name="asientos",
    ),
    path("o/<slug:slug>/sedes/", VistaSedes.as_view(), name="sedes"),
    path("o/<slug:slug>/sedes/nueva/", VistaNuevaSede.as_view(), name="nueva_sede"),
    path("o/<slug:slug>/sedes/<int:pk>/", VistaEditarSede.as_view(), name="editar_sede"),
]
