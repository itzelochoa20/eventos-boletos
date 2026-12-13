# boletos/tests.py
import hashlib
import hmac
import json
import shutil
import tempfile
import threading
import time
import uuid
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import stripe
from django.conf import settings
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from eventos.models import Evento, Sede, TipoBoleto
from eventos.tests import DatosEventos, imagen_de_prueba
from organizaciones.tests import crear_organizacion, crear_usuario

from .models import Boleto, Compra, EventoStripe
from .servicios import CompraRechazada, apartar, tipos_con_disponibles

SECRETO = "whsec_prueba"
PRIVADO = tempfile.mkdtemp()
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"


def credencial(nombre="credencial.pdf", contenido=PDF):
    return SimpleUploadedFile(nombre, contenido, content_type="application/pdf")


def firmar(cuerpo, secreto=SECRETO):
    marca = int(time.time())
    firma = hmac.new(secreto.encode(), f"{marca}.{cuerpo}".encode(), hashlib.sha256).hexdigest()
    return f"t={marca},v1={firma}"


def cuerpo_evento(tipo, sesion, payment_status="paid", pago="pi_prueba", id_evento=None):
    return json.dumps({
        "id": id_evento or f"evt_{uuid.uuid4().hex}",
        "object": "event",
        "type": tipo,
        "data": {"object": {
            "id": sesion, "object": "checkout.session",
            "payment_status": payment_status, "payment_intent": pago,
        }},
    })


@override_settings(
    STRIPE_SECRET_KEY="sk_test_prueba", STRIPE_WEBHOOK_SECRET=SECRETO, ARCHIVOS_PRIVADOS=PRIVADO
)
class DatosVenta(DatosEventos):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Evento.objects.filter(pk=cls.evento.pk).update(estado=Evento.Estado.PUBLICADO)
        cls.evento.refresh_from_db()
        cls.estudiante = TipoBoleto.objects.create(
            evento=cls.evento, nombre="Estudiante", cupo=50, precio=150, requiere_credencial=True
        )
        cls.vip = TipoBoleto.objects.create(evento=cls.evento, nombre="VIP", cupo=3, precio=900)
        cls.compradora = crear_usuario("compradora")
        cls.otra = crear_usuario("otra")

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(PRIVADO, ignore_errors=True)

    def comprar(self, usuario, cantidades, estado=None, metodo=Compra.Metodo.TARJETA, **extra):
        compra = apartar(usuario, self.evento, {t.pk: n for t, n in cantidades.items()}, metodo,
                         **extra)
        if estado:
            Compra.objects.filter(pk=compra.pk).update(estado=estado)
            compra.refresh_from_db()
        return compra

    def vencer(self, compra):
        Compra.objects.filter(pk=compra.pk).update(
            apartado_hasta=timezone.now() - timedelta(seconds=1)
        )
        compra.refresh_from_db()


