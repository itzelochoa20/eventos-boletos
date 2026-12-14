# boletos/servicios.py
"""Reglas de la venta: cupo, límite por persona, apartados y pagos con Stripe.

Todo se calcula en el servidor. Los apartados vencen "solos" porque cada consulta
compara `apartado_hasta` con la hora actual: no hay ninguna tarea programada.
"""
import logging
from datetime import datetime, timedelta, timezone as tz
from decimal import Decimal

import stripe
from django.conf import settings
from django.db import transaction
from django.db.models import Count
from django.urls import reverse
from django.utils import timezone

from eventos.models import Evento, TipoBoleto
from organizaciones.correos import enviar_aviso

from .models import (
    VIGENCIA_SESION_STRIPE,
    Boleto,
    CodigoDescuento,
    Compra,
    EventoStripe,
    ocupa_cupo,
)

MINIMO_OXXO = 10  # Stripe no genera fichas OXXO de menos de $10

logger = logging.getLogger(__name__)


class CompraRechazada(Exception):
    """La compra rompe una regla; el mensaje se muestra tal cual al usuario."""


def cliente_stripe():
    return stripe.StripeClient(settings.STRIPE_SECRET_KEY)


def tipos_con_disponibles(evento, momento=None):
    """Tipos de boleto del evento con `ocupados` y `disponibles`, en una consulta."""
    tipos = list(
        evento.tipos_boleto.annotate(
            ocupados=Count("boletos", filter=ocupa_cupo(momento, prefijo="boletos__compra__"))
        ).order_by("precio", "nombre")
    )
    for tipo in tipos:
        tipo.disponibles = max(tipo.cupo - tipo.ocupados, 0)
    return tipos


def boletos_de_la_persona(usuario, evento, momento=None):
    """Cuántos boletos tiene apartados o pagados en el evento, sumando todas sus compras."""
    return Boleto.objects.filter(
        ocupa_cupo(momento), compra__usuario=usuario, compra__evento=evento
    ).count()


def revisar_lugar(usuario, evento, cantidades, tipos, momento):
    """Lanza CompraRechazada si no hay cupo o si se pasa del límite por persona.

    Debe llamarse con los tipos ya bloqueados (select_for_update).
    """
    ocupados = dict(
        Boleto.objects.filter(ocupa_cupo(momento), tipo__in=list(cantidades))
        .values_list("tipo")
        .annotate(n=Count("pk"))
    )
    for pk, cantidad in cantidades.items():
        disponibles = tipos[pk].cupo - ocupados.get(pk, 0)
        if cantidad > disponibles:
            if disponibles <= 0:
                raise CompraRechazada(f"Ya no quedan boletos «{tipos[pk].nombre}».")
            raise CompraRechazada(
                f"Solo quedan {disponibles} boletos «{tipos[pk].nombre}»."
            )
    maximo = settings.MAXIMO_BOLETOS_POR_EVENTO
    ya_tiene = boletos_de_la_persona(usuario, evento, momento)
    if ya_tiene + sum(cantidades.values()) > maximo:
        restantes = max(maximo - ya_tiene, 0)
        raise CompraRechazada(
            f"Puedes tener máximo {maximo} boletos por evento, sumando todas tus compras. "
            f"Ya tienes {ya_tiene}; puedes agregar {restantes}."
        )


def bloquear_tipos(evento):
    """Bloquea los tipos del evento: las compras del mismo evento se forman en fila.

    Así dos personas no pueden llevarse el último lugar al mismo tiempo, y una
    persona no puede pasarse de 6 abriendo dos pestañas.
    """
    return {
        tipo.pk: tipo
        for tipo in TipoBoleto.objects.select_for_update().filter(evento=evento).order_by("pk")
    }


def usos_del_codigo(codigo, momento=None, excluir=None):
    """Compras pagadas o con apartado vigente que usan el código. Lo vencido no cuenta."""
    usos = Compra.objects.filter(ocupa_cupo(momento, prefijo=""), codigo_descuento=codigo)
    if excluir:
        usos = usos.exclude(pk=excluir.pk)
    return usos.count()


