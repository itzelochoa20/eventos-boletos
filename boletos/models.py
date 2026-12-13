# boletos/models.py
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from eventos.models import Evento, TipoBoleto

from .almacen import AlmacenPrivado

# Sin 0/O ni 1/I/L para que el código se pueda dictar en la puerta sin confusiones.
ALFABETO_CODIGO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
LARGO_CODIGO = 10


def generar_codigo():
    return "".join(secrets.choice(ALFABETO_CODIGO) for _ in range(LARGO_CODIGO))


def ruta_credencial(compra, nombre):
    extension = nombre.rsplit(".", 1)[-1].lower()
    return f"credenciales/{compra.evento_id}/{compra.pk}.{extension}"


class Compra(models.Model):
    class Estado(models.TextChoices):
        APARTADA = "apartada", "Apartada, esperando el pago"
        FICHA_OXXO = "ficha", "Ficha OXXO por pagar"
        PAGADA = "pagada", "Pagada"
        CANCELADA = "cancelada", "Cancelada"
        REEMBOLSADA = "reembolsada", "Reembolsada"

    class Metodo(models.TextChoices):
        TARJETA = "tarjeta", "Tarjeta"
        OXXO = "oxxo", "Efectivo en OXXO"

    # Estados que apartan lugares mientras no venza `apartado_hasta`.
    ESTADOS_APARTADO = [Estado.APARTADA, Estado.FICHA_OXXO]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="compras"
    )
    evento = models.ForeignKey(Evento, on_delete=models.PROTECT, related_name="compras")
    estado = models.CharField(
        max_length=12, choices=Estado.choices, default=Estado.APARTADA, db_index=True
    )
    metodo = models.CharField(max_length=10, choices=Metodo.choices)
    total = models.DecimalField(max_digits=10, decimal_places=2)
    apartado_hasta = models.DateTimeField(db_index=True)
    credencial = models.FileField(
        upload_to=ruta_credencial, storage=AlmacenPrivado(), blank=True
    )
    stripe_sesion = models.CharField(max_length=255, blank=True)
    stripe_pago = models.CharField(max_length=255, blank=True)
    url_pago = models.URLField(max_length=1000, blank=True)
    url_ficha = models.URLField(max_length=1000, blank=True)
    creada = models.DateTimeField(auto_now_add=True)
    pagada_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-creada"]
        constraints = [
            models.UniqueConstraint(
                fields=["stripe_sesion"],
                condition=~Q(stripe_sesion=""),
                name="una_compra_por_sesion_de_stripe",
            ),
            models.CheckConstraint(condition=Q(total__gte=0), name="total_no_negativo"),
        ]
        indexes = [models.Index(fields=["evento", "estado"])]

    def __str__(self):
        return f"Compra {str(self.pk)[:8]} · {self.evento}"

    def get_absolute_url(self):
        return reverse("detalle_compra", args=[self.pk])

    def aparta_lugares(self, momento=None):
        """¿Ocupa cupo ahora? Pagada, o apartada sin vencer. Se calcula al consultar."""
        momento = momento or timezone.now()
        if self.estado == self.Estado.PAGADA:
            return True
        return self.estado in self.ESTADOS_APARTADO and self.apartado_hasta > momento

    @property
    def vencida(self):
        return self.estado in self.ESTADOS_APARTADO and not self.aparta_lugares()

    @property
    def puede_pagarse(self):
        return self.estado == self.Estado.APARTADA and self.aparta_lugares() and self.url_pago

    def estado_para_mostrar(self):
        return "Vencida" if self.vencida else self.get_estado_display()


def ocupa_cupo(momento=None, prefijo="compra__"):
    """Filtro Q de los boletos que cuentan contra el cupo en `momento`."""
    momento = momento or timezone.now()
    return Q(**{f"{prefijo}estado": Compra.Estado.PAGADA}) | Q(
        **{
            f"{prefijo}estado__in": Compra.ESTADOS_APARTADO,
            f"{prefijo}apartado_hasta__gt": momento,
        }
    )


class Boleto(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    compra = models.ForeignKey(Compra, on_delete=models.CASCADE, related_name="boletos")
    tipo = models.ForeignKey(TipoBoleto, on_delete=models.PROTECT, related_name="boletos")
    precio = models.DecimalField(max_digits=10, decimal_places=2)
    codigo = models.CharField(max_length=LARGO_CODIGO, unique=True, default=generar_codigo)
    titular = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="boletos"
    )

    class Meta:
        ordering = ["tipo__nombre", "codigo"]

    def __str__(self):
        return f"{self.codigo} · {self.tipo.nombre}"


class EventoStripe(models.Model):
    """Eventos del webhook ya procesados: si Stripe repite uno, no se duplica nada."""

    id = models.CharField(max_length=255, primary_key=True)
    tipo = models.CharField(max_length=100)
    recibido = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "evento de Stripe"
        verbose_name_plural = "eventos de Stripe"

    def __str__(self):
        return f"{self.tipo} ({self.id})"


VIGENCIA_SESION_STRIPE = timedelta(minutes=30)  # lo mínimo que acepta Stripe Checkout
