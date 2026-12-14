# eventos/models.py
import uuid
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.urls import reverse
from django.utils import timezone
from PIL import Image, ImageOps

from organizaciones.models import Membresia, Organizacion

TAMANO_MAXIMO_IMAGEN = 3 * 1024 * 1024  # Nginx acepta hasta 5M por petición
TAMANO_MINIATURA = (480, 270)  # 16:9


def validar_tamano_imagen(archivo):
    if archivo.size > TAMANO_MAXIMO_IMAGEN:
        raise ValidationError("La imagen no puede pesar más de 3 MB.")


class Sede(models.Model):
    organizacion = models.ForeignKey(
        Organizacion, on_delete=models.CASCADE, related_name="sedes"
    )
    nombre = models.CharField(max_length=120)
    direccion = models.CharField("dirección", max_length=200)
    ciudad = models.CharField(max_length=80, db_index=True)  # filtro de la cartelera

    class Meta:
        ordering = ["nombre"]
        constraints = [
            models.UniqueConstraint(
                fields=["organizacion", "nombre"], name="sede_unica_por_organizacion"
            )
        ]

    def __str__(self):
        return f"{self.nombre}, {self.ciudad}"


class Evento(models.Model):
    class Estado(models.TextChoices):
        BORRADOR = "borrador", "Borrador"
        PUBLICADO = "publicado", "Publicado"
        ACCESO_ABIERTO = "acceso", "Acceso abierto"
        FINALIZADO = "finalizado", "Finalizado"
        CANCELADO = "cancelado", "Cancelado"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organizacion = models.ForeignKey(
        Organizacion, on_delete=models.CASCADE, related_name="eventos"
    )
    sede = models.ForeignKey(Sede, on_delete=models.PROTECT, related_name="eventos")
    titulo = models.CharField("título", max_length=150)
    descripcion = models.TextField("descripción", blank=True)
    inicio = models.DateTimeField(db_index=True)
    fin = models.DateTimeField()
    imagen = models.ImageField(
        upload_to="eventos/", blank=True, validators=[validar_tamano_imagen]
    )
    miniatura = models.ImageField(upload_to="eventos/miniaturas/", blank=True, editable=False)
    estado = models.CharField(
        max_length=10, choices=Estado, default=Estado.BORRADOR, db_index=True
    )
    responsable = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="eventos_a_cargo"
    )
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["inicio"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(fin__gt=models.F("inicio")),
                name="evento_termina_despues_de_empezar",
            )
        ]
        # La cartelera filtra por estado y fin, y ordena por inicio.
        indexes = [models.Index(fields=["estado", "fin", "inicio"], name="evento_cartelera_idx")]

    def __str__(self):
        return self.titulo

    def get_absolute_url(self):
        return reverse("detalle_evento", args=[self.pk])

    def url_organizacion(self):
        return reverse("evento_org", args=[self.organizacion.slug, self.pk])

    def clean(self):
        if self.inicio and self.fin and self.fin <= self.inicio:
            raise ValidationError({"fin": "El evento debe terminar después de empezar."})

    # ----- Miniatura generada con Pillow -----

    def save(self, *args, **kwargs):
        imagen_cambio = self._imagen_cambio()
        super().save(*args, **kwargs)
        if imagen_cambio:
            self.generar_miniatura()

    def _imagen_cambio(self):
        if not self.imagen:
            return bool(self.miniatura)
        if self._state.adding:
            return True
        anterior = Evento.objects.filter(pk=self.pk).values_list("imagen", flat=True).first()
        return anterior != self.imagen.name or not self.miniatura

    def generar_miniatura(self):
        if not self.imagen:
            self.miniatura = ""
        else:
            self.imagen.open()
            with Image.open(self.imagen) as original:
                # Las fotos de celular guardan su giro en los datos EXIF en vez de girar
                # los pixeles; exif_transpose los gira para que la miniatura salga derecha.
                derecha = ImageOps.exif_transpose(original)
                miniatura = ImageOps.fit(derecha.convert("RGB"), TAMANO_MINIATURA)
                salida = BytesIO()
                miniatura.save(salida, "JPEG", quality=85)
            nombre = f"{Path(self.imagen.name).stem}.jpg"
            self.miniatura.save(nombre, ContentFile(salida.getvalue()), save=False)
        Evento.objects.filter(pk=self.pk).update(miniatura=self.miniatura.name or "")

    # ----- Fechas -----

    def es_el_dia(self, momento=None):
        """¿La fecha local de `momento` cae dentro de los días del evento?"""
        dia = timezone.localdate(momento or timezone.now())
        return timezone.localdate(self.inicio) <= dia <= timezone.localdate(self.fin)

    @property
    def en_venta(self):
        return self.estado in {self.Estado.PUBLICADO, self.Estado.ACCESO_ABIERTO} and (
            timezone.now() < self.fin
        )