def bloquear_codigo(evento, texto):
    """Busca el código de la organización del evento y lo bloquea.

    Con el bloqueo, dos pagos al mismo tiempo no pueden usar el último uso:
    el segundo espera a que el primero termine y ya lo ve contado.
    """
    return (
        CodigoDescuento.objects.select_for_update()
        .filter(organizacion=evento.organizacion_id, codigo__iexact=texto.strip())
        .first()
    )


def revisar_codigo(codigo, texto, cantidades, momento):
    if codigo is None:
        raise CompraRechazada(f"El código «{texto.strip().upper()}» no existe para este evento.")
    if not codigo.activo:
        raise CompraRechazada(f"El código «{codigo}» ya no está activo.")
    if momento < codigo.valido_desde:
        raise CompraRechazada(
            f"El código «{codigo}» se puede usar a partir del "
            f"{timezone.localtime(codigo.valido_desde):%d/%m/%Y %H:%M}."
        )
    if momento >= codigo.valido_hasta:
        raise CompraRechazada(f"El código «{codigo}» venció.")
    if usos_del_codigo(codigo, momento) >= codigo.usos_maximos:
        raise CompraRechazada(f"El código «{codigo}» ya se usó el máximo de veces.")
    aplicables = set(codigo.tipos.values_list("pk", flat=True)) & set(cantidades)
    if not aplicables:
        raise CompraRechazada(f"El código «{codigo}» no aplica a los boletos que elegiste.")
    return aplicables


@transaction.atomic
def apartar(usuario, evento, cantidades, metodo, credencial=None, momento=None, codigo=""):
    """Crea la compra con sus boletos apartados. Lanza CompraRechazada si rompe una regla."""
    momento = momento or timezone.now()
    cantidades = {pk: n for pk, n in cantidades.items() if n > 0}
    if not cantidades:
        raise CompraRechazada("Elige al menos un boleto.")

    tipos = bloquear_tipos(evento)
    evento.refresh_from_db(fields=["estado", "fin"])
    if not evento.en_venta:
        raise CompraRechazada("Este evento ya no está a la venta.")
    if not set(cantidades) <= set(tipos):
        raise CompraRechazada("Ese tipo de boleto no es de este evento.")
    if any(tipos[pk].requiere_credencial for pk in cantidades) and not credencial:
        raise CompraRechazada("El boleto de estudiante requiere subir tu credencial vigente.")
    revisar_lugar(usuario, evento, cantidades, tipos, momento)
    descuento, aplicables = None, set()
    if codigo and codigo.strip():
        descuento = bloquear_codigo(evento, codigo)
        aplicables = revisar_codigo(descuento, codigo, cantidades, momento)

    boletos = []
    for pk, n in cantidades.items():
        base = tipos[pk].precio_actual(momento)
        rebaja = descuento.descuento_para(base) if pk in aplicables else Decimal("0")
        boletos += [
            Boleto(tipo=tipos[pk], precio=base - rebaja, descuento=rebaja, titular=usuario)
            for _ in range(n)
        ]
    total = sum(boleto.precio for boleto in boletos)
    if metodo == Compra.Metodo.OXXO and 0 < total < MINIMO_OXXO:
        raise CompraRechazada(f"Con OXXO el pago mínimo es de ${MINIMO_OXXO}. Paga con tarjeta.")

    if metodo == Compra.Metodo.TARJETA:
        vigencia = timedelta(minutes=settings.MINUTOS_APARTADO_TARJETA)
    else:
        vigencia = VIGENCIA_SESION_STRIPE  # mientras genera su ficha en Stripe
    compra = Compra.objects.create(
        usuario=usuario, evento=evento, metodo=metodo, total=total,
        codigo_descuento=descuento, descuento=sum(b.descuento for b in boletos),
        apartado_hasta=momento + vigencia,
    )
    if credencial:
        compra.credencial.save(credencial.name, credencial)
    for boleto in boletos:
        boleto.compra = compra
    Boleto.objects.bulk_create(boletos)
    return compra