class PruebasCupo(DatosVenta):
    def test_apartados_y_vendidos_no_rebasan_el_cupo(self):
        self.comprar(self.otra, {self.vip: 2}, Compra.Estado.PAGADA)
        with self.assertRaisesMessage(CompraRechazada, "Solo quedan 1 boletos «VIP»"):
            self.comprar(self.compradora, {self.vip: 2})
        self.comprar(self.compradora, {self.vip: 1})  # justo hasta el cupo
        with self.assertRaisesMessage(CompraRechazada, "Ya no quedan boletos «VIP»"):
            self.comprar(self.lector, {self.vip: 1})

    def test_un_apartado_vencido_libera_su_lugar(self):
        compra = self.comprar(self.otra, {self.vip: 3})
        with self.assertRaises(CompraRechazada):
            self.comprar(self.compradora, {self.vip: 1})
        self.vencer(compra)  # nadie la cambia: vence al consultarla
        self.comprar(self.compradora, {self.vip: 1})

    def test_canceladas_y_reembolsadas_no_ocupan(self):
        self.comprar(self.otra, {self.vip: 2}, Compra.Estado.CANCELADA)
        self.comprar(self.lector, {self.vip: 1}, Compra.Estado.REEMBOLSADA)
        self.comprar(self.compradora, {self.vip: 3})

    def test_ficha_oxxo_aparta_hasta_que_vence(self):
        compra = self.comprar(self.otra, {self.vip: 3}, Compra.Estado.FICHA_OXXO)
        Compra.objects.filter(pk=compra.pk).update(apartado_hasta=timezone.now() + timedelta(days=2))
        with self.assertRaises(CompraRechazada):
            self.comprar(self.compradora, {self.vip: 1})
        self.vencer(compra)
        self.comprar(self.compradora, {self.vip: 1})

    def test_disponibles_por_tipo(self):
        self.comprar(self.otra, {self.vip: 2, self.general: 1})
        disponibles = {t.nombre: t.disponibles for t in tipos_con_disponibles(self.evento)}
        self.assertEqual(disponibles, {"VIP": 1, "General": 99, "Estudiante": 50})


class PruebasLimitePorPersona(DatosVenta):
    def test_maximo_seis_sumando_compras(self):
        self.comprar(self.compradora, {self.general: 3}, Compra.Estado.PAGADA)
        self.comprar(self.compradora, {self.vip: 1})
        with self.assertRaisesMessage(CompraRechazada, "Ya tienes 4; puedes agregar 2"):
            self.comprar(self.compradora, {self.general: 3})
        self.comprar(self.compradora, {self.general: 2})  # justo 6
        with self.assertRaises(CompraRechazada):
            self.comprar(self.compradora, {self.general: 1})

    def test_siete_en_una_sola_compra(self):
        with self.assertRaisesMessage(CompraRechazada, "máximo 6 boletos"):
            self.comprar(self.compradora, {self.general: 4, self.vip: 3})

    def test_lo_vencido_no_cuenta_y_otro_evento_tampoco(self):
        vieja = self.comprar(self.compradora, {self.general: 6})
        self.vencer(vieja)
        self.comprar(self.compradora, {self.general: 6})
        otro = Evento.objects.create(
            organizacion=self.foro, sede=self.sede, titulo="Otro", responsable=self.duena,
            inicio=self.ahora + timedelta(days=3), fin=self.ahora + timedelta(days=3, hours=2),
            estado=Evento.Estado.PUBLICADO,
        )
        tipo = TipoBoleto.objects.create(evento=otro, nombre="General", cupo=10, precio=100)
        apartar(self.compradora, otro, {tipo.pk: 6}, Compra.Metodo.TARJETA)


class PruebasReglasDeCompra(DatosVenta):
    def test_precio_de_preventa_cambia_solo(self):
        fin = self.general.fin_preventa
        antes = apartar(self.compradora, self.evento, {self.general.pk: 2}, "tarjeta",
                        momento=fin - timedelta(seconds=1))
        despues = apartar(self.otra, self.evento, {self.general.pk: 2}, "tarjeta", momento=fin)
        self.assertEqual(antes.total, Decimal("500.00"))
        self.assertEqual(despues.total, Decimal("600.00"))
        self.assertEqual(set(despues.boletos.values_list("precio", flat=True)), {Decimal("300")})

    def test_vigencia_del_apartado(self):
        tarjeta = self.comprar(self.compradora, {self.general: 1})
        minutos = (tarjeta.apartado_hasta - tarjeta.creada).total_seconds() / 60
        self.assertAlmostEqual(minutos, settings.MINUTOS_APARTADO_TARJETA, delta=0.1)

    def test_estudiante_requiere_credencial(self):
        with self.assertRaisesMessage(CompraRechazada, "credencial"):
            self.comprar(self.compradora, {self.estudiante: 1})
        compra = self.comprar(self.compradora, {self.estudiante: 1}, credencial=credencial())
        self.assertTrue(Path(PRIVADO, compra.credencial.name).exists())

    def test_tipo_de_otro_evento(self):
        ajeno = TipoBoleto.objects.create(evento=self.evento_rock, nombre="G", cupo=5, precio=10)
        with self.assertRaisesMessage(CompraRechazada, "no es de este evento"):
            apartar(self.compradora, self.evento, {ajeno.pk: 1}, "tarjeta")

    def test_evento_cancelado_no_vende(self):
        self.poner_estado(self.evento, Evento.Estado.CANCELADO)
        with self.assertRaisesMessage(CompraRechazada, "ya no está a la venta"):
            self.comprar(self.compradora, {self.general: 1})

    def test_codigos_unicos_y_legibles(self):
        compra = self.comprar(self.compradora, {self.general: 6})
        codigos = list(compra.boletos.values_list("codigo", flat=True))
        self.assertEqual(len(set(codigos)), 6)
        for codigo in codigos:
            self.assertRegex(codigo, r"^[A-HJKMNP-Z2-9]{10}$")