class TipoBoleto(models.Model):
    evento = models.ForeignKey(
        Evento, on_delete=models.CASCADE, related_name="tipos_boleto"
    )
    nombre = models.CharField(max_length=60, help_text="Por ejemplo: General, VIP, Estudiante.")
    requiere_credencial = models.BooleanField(
        "requiere credencial de estudiante", default=False
    )
    cupo = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    precio = models.DecimalField(
        max_digits=8, decimal_places=2, validators=[MinValueValidator(1)]
    )
    precio_preventa = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    fin_preventa = models.DateTimeField("fin de la preventa", null=True, blank=True)

    class Meta:
        ordering = ["precio"]
        verbose_name = "tipo de boleto"
        verbose_name_plural = "tipos de boleto"
        constraints = [
            models.UniqueConstraint(
                fields=["evento", "nombre"], name="tipo_de_boleto_unico_por_evento"
            ),
            models.CheckConstraint(
                condition=models.Q(cupo__gte=1), name="cupo_al_menos_uno"
            ),
            # La preventa va completa (precio y fecha) o no va.
            models.CheckConstraint(
                condition=(
                    models.Q(precio_preventa__isnull=True, fin_preventa__isnull=True)
                    | models.Q(
                        precio_preventa__isnull=False,
                        fin_preventa__isnull=False,
                        precio_preventa__lt=models.F("precio"),
                    )
                ),
                name="preventa_completa_y_mas_barata",
            ),
        ]

    def __str__(self):
        return f"{self.nombre} · {self.evento}"

    def en_preventa(self, momento=None):
        momento = momento or timezone.now()
        return self.fin_preventa is not None and momento < self.fin_preventa

    def precio_actual(self, momento=None):
        """Al terminar la preventa el precio cambia solo: se calcula al consultarlo."""
        return self.precio_preventa if self.en_preventa(momento) else self.precio

    def clean(self):
        if (self.precio_preventa is None) != (self.fin_preventa is None):
            raise ValidationError(
                "Para la preventa escribe el precio y la fecha en que termina, o ninguno."
            )
        if self.precio_preventa is not None and self.precio is not None:
            if self.precio_preventa >= self.precio:
                raise ValidationError(
                    {"precio_preventa": "El precio de preventa debe ser menor que el normal."}
                )
        if self.fin_preventa and self.evento_id and self.fin_preventa > self.evento.inicio:
            raise ValidationError(
                {"fin_preventa": "La preventa debe terminar antes de que empiece el evento."}
            )


class CambioEstadoEvento(models.Model):
    """Historial del flujo: quién, cuándo, de qué estado a cuál y por qué."""

    evento = models.ForeignKey(Evento, on_delete=models.CASCADE, related_name="historial")
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    de = models.CharField(max_length=10, choices=Evento.Estado)
    a = models.CharField(max_length=10, choices=Evento.Estado)
    comentario = models.CharField(max_length=300, blank=True)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fecha"]
        verbose_name = "cambio de estado"
        verbose_name_plural = "historial de estados"

    def __str__(self):
        return f"{self.evento}: {self.get_de_display()} → {self.get_a_display()}"


# ----- Flujo de estados -----

E = Evento.Estado
R = Membresia.Rol