def confirmar_sin_pago(compra):
    """Una compra de $0 (descuento del 100 %) no pasa por Stripe: queda pagada al momento."""
    actualizadas = Compra.objects.filter(pk=compra.pk, estado=Compra.Estado.APARTADA).update(
        estado=Compra.Estado.PAGADA, pagada_en=timezone.now()
    )
    if actualizadas:
        compra.refresh_from_db()
        enviar_aviso_de_compra("boletos_pagados", compra)


def nombre_de_linea(compra, linea):
    nombre = f"{compra.evento.titulo} · {linea['tipo__nombre']}"
    if linea["descuento"]:
        nombre += f" (código {compra.codigo_descuento}: -${linea['descuento']})"
    return nombre


def crear_sesion_de_pago(compra, request):
    """Crea el Checkout de Stripe. El monto sale de los boletos guardados, nunca del navegador."""
    lineas = (
        compra.boletos.values("tipo__nombre", "precio", "descuento")
        .annotate(cantidad=Count("pk"))
        .order_by("tipo__nombre")
    )
    url_compra = request.build_absolute_uri(compra.get_absolute_url())
    params = {
        "mode": "payment",
        "allowed_payment_method_types": ["oxxo" if compra.metodo == Compra.Metodo.OXXO else "card"],
        "line_items": [
            {
                "price_data": {
                    "currency": "mxn",
                    "unit_amount": int(linea["precio"] * 100),
                    "product_data": {"name": nombre_de_linea(compra, linea)},
                },
                "quantity": linea["cantidad"],
            }
            for linea in lineas
        ],
        "customer_email": compra.usuario.email,
        "client_reference_id": str(compra.pk),
        "metadata": {"compra": str(compra.pk)},
        "success_url": url_compra + "?pago=listo",
        "cancel_url": url_compra + "?pago=cancelado",
        "expires_at": int((timezone.now() + VIGENCIA_SESION_STRIPE).timestamp()),
    }
    if compra.metodo == Compra.Metodo.OXXO:
        params["payment_method_options"] = {
            "oxxo": {"expires_after_days": settings.DIAS_FICHA_OXXO}
        }
    try:
        sesion = cliente_stripe().v1.checkout.sessions.create(params=params)
    except stripe.StripeError:
        logger.exception("Stripe no creó la sesión de la compra %s", compra.pk)
        Compra.objects.filter(pk=compra.pk).update(estado=Compra.Estado.CANCELADA)
        raise CompraRechazada(
            "No pudimos conectar con el sistema de pagos. Liberamos tus lugares; intenta de nuevo."
        )
    compra.stripe_sesion = sesion.id
    compra.url_pago = sesion.url
    compra.save(update_fields=["stripe_sesion", "url_pago"])
    return sesion.url


def cancelar(compra):
    """Libera los lugares de una compra apartada. Devuelve True si cambió."""
    return bool(
        Compra.objects.filter(pk=compra.pk, estado__in=Compra.ESTADOS_APARTADO).update(
            estado=Compra.Estado.CANCELADA
        )
    )


def cantidades_de(compra):
    return dict(compra.boletos.values_list("tipo").annotate(n=Count("pk")))


def hay_lugar_todavia(compra, momento):
    """Para un pago que llega con el apartado vencido: ¿se puede respetar?"""
    tipos = bloquear_tipos(compra.evento)
    try:
        revisar_lugar(compra.usuario, compra.evento, cantidades_de(compra), tipos, momento)
    except CompraRechazada:
        return False
    if compra.codigo_descuento_id:
        codigo = CodigoDescuento.objects.select_for_update().get(pk=compra.codigo_descuento_id)
        if usos_del_codigo(codigo, momento, excluir=compra) >= codigo.usos_maximos:
            return False  # mientras vencía su apartado, otros agotaron el código
    return True