@patch("boletos.servicios.cliente_stripe")
class PruebasVistaComprar(DatosVenta):
    def url(self, *args, **kwargs):
        return reverse("comprar", args=[self.evento.pk])

    def preparar(self, cliente):
        crear = cliente.return_value.v1.checkout.sessions.create
        crear.return_value = SimpleNamespace(id="cs_test_1", url="https://checkout.stripe.com/c/1")
        return crear

    def test_anonimo_va_al_login(self, cliente):
        respuesta = self.client.post(self.url(), {"tipo_%d" % self.general.pk: 1})
        self.assertEqual(respuesta.status_code, 302)
        self.assertIn(reverse("account_login"), respuesta.url)
        self.assertFalse(Compra.objects.exists())

    def test_compra_con_tarjeta(self, cliente):
        crear = self.preparar(cliente)
        self.client.force_login(self.compradora)
        respuesta = self.client.post(self.url(), {
            f"tipo_{self.general.pk}": 2, f"tipo_{self.vip.pk}": 1, "metodo": "tarjeta",
            "precio": "1", "total": "1",  # el navegador no decide el monto
        })
        self.assertRedirects(respuesta, "https://checkout.stripe.com/c/1",
                             fetch_redirect_response=False)
        compra = Compra.objects.get()
        self.assertEqual(compra.total, Decimal("1400.00"))  # 2 × 250 de preventa + 900
        self.assertEqual(compra.stripe_sesion, "cs_test_1")
        params = crear.call_args.kwargs["params"]
        self.assertEqual(params["allowed_payment_method_types"], ["card"])
        montos = sorted((l["price_data"]["unit_amount"], l["quantity"]) for l in params["line_items"])
        self.assertEqual(montos, [(25000, 2), (90000, 1)])
        self.assertEqual(params["client_reference_id"], str(compra.pk))

    def test_compra_con_oxxo(self, cliente):
        crear = self.preparar(cliente)
        self.client.force_login(self.compradora)
        self.client.post(self.url(), {f"tipo_{self.general.pk}": 1, "metodo": "oxxo"})
        params = crear.call_args.kwargs["params"]
        self.assertEqual(params["allowed_payment_method_types"], ["oxxo"])
        self.assertEqual(params["payment_method_options"]["oxxo"]["expires_after_days"],
                         settings.DIAS_FICHA_OXXO)

    def test_errores_se_muestran_en_la_pagina(self, cliente):
        self.preparar(cliente)
        self.client.force_login(self.compradora)
        casos = {
            "Elige al menos un boleto": {f"tipo_{self.general.pk}": 0},
            "requiere subir tu credencial": {f"tipo_{self.estudiante.pk}": 1},
            "Solo quedan 3 boletos": {f"tipo_{self.vip.pk}": 4},
            "menor o igual a 6": {f"tipo_{self.general.pk}": 7},
        }
        for mensaje, datos in casos.items():
            with self.subTest(mensaje=mensaje):
                respuesta = self.client.post(self.url(), {"metodo": "tarjeta", **datos})
                self.assertContains(respuesta, mensaje, status_code=400)
        self.assertFalse(Compra.objects.exists())

    def test_credencial_invalida(self, cliente):
        self.preparar(cliente)
        self.client.force_login(self.compradora)
        casos = {
            "no es un PDF o una imagen": credencial("falsa.pdf", b"hola"),
            "en PDF, JPG o PNG": credencial("credencial.exe", PDF),
            "más de 2 MB": credencial("grande.pdf", PDF + b"0" * (2 * 1024 * 1024)),
        }
        for mensaje, archivo in casos.items():
            with self.subTest(mensaje=mensaje):
                respuesta = self.client.post(self.url(), {
                    f"tipo_{self.estudiante.pk}": 1, "metodo": "tarjeta", "credencial": archivo,
                })
                self.assertContains(respuesta, mensaje, status_code=400)
        imagen = imagen_de_prueba("credencial.jpg")
        self.client.post(self.url(), {
            f"tipo_{self.estudiante.pk}": 1, "metodo": "tarjeta", "credencial": imagen,
        })
        self.assertTrue(Compra.objects.get().credencial)

    def test_si_stripe_falla_se_liberan_los_lugares(self, cliente):
        cliente.return_value.v1.checkout.sessions.create.side_effect = stripe.APIConnectionError("x")
        self.client.force_login(self.compradora)
        respuesta = self.client.post(self.url(), {f"tipo_{self.vip.pk}": 3, "metodo": "tarjeta"})
        self.assertContains(respuesta, "No pudimos conectar", status_code=400)
        self.assertEqual(Compra.objects.get().estado, Compra.Estado.CANCELADA)
        self.assertEqual(tipos_con_disponibles(self.evento)[-1].disponibles, 3)

    def test_borrador_no_se_compra(self, cliente):
        self.poner_estado(self.evento, Evento.Estado.BORRADOR)
        self.client.force_login(self.compradora)
        respuesta = self.client.post(self.url(), {f"tipo_{self.general.pk}": 1, "metodo": "tarjeta"})
        self.assertEqual(respuesta.status_code, 404)


