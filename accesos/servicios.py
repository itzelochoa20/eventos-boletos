# accesos/servicios.py
import re

from django.db import transaction
from django.utils import timezone
from django.utils.formats import date_format

from boletos.models import Boleto, Compra
from eventos.models import Evento

from .models import RegistroAcceso

R = RegistroAcceso.Resultado


def limpiar_codigo(texto):
    """Acepta el código con espacios, guiones o minúsculas, como lo dicte la persona."""
    return re.sub(r"[^A-Z0-9]", "", texto.upper())


def fecha_hora(momento):
    return date_format(timezone.localtime(momento), "l d \\d\\e F, H:i")


def revisar(evento, boleto, momento):
    """Devuelve (resultado, motivo). El orden importa: el primer problema es el que se dice."""
    if evento.estado != Evento.Estado.ACCESO_ABIERTO:
        return R.ACCESO_CERRADO, "El acceso a este evento no está abierto."
    if boleto is None:
        return R.NO_EXISTE, "No existe ningún boleto con ese código."
    otro = boleto.tipo.evento
    if otro.pk != evento.pk:
        if otro.organizacion_id == evento.organizacion_id:
            return R.OTRO_EVENTO, (
                f"Este boleto es de otro evento: «{otro.titulo}», {fecha_hora(otro.inicio)}."
            )
        return R.OTRO_EVENTO, "Este boleto es de otro evento."
    if boleto.compra.estado != Compra.Estado.PAGADA:
        return R.NO_PAGADO, "Este boleto no está pagado."
    if not evento.es_el_dia(momento):
        return R.OTRA_FECHA, (
            f"Este boleto es para el {date_format(timezone.localtime(evento.inicio), 'd/m/Y')}; "
            f"hoy es {date_format(timezone.localtime(momento), 'd/m/Y')}."
        )
    uso = boleto.accesos.filter(resultado=R.ACEPTADO).select_related("registrado_por").first()
    if uso:
        return R.YA_USADO, (
            f"Este boleto ya entró el {fecha_hora(uso.fecha)} "
            f"(lo registró {uso.registrado_por.email})."
        )
    lugar = f", asiento {boleto.asiento}" if boleto.asiento_id else ""
    return R.ACEPTADO, f"Adelante: {boleto.tipo.nombre}{lugar} · {boleto.titular.email}"


@transaction.atomic
def registrar_acceso(evento, texto, usuario, momento=None):
    momento = momento or timezone.now()
    codigo = limpiar_codigo(texto)
    evento.refresh_from_db(fields=["estado"])
    # Se bloquea el boleto: si dos puertas leen el mismo código, la segunda espera
    # y ya ve el registro de la primera.
    boleto = (
        Boleto.objects.select_for_update(of=("self",))
        .select_related("compra", "tipo__evento", "titular", "asiento")
        .filter(codigo=codigo)
        .first()
    )
    resultado, motivo = revisar(evento, boleto, momento)
    return RegistroAcceso.objects.create(
        evento=evento, boleto=boleto, codigo=codigo or texto[:40], resultado=resultado,
        motivo=motivo, registrado_por=usuario,
    )
