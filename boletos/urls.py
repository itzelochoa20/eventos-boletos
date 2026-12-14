# boletos/urls.py
from django.urls import path

from .views import (
    VistaCancelarCompra,
    VistaComprar,
    VistaCredencial,
    VistaDescuentos,
    VistaDetalleCompra,
    VistaEditarDescuento,
    VistaMisBoletos,
    VistaMisCompras,
    VistaNuevoDescuento,
    VistaTransferir,
    VistaVentas,
    webhook_stripe,
)

urlpatterns = [
    path("eventos/<uuid:pk>/comprar/", VistaComprar.as_view(), name="comprar"),
    path("mis-compras/", VistaMisCompras.as_view(), name="mis_compras"),
    path("mis-boletos/", VistaMisBoletos.as_view(), name="mis_boletos"),
    path("boletos/<uuid:pk>/transferir/", VistaTransferir.as_view(), name="transferir"),
    path("compras/<uuid:pk>/", VistaDetalleCompra.as_view(), name="detalle_compra"),
    path("compras/<uuid:pk>/cancelar/", VistaCancelarCompra.as_view(), name="cancelar_compra"),
    path("stripe/webhook/", webhook_stripe, name="webhook_stripe"),
    path("o/<slug:slug>/ventas/", VistaVentas.as_view(), name="ventas"),
    path(
        "o/<slug:slug>/ventas/<uuid:pk>/credencial/",
        VistaCredencial.as_view(),
        name="credencial",
    ),
    path("o/<slug:slug>/descuentos/", VistaDescuentos.as_view(), name="descuentos"),
    path(
        "o/<slug:slug>/descuentos/nuevo/", VistaNuevoDescuento.as_view(), name="nuevo_descuento"
    ),
    path(
        "o/<slug:slug>/descuentos/<int:pk>/",
        VistaEditarDescuento.as_view(),
        name="editar_descuento",
    ),
]
