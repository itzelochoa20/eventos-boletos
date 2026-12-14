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
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count
from django.urls import reverse
from django.utils import timezone

from eventos.models import Asiento, Evento, TipoBoleto
from organizaciones.correos import enviar_aviso

from .models import (
    VIGENCIA_SESION_STRIPE,
    Boleto,
    CodigoDescuento,
    Compra,
    EventoStripe,
    Transferencia,
    generar_codigo,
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
            ocupados=Count(
                "boletos",
                filter=ocupa_cupo(momento, prefijo="boletos__compra__"),
                distinct=True,
            ),
            num_asientos=Count("asientos", distinct=True),
        ).order_by("precio", "nombre")
    )
    for tipo in tipos:
        tipo.disponibles = max(tipo.cupo - tipo.ocupados, 0)
        tipo.numerado = tipo.num_asientos > 0
    poner_mapa_de_asientos([t for t in tipos if t.numerado], momento)
    return tipos


def asientos_ocupados(asientos, momento=None, excluir=None):
    """Asientos (de la lista) que ya están pagados o apartados sin vencer."""
    ocupados = Boleto.objects.filter(ocupa_cupo(momento), asiento__in=asientos)
    if excluir:
        ocupados = ocupados.exclude(compra=excluir)
    return set(ocupados.values_list("asiento", flat=True))


def poner_mapa_de_asientos(tipos, momento=None):
    """Agrega `tipo.filas`: [(fila, [asiento, ...]), ...] con `asiento.ocupado`. Dos consultas."""
    if not tipos:
        return
    asientos = list(Asiento.objects.filter(tipo__in=tipos))
    ocupados = asientos_ocupados(asientos, momento)
    filas = {tipo.pk: {} for tipo in tipos}
    for asiento in asientos:
        asiento.ocupado = asiento.pk in ocupados
        filas[asiento.tipo_id].setdefault(asiento.fila, []).append(asiento)
    for tipo in tipos:
        tipo.filas = list(filas[tipo.pk].items())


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
def apartar(
    usuario, evento, cantidades, metodo, credencial=None, momento=None, codigo="", asientos=()
):
    """Crea la compra con sus boletos apartados. Lanza CompraRechazada si rompe una regla.

    `cantidades` es {tipo: n} para las zonas sin numerar; en las numeradas se eligen
    `asientos` y cada uno es un boleto.
    """
    momento = momento or timezone.now()
    cantidades = {pk: n for pk, n in cantidades.items() if n > 0}
    if not cantidades and not asientos:
        raise CompraRechazada("Elige al menos un boleto.")

    tipos = bloquear_tipos(evento)
    elegidos = revisar_asientos(evento, cantidades, set(asientos), momento)
    for asiento in elegidos:
        cantidades[asiento.tipo_id] = cantidades.get(asiento.tipo_id, 0) + 1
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

    def nuevo_boleto(pk, asiento=None):
        base = tipos[pk].precio_actual(momento)
        rebaja = descuento.descuento_para(base) if pk in aplicables else Decimal("0")
        return Boleto(tipo=tipos[pk], precio=base - rebaja, descuento=rebaja, titular=usuario,
                      asiento=asiento)

    boletos = [nuevo_boleto(asiento.tipo_id, asiento) for asiento in elegidos]
    numeradas = {asiento.tipo_id for asiento in elegidos}
    for pk, n in cantidades.items():
        if pk not in numeradas:
            boletos += [nuevo_boleto(pk) for _ in range(n)]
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


def revisar_asientos(evento, cantidades, asientos, momento):
    """Valida los asientos elegidos. Debe llamarse con los tipos ya bloqueados."""
    numeradas = set(
        Asiento.objects.filter(tipo__evento=evento).values_list("tipo", flat=True).distinct()
    )
    if numeradas & set(cantidades):
        raise CompraRechazada("En las zonas numeradas elige tus asientos en la tabla.")
    if not asientos:
        return []
    elegidos = list(
        Asiento.objects.filter(pk__in=asientos, tipo__evento=evento).order_by("fila", "numero")
    )
    if len(elegidos) != len(asientos):
        raise CompraRechazada("Ese asiento no es de este evento.")
    ocupados = asientos_ocupados(elegidos, momento)
    if ocupados:
        nombres = ", ".join(str(a) for a in elegidos if a.pk in ocupados)
        raise CompraRechazada(f"Ya está ocupado: {nombres}. Elige otro asiento.")
    return elegidos