@patch("boletos.servicios.cliente_stripe")
class PruebasWebhook(DatosVenta):
    def setUp(self):
        self.compra = self.comprar(self.compradora, {self.general: 2})
        Compra.objects.filter(pk=self.compra.pk).update(stripe_sesion="cs_test_1")

    def enviar(self, cuerpo, firma=None):
        return self.client.post(
            reverse("webhook_stripe"), cuerpo, content_type="application/json",
            headers={"Stripe-Signature": firma or firmar(cuerpo)},
        )

    def estado(self):
        self.compra.refresh_from_db()
        return self.compra.estado

    def test_firma_falsa(self, cliente):
        cuerpo = cuerpo_evento("checkout.session.completed", "cs_test_1")
        self.assertEqual(self.enviar(cuerpo, firmar(cuerpo, "whsec_otro")).status_code, 400)
        self.assertEqual(self.estado(), Compra.Estado.APARTADA)
        self.assertFalse(EventoStripe.objects.exists())

    def test_pago_con_tarjeta_y_correo_con_codigos(self, cliente):
        respuesta = self.enviar(cuerpo_evento("checkout.session.completed", "cs_test_1"))
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(self.estado(), Compra.Estado.PAGADA)
        self.assertEqual(self.compra.stripe_pago, "pi_prueba")
        self.assertEqual(len(mail.outbox), 1)
        correo = mail.outbox[0]
        self.assertEqual(correo.to, ["compradora@ejemplo.mx"])
        self.assertIn("Congreso de Software", correo.subject)
        for codigo in self.compra.boletos.values_list("codigo", flat=True):
            self.assertIn(codigo, correo.body)
            self.assertIn(codigo, correo.alternatives[0][0])
        self.assertIn(str(self.compra.pk), correo.body)

    def test_evento_repetido_no_duplica_nada(self, cliente):
        cuerpo = cuerpo_evento("checkout.session.completed", "cs_test_1", id_evento="evt_1")
        self.enviar(cuerpo)
        self.enviar(cuerpo)
        self.assertEqual(self.estado(), Compra.Estado.PAGADA)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(EventoStripe.objects.count(), 1)
        # Otro evento distinto del mismo pago tampoco manda otro correo.
        self.enviar(cuerpo_evento("checkout.session.async_payment_succeeded", "cs_test_1"))
        self.assertEqual(len(mail.outbox), 1)

    def test_ficha_oxxo_pendiente_y_despues_pagada(self, cliente):
        vence = int((timezone.now() + timedelta(days=2)).timestamp())
        cliente.return_value.v1.payment_intents.retrieve.return_value = SimpleNamespace(
            next_action=SimpleNamespace(oxxo_display_details=SimpleNamespace(
                expires_after=vence, hosted_voucher_url="https://payments.stripe.com/oxxo/1",
            ))
        )
        self.enviar(cuerpo_evento("checkout.session.completed", "cs_test_1", "unpaid"))
        self.assertEqual(self.estado(), Compra.Estado.FICHA_OXXO)
        self.assertEqual(int(self.compra.apartado_hasta.timestamp()), vence)
        self.assertEqual(self.compra.url_ficha, "https://payments.stripe.com/oxxo/1")
        self.assertIn("ficha OXXO", mail.outbox[0].subject)
        # Mientras no vence la ficha, sus lugares siguen apartados aunque pasen los 10 minutos.
        self.assertTrue(self.compra.aparta_lugares(timezone.now() + timedelta(hours=5)))
        self.enviar(cuerpo_evento("checkout.session.async_payment_succeeded", "cs_test_1"))
        self.assertEqual(self.estado(), Compra.Estado.PAGADA)
        self.assertIn("Tus boletos", mail.outbox[1].subject)

    def test_ficha_vencida_sin_pagar(self, cliente):
        Compra.objects.filter(pk=self.compra.pk).update(estado=Compra.Estado.FICHA_OXXO)
        self.enviar(cuerpo_evento("checkout.session.async_payment_failed", "cs_test_1", "unpaid"))
        self.assertEqual(self.estado(), Compra.Estado.CANCELADA)

    def test_sesion_expirada_libera(self, cliente):
        self.enviar(cuerpo_evento("checkout.session.expired", "cs_test_1", "unpaid"))
        self.assertEqual(self.estado(), Compra.Estado.CANCELADA)

    def test_pago_tardio_con_lugar_se_respeta(self, cliente):
        self.vencer(self.compra)
        self.enviar(cuerpo_evento("checkout.session.completed", "cs_test_1"))
        self.assertEqual(self.estado(), Compra.Estado.PAGADA)
        cliente.return_value.v1.refunds.create.assert_not_called()

    def test_pago_tardio_sin_lugar_se_reembolsa(self, cliente):
        Compra.objects.filter(pk=self.compra.pk).delete()
        self.compra = self.comprar(self.compradora, {self.vip: 2})
        Compra.objects.filter(pk=self.compra.pk).update(stripe_sesion="cs_test_1")
        self.vencer(self.compra)
        self.comprar(self.otra, {self.vip: 3}, Compra.Estado.PAGADA)  # alguien ocupó el lugar
        self.enviar(cuerpo_evento("checkout.session.completed", "cs_test_1", pago="pi_tarde"))
        self.assertEqual(self.estado(), Compra.Estado.REEMBOLSADA)
        cliente.return_value.v1.refunds.create.assert_called_once_with(
            params={"payment_intent": "pi_tarde"}
        )
        self.assertIn("devolvimos", mail.outbox[0].subject)

    def test_si_el_reembolso_falla_stripe_reintenta(self, cliente):
        cliente.return_value.v1.refunds.create.side_effect = stripe.APIConnectionError("x")
        TipoBoleto.objects.filter(pk=self.general.pk).update(cupo=2)
        self.vencer(self.compra)
        self.comprar(self.otra, {self.general: 2}, Compra.Estado.PAGADA)
        cuerpo = cuerpo_evento("checkout.session.completed", "cs_test_1")
        with self.assertRaises(stripe.APIConnectionError):
            self.enviar(cuerpo)  # en producción es un 500: Stripe lo vuelve a mandar
        self.assertFalse(EventoStripe.objects.exists())

    def test_sesion_desconocida(self, cliente):
        respuesta = self.enviar(cuerpo_evento("checkout.session.completed", "cs_otra"))
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(self.estado(), Compra.Estado.APARTADA)


