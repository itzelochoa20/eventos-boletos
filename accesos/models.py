# accesos/models.py
from django.conf import settings
from django.db import models
from django.db.models import Q

from boletos.models import Boleto
from eventos.models import Evento


class RegistroAcceso(models.Model):
    """Cada código que lee el personal en la puerta, aceptado o rechazado, con su motivo."""

    class Resultado(models.TextChoices):
        ACEPTADO = "aceptado", "Entró"
        ACCESO_CERRADO = "cerrado", "Acceso cerrado"
        NO_EXISTE = "no_existe", "Código inexistente"
        OTRO_EVENTO = "otro_evento", "Boleto de otro evento"
        NO_PAGADO = "no_pagado", "Boleto sin pagar"
        OTRA_FECHA = "otra_fecha", "Boleto de otra fecha"
        YA_USADO = "ya_usado", "Boleto ya usado"

    evento = models.ForeignKey(Evento, on_delete=models.PROTECT, related_name="accesos")
    boleto = models.ForeignKey(
        Boleto, on_delete=models.PROTECT, null=True, blank=True, related_name="accesos"
    )
    codigo = models.CharField(max_length=40)
    resultado = models.CharField(max_length=12, choices=Resultado.choices, db_index=True)
    motivo = models.CharField(max_length=250)
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    fecha = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-fecha"]
        verbose_name = "registro de acceso"
        verbose_name_plural = "registros de acceso"
        constraints = [
            # Aunque dos puertas lean el mismo código al mismo tiempo, solo entra una vez.
            models.UniqueConstraint(
                fields=["boleto"],
                condition=Q(resultado="aceptado"),
                name="boleto_entra_una_vez",
            )
        ]
        indexes = [models.Index(fields=["evento", "resultado"])]

    def __str__(self):
        return f"{self.codigo} · {self.get_resultado_display()}"

    @property
    def aceptado(self):
        return self.resultado == self.Resultado.ACEPTADO
