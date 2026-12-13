# organizaciones/models.py
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone

VIGENCIA_INVITACION = timedelta(days=7)


class Organizacion(models.Model):
    """Un organizador de eventos (una empresa, una asociación, un foro)."""

    class Estado(models.TextChoices):
        PENDIENTE = "pendiente", "Pendiente de aprobación"
        APROBADA = "aprobada", "Aprobada"
        RECHAZADA = "rechazada", "Rechazada"

    nombre = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140, unique=True)
    descripcion = models.TextField("descripción", blank=True)
    dueno = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="organizaciones_propias",
        verbose_name="dueño",
    )
    miembros = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        through="Membresia",
        related_name="organizaciones",
    )
    estado = models.CharField(
        max_length=10, choices=Estado, default=Estado.PENDIENTE, db_index=True
    )
    creada = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["nombre"]
        verbose_name = "organización"
        verbose_name_plural = "organizaciones"
        permissions = [("aprobar_organizacion", "Puede aprobar organizaciones")]

    def __str__(self):
        return self.nombre

    def get_absolute_url(self):
        return reverse("panel_organizacion", kwargs={"slug": self.slug})


class Membresia(models.Model):
    """El rol de un usuario dentro de una organización."""

    class Rol(models.TextChoices):
        ORGANIZADOR = "organizador", "Organizador"
        ACCESO = "acceso", "Personal de acceso"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="membresias"
    )
    organizacion = models.ForeignKey(
        Organizacion, on_delete=models.CASCADE, related_name="membresias"
    )
    rol = models.CharField(max_length=12, choices=Rol)
    creada = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["organizacion", "usuario__email"]
        verbose_name = "membresía"
        verbose_name_plural = "membresías"
        constraints = [
            models.UniqueConstraint(
                fields=["usuario", "organizacion"], name="una_membresia_por_organizacion"
            )
        ]

    def __str__(self):
        return f"{self.usuario} · {self.organizacion} ({self.get_rol_display()})"


class Invitacion(models.Model):
    """Enlace de un solo uso para unirse a una organización con un rol."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organizacion = models.ForeignKey(
        Organizacion, on_delete=models.CASCADE, related_name="invitaciones"
    )
    correo = models.EmailField()
    rol = models.CharField(max_length=12, choices=Membresia.Rol)
    invitada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    creada = models.DateTimeField(auto_now_add=True)
    aceptada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    fecha_aceptada = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-creada"]
        verbose_name = "invitación"
        verbose_name_plural = "invitaciones"
        constraints = [
            # Solo una invitación sin aceptar por correo en cada organización.
            models.UniqueConstraint(
                fields=["organizacion", "correo"],
                condition=models.Q(fecha_aceptada__isnull=True),
                name="una_invitacion_pendiente_por_correo",
            )
        ]

    def __str__(self):
        return f"{self.correo} → {self.organizacion}"

    @property
    def vence(self):
        return self.creada + VIGENCIA_INVITACION

    @property
    def usada(self):
        return self.fecha_aceptada is not None

    @property
    def vencida(self):
        # Nada se ejecuta solo: se compara con la hora actual al consultarla.
        return not self.usada and timezone.now() >= self.vence