class PruebasMisCompras(DatosVenta):
    def setUp(self):
        self.compra = self.comprar(self.compradora, {self.general: 2})

    def test_solo_la_duena_ve_su_compra(self):
        url = self.compra.get_absolute_url()
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.otra)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.compradora)
        self.assertContains(self.client.get(url), "Apartamos tus lugares")

    def test_codigos_solo_al_pagar(self):
        self.client.force_login(self.compradora)
        codigo = self.compra.boletos.first().codigo
        self.assertNotContains(self.client.get(self.compra.get_absolute_url()), codigo)
        Compra.objects.filter(pk=self.compra.pk).update(estado=Compra.Estado.PAGADA)
        self.assertContains(self.client.get(self.compra.get_absolute_url()), codigo)

    def test_tarjeta_rechazada(self):
        self.client.force_login(self.compradora)
        respuesta = self.client.get(self.compra.get_absolute_url() + "?pago=cancelado")
        self.assertContains(respuesta, "Si tu tarjeta fue rechazada")

    def test_apartado_vencido_se_ve_vencido(self):
        self.vencer(self.compra)
        self.client.force_login(self.compradora)
        self.assertContains(self.client.get(self.compra.get_absolute_url()), "El apartado venció")

    @patch("boletos.views.cliente_stripe")
    def test_cancelar(self, cliente):
        url = reverse("cancelar_compra", args=[self.compra.pk])
        self.client.force_login(self.otra)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.client.force_login(self.compradora)
        self.client.post(url)
        self.compra.refresh_from_db()
        self.assertEqual(self.compra.estado, Compra.Estado.CANCELADA)
        pagada = self.comprar(self.compradora, {self.vip: 1}, Compra.Estado.PAGADA)
        respuesta = self.client.post(reverse("cancelar_compra", args=[pagada.pk]), follow=True)
        self.assertContains(respuesta, "ya no se puede cancelar")

    def test_lista_sin_n_mas_1(self):
        for _ in range(4):
            self.comprar(self.compradora, {self.general: 1}, Compra.Estado.CANCELADA)
        self.client.force_login(self.compradora)
        # sesión, usuario, 2 de permisos del menú, conteo para paginar y la lista:
        # las mismas 6 aunque haya muchas compras.
        with self.assertNumQueries(6):
            respuesta = self.client.get(reverse("mis_compras"))
        self.assertEqual(len(respuesta.context["compras"]), 5)


