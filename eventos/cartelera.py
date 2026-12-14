# eventos/cartelera.py
"""Búsqueda de la cartelera y su caché en Redis.

La cartelera es la página pública más visitada. Guardamos en caché el resultado de
cada búsqueda; la clave lleva un número de versión que sube cada vez que cambia un
evento, un tipo de boleto, una sede o una organización (ver signals.py). Así no hay
que buscar y borrar claves: las viejas simplemente ya no se piden y Redis las expira.

Además, la caché dura solo hasta el siguiente cambio "por tiempo": el fin de una
preventa (el precio sube solo) o el fin de un evento (sale de la cartelera).
"""
import hashlib
import json
import time
from datetime import timedelta

from django import forms
from django.core.cache import caches
from django.db.models import Case, F, Min, Q, When
from django.utils import timezone

from organizaciones.models import Organizacion

from .models import Evento, Sede

CLAVE_VERSION = "version"
VIGENCIA_MAXIMA = 600  # segundos


def almacen():
    return caches["cartelera"]


def version():
    cache = almacen()
    numero = cache.get(CLAVE_VERSION)
    if numero is None:
        # time_ns y no 1: si Redis perdió la versión, no reutilizamos claves viejas.
        cache.add(CLAVE_VERSION, time.time_ns(), None)
        numero = cache.get(CLAVE_VERSION)
    return numero


def invalidar():
    cache = almacen()
    try:
        cache.incr(CLAVE_VERSION)
    except ValueError:  # no existía
        cache.set(CLAVE_VERSION, time.time_ns(), None)


class FormularioBusqueda(forms.Form):
    ORDENES = [("fecha", "Más próximos"), ("precio", "Más baratos")]

    q = forms.CharField(label="Buscar", max_length=80, required=False)
    ciudad = forms.ChoiceField(required=False)
    desde = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    hasta = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    precio_max = forms.DecimalField(
        label="Precio máximo", required=False, min_value=0, max_digits=8, decimal_places=2
    )
    orden = forms.ChoiceField(choices=ORDENES, required=False)

    def __init__(self, *args, ciudades, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["ciudad"].choices = [("", "Todas las ciudades")] + [(c, c) for c in ciudades]

    def filtros(self):
        """Solo los filtros con valor, ya validados: también son la clave de la caché."""
        if not self.is_valid():
            return {}
        return {campo: valor for campo, valor in self.cleaned_data.items() if valor not in ("", None)}


def en_venta(momento):
    return Evento.objects.filter(
        estado__in=[Evento.Estado.PUBLICADO, Evento.Estado.ACCESO_ABIERTO],
        fin__gt=momento,
        organizacion__estado=Organizacion.Estado.APROBADA,
    )


def con_precio_desde(eventos, momento=None):
    """Precio más bajo vigente (con preventa si aún aplica) y cuándo termina la próxima preventa."""
    momento = momento or timezone.now()
    en_preventa = Q(tipos_boleto__fin_preventa__gt=momento)
    return eventos.annotate(
        precio_desde=Min(
            Case(When(en_preventa, then=F("tipos_boleto__precio_preventa")),
                 default=F("tipos_boleto__precio"))
        ),
        proximo_fin_preventa=Min(Case(When(en_preventa, then=F("tipos_boleto__fin_preventa")))),
    )


def buscar(filtros, momento=None):
    momento = momento or timezone.now()
    eventos = en_venta(momento).select_related("sede", "organizacion")
    # Cada palabra debe aparecer en algún campo, sin importar acentos ni mayúsculas:
    # "jazz torreon" encuentra «Noche de Jazz» en Torreón.
    for palabra in filtros.get("q", "").split():
        eventos = eventos.filter(
            Q(titulo__unaccent__icontains=palabra)
            | Q(descripcion__unaccent__icontains=palabra)
            | Q(sede__nombre__unaccent__icontains=palabra)
            | Q(sede__ciudad__unaccent__icontains=palabra)
            | Q(organizacion__nombre__unaccent__icontains=palabra)
        )
    if ciudad := filtros.get("ciudad"):
        eventos = eventos.filter(sede__ciudad=ciudad)
    if desde := filtros.get("desde"):
        eventos = eventos.filter(inicio__date__gte=desde)
    if hasta := filtros.get("hasta"):
        eventos = eventos.filter(inicio__date__lte=hasta)
    eventos = con_precio_desde(eventos, momento)
    if (precio_max := filtros.get("precio_max")) is not None:
        eventos = eventos.filter(precio_desde__lte=precio_max)
    if filtros.get("orden") == "precio":
        return eventos.order_by(F("precio_desde").asc(nulls_last=True), "inicio")
    return eventos.order_by("inicio")


def vigencia(eventos, momento):
    """Segundos hasta el próximo cambio por tiempo, con un máximo de 10 minutos."""
    cambios = [e.fin for e in eventos] + [
        e.proximo_fin_preventa for e in eventos if e.proximo_fin_preventa
    ]
    limite = min(cambios, default=momento + timedelta(seconds=VIGENCIA_MAXIMA))
    return max(1, min(VIGENCIA_MAXIMA, int((limite - momento).total_seconds()) + 1))


def clave(nombre, datos=None):
    huella = hashlib.md5(
        json.dumps(datos or {}, sort_keys=True, default=str).encode()
    ).hexdigest()
    return f"v{version()}:{nombre}:{huella}"


def eventos_de_la_cartelera(filtros):
    cache = almacen()
    llave = clave("eventos", filtros)
    eventos = cache.get(llave)
    if eventos is None:
        momento = timezone.now()
        eventos = list(buscar(filtros, momento))
        cache.set(llave, eventos, vigencia(eventos, momento))
    return eventos


def ciudades():
    cache = almacen()
    llave = clave("ciudades")
    lista = cache.get(llave)
    if lista is None:
        lista = list(
            Sede.objects.filter(eventos__in=en_venta(timezone.now()))
            .values_list("ciudad", flat=True)
            .distinct()
            .order_by("ciudad")
        )
        cache.set(llave, lista, VIGENCIA_MAXIMA)
    return lista