def marcar_pagada(compra, momento):
    compra.estado = Compra.Estado.PAGADA
    compra.pagada_en = momento
    compra.save(update_fields=["estado", "pagada_en", "stripe_pago"])
    # Desde aquí la base de datos impide vender el mismo asiento otra vez.
    compra.boletos.filter(asiento__isnull=False).update(asiento_vendido=True)


def confirmar_sin_pago(compra):
    """Una compra de $0 (descuento del 100 %) no pasa por Stripe: queda pagada al momento."""
    with transaction.atomic():
        compra = Compra.objects.select_for_update().get(pk=compra.pk)
        actualizadas = compra.estado == Compra.Estado.APARTADA
        if actualizadas:
            marcar_pagada(compra, timezone.now())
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
    asientos = compra.boletos.filter(asiento__isnull=False).values_list("asiento", flat=True)
    if asientos_ocupados(list(asientos), momento, excluir=compra):
        return False  # alguien más tomó su asiento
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
        marcar_pagada(compra, momento)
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
        "boletos": compra.boletos.select_related("tipo", "asiento"),
        "url": settings.URL_SITIO + reverse("detalle_compra", args=[compra.pk]),
    }
    try:
        enviar_aviso(plantilla, contexto, [compra.usuario.email])
    except Exception:
        logger.exception("No se pudo enviar el aviso %s de la compra %s", plantilla, compra.pk)


# ---------- Transferencias (módulo +3) ----------


class TransferenciaRechazada(Exception):
    """La transferencia rompe una regla; el mensaje se muestra tal cual."""


def motivo_para_no_transferir(boleto, momento=None):
    """None si el boleto se puede transferir; si no, el motivo."""
    momento = momento or timezone.now()
    evento = boleto.tipo.evento
    if boleto.compra.estado != Compra.Estado.PAGADA:
        return "Solo se transfieren boletos pagados."
    if evento.estado not in (Evento.Estado.PUBLICADO, Evento.Estado.ACCESO_ABIERTO):
        return f"El evento está {evento.get_estado_display().lower()}."
    if momento >= evento.fin:
        return "El evento ya terminó."
    if boleto.accesos.filter(resultado="aceptado").exists():
        return "Este boleto ya se usó para entrar."
    return None


@transaction.atomic
def transferir(boleto, de, correo, momento=None):
    """Cambia el titular, guarda el historial y genera un código nuevo.

    El código nuevo es para que quien lo transfirió ya no pueda usar el anterior.
    """
    momento = momento or timezone.now()
    boleto = (
        Boleto.objects.select_for_update(of=("self",))
        .select_related("compra", "tipo__evento")
        .get(pk=boleto.pk)
    )
    if boleto.titular_id != de.pk:
        raise TransferenciaRechazada("Este boleto ya no es tuyo.")
    if motivo := motivo_para_no_transferir(boleto, momento):
        raise TransferenciaRechazada(motivo)
    destino = get_user_model().objects.filter(email__iexact=correo.strip()).first()
    if destino is None:
        raise TransferenciaRechazada(
            "No hay ninguna cuenta con ese correo. Pídele que se registre primero."
        )
    if destino.pk == de.pk:
        raise TransferenciaRechazada("No puedes transferirte un boleto a ti misma(o).")
    maximo = settings.MAXIMO_BOLETOS_POR_EVENTO
    suyos = Boleto.objects.filter(
        titular=destino, tipo__evento=boleto.tipo.evento, compra__estado=Compra.Estado.PAGADA
    ).count()
    if suyos >= maximo:
        raise TransferenciaRechazada(
            f"{destino.email} ya tiene {maximo} boletos para este evento, el máximo por persona."
        )
    transferencia = Transferencia.objects.create(
        boleto=boleto, de=de, a=destino, codigo_anterior=boleto.codigo
    )
    boleto.titular = destino
    boleto.codigo = generar_codigo()
    boleto.save(update_fields=["titular", "codigo"])
    transaction.on_commit(lambda: avisar_transferencia(transferencia))
    return transferencia


def avisar_transferencia(transferencia):
    boleto = transferencia.boleto
    contexto = {
        "transferencia": transferencia,
        "boleto": boleto,
        "evento": boleto.tipo.evento,
        "url": settings.URL_SITIO + reverse("mis_boletos"),
    }
    try:
        enviar_aviso("boleto_transferido", contexto, [transferencia.a.email])
    except Exception:
        logger.exception("No se pudo avisar la transferencia %s", transferencia.pk)