class PruebasVentasOrganizacion(DatosVenta):
    def setUp(self):
        self.compra = self.comprar(
            self.compradora, {self.estudiante: 1}, credencial=credencial()
        )
        sede = Sede.objects.create(organizacion=self.rock, nombre="S", direccion="D", ciudad="C")
        rock = Evento.objects.create(
            organizacion=self.rock, sede=sede, titulo="Concierto ajeno", responsable=self.ajeno,
            inicio=self.ahora + timedelta(days=2), fin=self.ahora + timedelta(days=2, hours=1),
            estado=Evento.Estado.PUBLICADO,
        )
        tipo = TipoBoleto.objects.create(evento=rock, nombre="G", cupo=5, precio=10)
        apartar(self.otra, rock, {tipo.pk: 1}, "tarjeta")

    def test_roles(self):
        ventas, archivo = self.url("ventas"), self.url("credencial", self.compra.pk)
        casos = [(None, 302), (self.lector, 404), (self.ajeno, 404), (self.acceso, 403),
                 (self.organizador, 200), (self.duena, 200)]
        for usuario, esperado in casos:
            with self.subTest(usuario=usuario):
                self.client.logout()
                if usuario:
                    self.client.force_login(usuario)
                self.assertEqual(self.client.get(ventas).status_code, esperado)
                self.assertEqual(self.client.get(archivo).status_code, esperado)

    def test_solo_ventas_de_la_organizacion(self):
        self.client.force_login(self.duena)
        respuesta = self.client.get(self.url("ventas"))
        self.assertContains(respuesta, "compradora@ejemplo.mx")
        self.assertNotContains(respuesta, "Concierto ajeno")
        self.assertNotContains(respuesta, "otra@ejemplo.mx")

    def test_credencial_de_otra_organizacion_responde_404(self):
        ajena = Compra.objects.get(usuario=self.otra)
        self.client.force_login(self.duena)
        self.assertEqual(self.client.get(self.url("credencial", ajena.pk)).status_code, 404)

    def test_la_credencial_no_esta_en_media(self):
        self.assertFalse(Path(settings.MEDIA_ROOT, self.compra.credencial.name).exists())
        self.client.force_login(self.organizador)
        respuesta = self.client.get(self.url("credencial", self.compra.pk))
        self.assertEqual(b"".join(respuesta.streaming_content), PDF)

    def test_filtros(self):
        self.client.force_login(self.duena)
        respuesta = self.client.get(self.url("ventas"), {"estado": "pagada"})
        self.assertNotContains(respuesta, "compradora@ejemplo.mx")
        respuesta = self.client.get(self.url("ventas"), {"evento": "no-es-uuid"})
        self.assertNotContains(respuesta, "compradora@ejemplo.mx")