# (desde, hacia): (rol que puede hacerlo, texto del botón, ¿comentario obligatorio?)
TRANSICIONES = {
    (E.BORRADOR, E.PUBLICADO): (R.ORGANIZADOR, "Publicar", False),
    (E.PUBLICADO, E.ACCESO_ABIERTO): (R.ACCESO, "Abrir el acceso", False),
    (E.ACCESO_ABIERTO, E.FINALIZADO): (R.ORGANIZADOR, "Finalizar", False),
    (E.BORRADOR, E.CANCELADO): (R.ORGANIZADOR, "Cancelar", True),
    (E.PUBLICADO, E.CANCELADO): (R.ORGANIZADOR, "Cancelar", True),
}


class TransicionInvalida(Exception):
    pass


def transiciones_disponibles(evento, rol):
    return [
        {"a": hacia, "texto": texto, "comentario_obligatorio": obligatorio}
        for (desde, hacia), (rol_permitido, texto, obligatorio) in TRANSICIONES.items()
        if desde == evento.estado and rol_permitido == rol
    ]


def cambiar_estado(evento, nuevo, membresia, comentario=""):
    """Valida y aplica un cambio de estado. Todo se revisa en el servidor."""
    clave = (evento.estado, nuevo)
    if clave not in TRANSICIONES:
        raise TransicionInvalida(
            f"No se puede pasar de «{evento.get_estado_display()}» a "
            f"«{Evento.Estado(nuevo).label if nuevo in Evento.Estado.values else nuevo}»."
        )
    rol_permitido, _, comentario_obligatorio = TRANSICIONES[clave]
    if membresia.rol != rol_permitido:
        raise TransicionInvalida(
            f"Solo el rol «{R(rol_permitido).label}» puede hacer este cambio."
        )
    comentario = comentario.strip()
    if comentario_obligatorio and not comentario:
        raise TransicionInvalida("Escribe el motivo en el comentario.")
    if nuevo == E.PUBLICADO:
        if not evento.tipos_boleto.exists():
            raise TransicionInvalida("Agrega al menos un tipo de boleto antes de publicar.")
        if evento.inicio <= timezone.now():
            raise TransicionInvalida("No se puede publicar un evento que ya empezó.")
    if nuevo == E.ACCESO_ABIERTO and not evento.es_el_dia():
        raise TransicionInvalida("El acceso solo se abre el día del evento.")

    # Se actualiza solo si sigue en el estado que vimos: dos clics a la vez no
    # aplican el cambio dos veces.
    anterior = evento.estado
    cambiados = Evento.objects.filter(pk=evento.pk, estado=anterior).update(estado=nuevo)
    if not cambiados:
        raise TransicionInvalida("El evento cambió mientras tanto. Recarga la página.")
    evento.estado = nuevo
    return CambioEstadoEvento.objects.create(
        evento=evento,
        usuario=membresia.usuario,
        de=anterior,
        a=nuevo,
        comentario=comentario,
    )


LETRAS_FILA = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


class Asiento(models.Model):
    """Módulo +3: un asiento numerado. La zona es el tipo de boleto (p. ej. VIP)."""

    tipo = models.ForeignKey(TipoBoleto, on_delete=models.CASCADE, related_name="asientos")
    fila = models.CharField(max_length=2)
    numero = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ["fila", "numero"]
        constraints = [
            models.UniqueConstraint(
                fields=["tipo", "fila", "numero"], name="asiento_unico_en_zona"
            )
        ]

    def __str__(self):
        return f"{self.fila}{self.numero}"


@transaction.atomic
def generar_asientos(tipo, filas, por_fila):
    """Reemplaza los asientos de la zona y ajusta el cupo al número de asientos."""
    tipo.asientos.all().delete()
    Asiento.objects.bulk_create(
        Asiento(tipo=tipo, fila=LETRAS_FILA[f], numero=n)
        for f in range(filas)
        for n in range(1, por_fila + 1)
    )
    tipo.cupo = filas * por_fila
    tipo.save(update_fields=["cupo"])
