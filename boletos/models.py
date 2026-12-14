# boletos/models.py
import secrets
import uuid
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone

from eventos.models import Asiento, Evento, TipoBoleto
from organizaciones.models import Organizacion

from .almacen import AlmacenPrivado

# Sin 0/O ni 1/I/L para que el código se pueda dictar en la puerta sin confusiones.
ALFABETO_CODIGO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
LARGO_CODIGO = 10


def generar_codigo():
    return "".join(secrets.choice(ALFABETO_CODIGO) for _ in range(LARGO_CODIGO))


def ruta_credencial(compra, nombre):
    extension = nombre.rsplit(".", 1)[-1].lower()
    return f"credenciales/{compra.evento_id}/{compra.pk}.{extension}"


class CodigoDescuento(models.Model):
    """Módulo +2: descuento por porcentaje o monto fijo, con vigencia y usos máximos."""

    class Tipo(models.TextChoices):
        PORCENTAJE = "porcentaje", "Porcentaje"
        MONTO = "monto", "Monto fijo por boleto"

    organizacion = models.ForeignKey(
        Organizacion, on_delete=models.CASCADE, related_name="codigos_descuento"
    )
    codigo = models.CharField(max_length=20, help_text="Letras, números y guiones. Ej. PREVENTA-UNI")
    tipo = models.CharField(max_length=10, choices=Tipo.choices, default=Tipo.PORCENTAJE)
    valor = models.DecimalField(
        max_digits=8, decimal_places=2,
        help_text="Porcentaje (1 a 100) o pesos que se descuentan a cada boleto.",
    )
    valido_desde = models.DateTimeField("válido desde")
    valido_hasta = models.DateTimeField("válido hasta", db_index=True)
    usos_maximos = models.PositiveIntegerField("usos máximos", help_text="Compras que pueden usarlo.")
    tipos = models.ManyToManyField(
        TipoBoleto, related_name="codigos_descuento", verbose_name="tipos de boleto a los que aplica"
    )
    activo = models.BooleanField(default=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-creado"]
        verbose_name = "código de descuento"
        verbose_name_plural = "códigos de descuento"
        constraints = [
            models.UniqueConstraint(
                fields=["organizacion", "codigo"], name="codigo_unico_por_organizacion"
            ),
            models.CheckConstraint(condition=Q(valor__gt=0), name="descuento_positivo"),
            models.CheckConstraint(
                condition=~Q(tipo="porcentaje") | Q(valor__lte=100),
                name="porcentaje_maximo_100",
            ),
            models.CheckConstraint(
                condition=Q(valido_hasta__gt=F("valido_desde")), name="vigencia_valida"
            ),
            models.CheckConstraint(condition=Q(usos_maximos__gte=1), name="al_menos_un_uso"),
        ]

    def __str__(self):
        return self.codigo

    def descripcion(self):
        if self.tipo == self.Tipo.PORCENTAJE:
            return f"{self.valor.normalize():f}% de descuento"
        return f"${self.valor} menos por boleto"

    def descuento_para(self, precio):
        """Cuánto se descuenta a un boleto de `precio`. Nunca más que el precio."""
        if self.tipo == self.Tipo.PORCENTAJE:
            descuento = (precio * self.valor / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
        else:
            descuento = self.valor
        return min(descuento, precio)

    def vigente(self, momento=None):
        momento = momento or timezone.now()
        return self.activo and self.valido_desde <= momento < self.valido_hasta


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
    codigo_descuento = models.ForeignKey(
        CodigoDescuento, on_delete=models.PROTECT, null=True, blank=True, related_name="compras"
    )
    descuento = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    apartado_hasta = models.DateTimeField(db_index=True)
    credencial = models.FileField(
        upload_to=ruta_credencial, storage=AlmacenPrivado(), blank=True
    )
    stripe_sesion = models.CharField(max_length=255, blank=True)
    stripe_pago = models.CharField(max_length=255, blank=True)
    url_pago = models.URLField(max_length=1000, blank=True)
    url_ficha = models.URLField(max_length=1000, blank=True)
    creada = models.DateTimeField(auto_now_add=True)
    pagada_en = models.DateTimeField(null=True, blank=True, db_index=True)  # panel por periodo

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
    precio = models.DecimalField(max_digits=10, decimal_places=2)  # ya con descuento
    descuento = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    codigo = models.CharField(max_length=LARGO_CODIGO, unique=True, default=generar_codigo)
    titular = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="boletos"
    )
    asiento = models.ForeignKey(
        Asiento, on_delete=models.PROTECT, null=True, blank=True, related_name="boletos"
    )
    # Se marca al pagarse. Mientras está apartado, el asiento lo protege el bloqueo de
    # la compra; ya pagado, la base de datos garantiza que no se venda dos veces.
    asiento_vendido = models.BooleanField(default=False)

    class Meta:
        ordering = ["tipo__nombre", "asiento__fila", "asiento__numero", "codigo"]
        constraints = [
            models.UniqueConstraint(
                fields=["asiento"],
                condition=Q(asiento_vendido=True),
                name="asiento_vendido_una_vez",
            )
        ]

    def __str__(self):
        return f"{self.codigo} · {self.tipo.nombre}"


class Transferencia(models.Model):
    """Módulo +3: historial de cambios de titular de un boleto."""

    boleto = models.ForeignKey(Boleto, on_delete=models.CASCADE, related_name="transferencias")
    de = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    a = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    codigo_anterior = models.CharField(max_length=LARGO_CODIGO)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["fecha"]

    def __str__(self):
        return f"{self.boleto} · {self.de} → {self.a}"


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