@override_settings(ARCHIVOS_PRIVADOS=PRIVADO)
class PruebasConcurrencia(TransactionTestCase):
    """Dos compras al mismo tiempo por el último lugar: solo una debe ganar."""

    def test_el_ultimo_lugar_no_se_vende_dos_veces(self):
        duena = crear_usuario("duena")
        foro = crear_organizacion("Foro", "foro", duena)
        sede = Sede.objects.create(organizacion=foro, nombre="S", direccion="D", ciudad="C")
        ahora = timezone.now()
        evento = Evento.objects.create(
            organizacion=foro, sede=sede, titulo="E", responsable=duena,
            inicio=ahora + timedelta(days=1), fin=ahora + timedelta(days=1, hours=1),
            estado=Evento.Estado.PUBLICADO,
        )
        tipo = TipoBoleto.objects.create(evento=evento, nombre="VIP", cupo=1, precio=100)
        compradores = [crear_usuario(f"persona{i}") for i in range(4)]
        salida = threading.Barrier(len(compradores))
        resultados = []

        def intentar(usuario):
            try:
                salida.wait()
                apartar(usuario, evento, {tipo.pk: 1}, "tarjeta")
                resultados.append("ok")
            except CompraRechazada:
                resultados.append("rechazada")
            finally:
                connection.close()

        hilos = [threading.Thread(target=intentar, args=[u]) for u in compradores]
        for hilo in hilos:
            hilo.start()
        for hilo in hilos:
            hilo.join()
        self.assertEqual(sorted(resultados), ["ok", "rechazada", "rechazada", "rechazada"])
        self.assertEqual(Boleto.objects.count(), 1)