def confirmar_pago(compra, id_pago, momento, avisos):
    if compra.estado in (Compra.Estado.PAGADA, Compra.Estado.REEMBOLSADA):
        return  # ya se procesó
    compra.stripe_pago = id_pago or compra.stripe_pago
    if compra.aparta_lugares(momento) or hay_lugar_todavia(compra, momento):
        compra.estado = Compra.Estado.PAGADA
        compra.pagada_en = momento
        compra.save(update_fields=["estado", "pagada_en", "stripe_pago"])
        avisos.append(("boletos_pagados", compra))
    else:
        # Pagó tarde y alguien más ya ocupó sus lugares: se le devuelve el dinero.
        cliente_stripe().v1.refunds.create(params={"payment_intent": compra.stripe_pago})
        compra.estado = Compra.Estado.REEMBOLSADA
        compra.save(update_fields=["estado", "stripe_pago"])
        avisos.append(("pago_reembolsado", compra))


def vencimiento_de_ficha(id_pago, momento):
    """Fecha en que vence la ficha OXXO y su URL, según Stripe."""
    try:
        pago = cliente_stripe().v1.payment_intents.retrieve(id_pago)
        detalles = pago.next_action.oxxo_display_details
        vence = datetime.fromtimestamp(detalles.expires_after, tz=tz.utc)
        return vence, detalles.hosted_voucher_url
    except Exception:
        logger.exception("No se pudo leer la ficha OXXO %s", id_pago)
        fin_del_dia = timezone.localtime(momento).replace(hour=23, minute=59, second=59)
        return fin_del_dia + timedelta(days=settings.DIAS_FICHA_OXXO), ""


def registrar_ficha(compra, id_pago, momento, avisos):
    if compra.estado != Compra.Estado.APARTADA:
        return
    compra.stripe_pago = id_pago
    if not (compra.aparta_lugares(momento) or hay_lugar_todavia(compra, momento)):
        cliente_stripe().v1.payment_intents.cancel(id_pago)
        compra.estado = Compra.Estado.CANCELADA
        compra.save(update_fields=["estado", "stripe_pago"])
        return
    compra.apartado_hasta, compra.url_ficha = vencimiento_de_ficha(id_pago, momento)
    compra.estado = Compra.Estado.FICHA_OXXO
    compra.save(update_fields=["estado", "stripe_pago", "apartado_hasta", "url_ficha"])
    avisos.append(("ficha_oxxo", compra))


def procesar_evento_de_stripe(evento):
    """Aplica un evento del webhook. Si Stripe lo repite, no hace nada la segunda vez."""
    momento = timezone.now()
    avisos = []
    with transaction.atomic():
        _, nuevo = EventoStripe.objects.get_or_create(
            id=evento["id"], defaults={"tipo": evento["type"]}
        )
        if not nuevo:
            return "repetido"
        sesion = evento["data"]["object"]
        compra = (
            Compra.objects.select_for_update()
            .select_related("evento", "usuario")
            .filter(stripe_sesion=sesion.get("id", ""))
            .first()
        )
        if compra is None:
            return "sin compra"
        tipo = evento["type"]
        if tipo == "checkout.session.completed":
            if sesion.get("payment_status") == "paid":
                confirmar_pago(compra, sesion.get("payment_intent"), momento, avisos)
            else:
                registrar_ficha(compra, sesion.get("payment_intent"), momento, avisos)
        elif tipo == "checkout.session.async_payment_succeeded":
            confirmar_pago(compra, sesion.get("payment_intent"), momento, avisos)
        elif tipo in ("checkout.session.async_payment_failed", "checkout.session.expired"):
            cancelar(compra)
    # Los correos van después de guardar: si fallan, el pago ya quedó registrado.
    for plantilla, compra in avisos:
        enviar_aviso_de_compra(plantilla, compra)
    return "procesado"


def enviar_aviso_de_compra(plantilla, compra):
    contexto = {
        "compra": compra,
        "evento": compra.evento,
        "boletos": compra.boletos.select_related("tipo"),
        "url": settings.URL_SITIO + reverse("detalle_compra", args=[compra.pk]),
    }
    try:
        enviar_aviso(plantilla, contexto, [compra.usuario.email])
    except Exception:
        logger.exception("No se pudo enviar el aviso %s de la compra %s", plantilla, compra.pk)
