# boletos/tests_descuentos.py
"""Módulo +2: códigos de descuento."""
import threading
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.core import mail
from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from eventos.models import Evento, Sede, TipoBoleto
from organizaciones.tests import crear_organizacion, crear_usuario

from .models import CodigoDescuento, Compra
from .servicios import CompraRechazada, apartar, usos_del_codigo
from .tests import PRIVADO, DatosVenta, cuerpo_evento, firmar


class DatosDescuento(DatosVenta):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.codigo = cls.nuevo_codigo("UNI-20", valor=20, usos_maximos=2, tipos=[cls.general])

    @classmethod
    def nuevo_codigo(cls, texto, tipos, organizacion=None, **datos):
        ahora = timezone.now()
        datos = {
            "tipo": CodigoDescuento.Tipo.PORCENTAJE, "valor": 10, "usos_maximos": 10,
            "valido_desde": ahora - timedelta(days=1), "valido_hasta": ahora + timedelta(days=1),
            **datos,
        }
        codigo = CodigoDescuento.objects.create(
            organizacion=organizacion or cls.foro, codigo=texto, **datos
        )
        codigo.tipos.set(tipos)
        return codigo

    def comprar_con(self, usuario, cantidades, codigo="UNI-20", **extra):
        return self.comprar(usuario, cantidades, codigo=codigo, **extra)


class PruebasAplicarCodigo(DatosDescuento):
    def test_porcentaje_solo_a_los_tipos_que_aplica(self):
        compra = self.comprar_con(self.compradora, {self.general: 2, self.vip: 1}, "uni-20 ")
        # General en preventa: 250 − 20 % = 200 (dos boletos); VIP sin descuento: 900
        self.assertEqual(compra.total, Decimal("1300.00"))
        self.assertEqual(compra.descuento, Decimal("100.00"))
        self.assertEqual(compra.codigo_descuento, self.codigo)
        precios = sorted(compra.boletos.values_list("tipo__nombre", "precio", "descuento"))
        self.assertEqual(precios, [
            ("General", Decimal("200.00"), Decimal("50.00")),
            ("General", Decimal("200.00"), Decimal("50.00")),
            ("VIP", Decimal("900.00"), Decimal("0.00")),
        ])

    def test_porcentaje_redondea_a_centavos(self):
        self.nuevo_codigo("RARO", valor=Decimal("33.33"), tipos=[self.vip])
        compra = self.comprar_con(self.compradora, {self.vip: 1}, "RARO")
        self.assertEqual(compra.descuento, Decimal("299.97"))  # 900 × 33.33 %

    def test_monto_fijo_por_boleto_sin_pasar_del_precio(self):
        self.nuevo_codigo("MENOS100", tipo="monto", valor=100, tipos=[self.general, self.vip])
        compra = self.comprar_con(self.compradora, {self.general: 2, self.vip: 1}, "MENOS100")
        self.assertEqual(compra.descuento, Decimal("300.00"))
        self.nuevo_codigo("MENOS1000", tipo="monto", valor=1000, tipos=[self.vip])
        compra = self.comprar_con(self.otra, {self.vip: 1}, "MENOS1000")
        self.assertEqual((compra.total, compra.descuento), (Decimal("0.00"), Decimal("900.00")))

    def test_codigo_rechazado_con_su_motivo(self):
        ahora = timezone.now()
        self.nuevo_codigo("FUTURO", tipos=[self.general], valido_desde=ahora + timedelta(hours=1),
                          valido_hasta=ahora + timedelta(days=1))
        self.nuevo_codigo("VIEJO", tipos=[self.general], valido_desde=ahora - timedelta(days=2),
                          valido_hasta=ahora - timedelta(seconds=1))
        self.nuevo_codigo("APAGADO", tipos=[self.general], activo=False)
        self.nuevo_codigo("SOLOVIP", tipos=[self.vip])
        self.nuevo_codigo("AJENO", tipos=[], organizacion=self.rock)
        casos = {
            "FUTURO": "se puede usar a partir del",
            "VIEJO": "venció",
            "APAGADO": "ya no está activo",
            "SOLOVIP": "no aplica a los boletos que elegiste",
            "AJENO": "no existe para este evento",
            "NOEXISTE": "no existe para este evento",
        }
        for texto, motivo in casos.items():
            with self.subTest(codigo=texto), self.assertRaisesMessage(CompraRechazada, motivo):
                self.comprar_con(self.compradora, {self.general: 1}, texto)
        self.assertFalse(Compra.objects.exists())

    def test_limites_exactos_de_la_vigencia(self):
        desde, hasta = self.codigo.valido_desde, self.codigo.valido_hasta
        apartar(self.compradora, self.evento, {self.general.pk: 1}, "tarjeta",
                codigo="UNI-20", momento=desde)  # justo al empezar sí vale
        with self.assertRaisesMessage(CompraRechazada, "venció"):
            apartar(self.otra, self.evento, {self.general.pk: 1}, "tarjeta",
                    codigo="UNI-20", momento=hasta)  # justo al terminar ya no

    def test_usos_maximos(self):
        self.comprar_con(self.compradora, {self.general: 1}, estado=Compra.Estado.PAGADA)
        self.comprar_con(self.otra, {self.general: 1})
        with self.assertRaisesMessage(CompraRechazada, "ya se usó el máximo de veces"):
            self.comprar_con(self.lector, {self.general: 1})
        self.assertEqual(usos_del_codigo(self.codigo), 2)

    def test_apartado_vencido_o_cancelado_libera_el_uso(self):
        vieja = self.comprar_con(self.compradora, {self.general: 1})
        self.comprar_con(self.otra, {self.general: 1}, estado=Compra.Estado.CANCELADA)
        self.comprar_con(self.lector, {self.general: 1})
        with self.assertRaises(CompraRechazada):
            self.comprar_con(self.acceso, {self.general: 1})
        self.vencer(vieja)
        self.comprar_con(self.acceso, {self.general: 1})

    def test_oxxo_tiene_minimo_de_10_pesos(self):
        self.nuevo_codigo("CASI", tipo="monto", valor=Decimal("895"), tipos=[self.vip])
        with self.assertRaisesMessage(CompraRechazada, "pago mínimo"):
            self.comprar_con(self.compradora, {self.vip: 1}, "CASI", metodo="oxxo")

    def test_restricciones_de_la_base_de_datos(self):
        ahora = timezone.now()
        base = {"organizacion": self.foro, "valido_desde": ahora,
                "valido_hasta": ahora + timedelta(days=1), "usos_maximos": 1, "valor": 10}
        casos = [
            {"codigo": "UNI-20"},  # repetido en la organización
            {"codigo": "A", "valor": 0},
            {"codigo": "B", "tipo": "porcentaje", "valor": 101},
            {"codigo": "C", "valido_hasta": ahora},
            {"codigo": "D", "usos_maximos": 0},
        ]
        for datos in casos:
            with self.subTest(datos=datos), self.assertRaises(IntegrityError):
                with transaction.atomic():
                    CodigoDescuento.objects.create(**{**base, **datos})
        # El mismo texto en otra organización sí se puede.
        CodigoDescuento.objects.create(**{**base, "codigo": "UNI-20", "organizacion": self.rock})


@patch("boletos.servicios.cliente_stripe")
class PruebasCompraConCodigo(DatosDescuento):
    def test_stripe_cobra_el_precio_con_descuento(self, cliente):
        crear = cliente.return_value.v1.checkout.sessions.create
        crear.return_value = SimpleNamespace(id="cs_1", url="https://checkout.stripe.com/c/1")
        self.client.force_login(self.compradora)
        self.client.post(reverse("comprar", args=[self.evento.pk]), {
            f"tipo_{self.general.pk}": 1, f"tipo_{self.vip.pk}": 1, "metodo": "tarjeta",
            "codigo": "uni-20",
        })
        lineas = crear.call_args.kwargs["params"]["line_items"]
        montos = sorted((l["price_data"]["unit_amount"], l["price_data"]["product_data"]["name"])
                        for l in lineas)
        self.assertEqual(montos[0][0], 20000)
        self.assertIn("código UNI-20", montos[0][1])
        self.assertEqual(montos[1][0], 90000)

    def test_codigo_invalido_se_muestra_en_la_pagina(self, cliente):
        self.client.force_login(self.compradora)
        respuesta = self.client.post(reverse("comprar", args=[self.evento.pk]), {
            f"tipo_{self.vip.pk}": 1, "metodo": "tarjeta", "codigo": "UNI-20",
        })
        self.assertContains(respuesta, "no aplica a los boletos que elegiste", status_code=400)
        self.assertContains(respuesta, 'value="UNI-20"', status_code=400)

    def test_compra_de_cero_pesos_no_pasa_por_stripe(self, cliente):
        self.nuevo_codigo("CORTESIA", valor=100, tipos=[self.vip])
        self.client.force_login(self.compradora)
        respuesta = self.client.post(reverse("comprar", args=[self.evento.pk]), {
            f"tipo_{self.vip.pk}": 2, "metodo": "tarjeta", "codigo": "cortesia",
        }, follow=True)
        compra = Compra.objects.get()
        self.assertEqual((compra.estado, compra.total), (Compra.Estado.PAGADA, Decimal("0.00")))
        self.assertContains(respuesta, "Tu código cubrió todo")
        self.assertContains(respuesta, compra.boletos.first().codigo)
        cliente.return_value.v1.checkout.sessions.create.assert_not_called()
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("te ahorró $1800.00", mail.outbox[0].body)

    @override_settings(STRIPE_WEBHOOK_SECRET="whsec_prueba")
    def test_pago_tardio_con_codigo_agotado_se_reembolsa(self, cliente):
        tarde = self.comprar_con(self.compradora, {self.general: 1})
        Compra.objects.filter(pk=tarde.pk).update(stripe_sesion="cs_tarde")
        self.vencer(tarde)
        self.comprar_con(self.otra, {self.general: 1}, estado=Compra.Estado.PAGADA)
        self.comprar_con(self.lector, {self.general: 1}, estado=Compra.Estado.PAGADA)
        cuerpo = cuerpo_evento("checkout.session.completed", "cs_tarde")
        self.client.post(reverse("webhook_stripe"), cuerpo, content_type="application/json",
                         headers={"Stripe-Signature": firmar(cuerpo)})
        tarde.refresh_from_db()
        self.assertEqual(tarde.estado, Compra.Estado.REEMBOLSADA)
        cliente.return_value.v1.refunds.create.assert_called_once()


class PruebasPaginasDeDescuentos(DatosDescuento):
    def datos(self, **cambios):
        ahora = timezone.localtime()
        return {
            "codigo": "verano-26", "tipo": "porcentaje", "valor": "15",
            "valido_desde": ahora.strftime("%Y-%m-%dT%H:%M"),
            "valido_hasta": (ahora + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M"),
            "usos_maximos": 5, "tipos": [self.general.pk], "activo": "on", **cambios,
        }

    def test_roles(self):
        urls = [self.url("descuentos"), self.url("nuevo_descuento"),
                self.url("editar_descuento", self.codigo.pk)]
        casos = [(None, 302), (self.lector, 404), (self.ajeno, 404), (self.acceso, 403),
                 (self.organizador, 200), (self.duena, 200)]
        for usuario, esperado in casos:
            self.client.logout()
            if usuario:
                self.client.force_login(usuario)
            for url in urls:
                with self.subTest(usuario=usuario, url=url):
                    self.assertEqual(self.client.get(url).status_code, esperado)

    def test_codigo_de_otra_organizacion_responde_404(self):
        ajeno = self.nuevo_codigo("AJENO", tipos=[], organizacion=self.rock)
        self.client.force_login(self.duena)
        self.assertEqual(self.client.get(self.url("editar_descuento", ajeno.pk)).status_code, 404)
        self.assertNotContains(self.client.get(self.url("descuentos")), "AJENO")

    def test_crear_codigo(self):
        self.client.force_login(self.organizador)
        respuesta = self.client.post(self.url("nuevo_descuento"), self.datos())
        self.assertRedirects(respuesta, self.url("descuentos"))
        codigo = CodigoDescuento.objects.get(codigo="VERANO-26")  # se guarda en mayúsculas
        self.assertEqual(list(codigo.tipos.all()), [self.general])
        self.assertContains(self.client.get(self.url("descuentos")), "15% de descuento")

    def test_formulario_invalido(self):
        self.client.force_login(self.organizador)
        tipo_ajeno = TipoBoleto.objects.create(evento=self.evento_rock, nombre="G", cupo=5, precio=9)
        casos = {
            "no puede pasar de 100": {"valor": "120"},
            "mayor que cero": {"valor": "0"},
            "terminar después de empezar": {"valido_hasta": self.datos()["valido_desde"]},
            "Ya tienes un código igual": {"codigo": "uni-20"},
            "sin espacios": {"codigo": "con espacio"},
            "no es una de las opciones": {"tipos": [tipo_ajeno.pk]},
            "Este campo es obligatorio": {"tipos": []},
        }
        for mensaje, cambios in casos.items():
            with self.subTest(mensaje=mensaje):
                respuesta = self.client.post(self.url("nuevo_descuento"), self.datos(**cambios))
                self.assertContains(respuesta, mensaje)
        self.assertEqual(CodigoDescuento.objects.count(), 1)

    def test_no_bajar_usos_por_debajo_de_los_ya_usados(self):
        self.comprar_con(self.compradora, {self.general: 1}, estado=Compra.Estado.PAGADA)
        self.comprar_con(self.otra, {self.general: 1})
        self.client.force_login(self.organizador)
        respuesta = self.client.post(self.url("editar_descuento", self.codigo.pk),
                                     self.datos(codigo="UNI-20", usos_maximos=1))
        self.assertContains(respuesta, "Ya se usó 2 veces")
        respuesta = self.client.get(self.url("descuentos"))
        self.assertContains(respuesta, "Usos: 2 de 2")
        self.assertContains(respuesta, "Agotado")

    def test_lista_sin_n_mas_1(self):
        for numero in range(5):
            self.nuevo_codigo(f"COD{numero}", tipos=[self.general, self.vip])
        self.client.force_login(self.duena)
        with self.assertNumQueries(9):
            # sesión, usuario, organización, membresía, 2 de permisos del menú,
            # los códigos con sus usos, sus tipos y los eventos: no crece con más códigos.
            self.client.get(self.url("descuentos"))


@override_settings(ARCHIVOS_PRIVADOS=PRIVADO)
class PruebasConcurrenciaDescuento(TransactionTestCase):
    """Cuatro pagos al mismo tiempo por el último uso del código: solo uno lo obtiene."""

    def test_el_ultimo_uso_no_se_da_dos_veces(self):
        duena = crear_usuario("duena")
        foro = crear_organizacion("Foro", "foro", duena)
        sede = Sede.objects.create(organizacion=foro, nombre="S", direccion="D", ciudad="C")
        ahora = timezone.now()
        evento = Evento.objects.create(
            organizacion=foro, sede=sede, titulo="E", responsable=duena,
            inicio=ahora + timedelta(days=1), fin=ahora + timedelta(days=1, hours=1),
            estado=Evento.Estado.PUBLICADO,
        )
        tipo = TipoBoleto.objects.create(evento=evento, nombre="General", cupo=100, precio=100)
        codigo = CodigoDescuento.objects.create(
            organizacion=foro, codigo="ULTIMO", valor=50, usos_maximos=1,
            valido_desde=ahora - timedelta(hours=1), valido_hasta=ahora + timedelta(hours=1),
        )
        codigo.tipos.set([tipo])
        compradores = [crear_usuario(f"persona{i}") for i in range(4)]
        salida = threading.Barrier(len(compradores))
        resultados = []

        def intentar(usuario):
            try:
                salida.wait()
                apartar(usuario, evento, {tipo.pk: 1}, "tarjeta", codigo="ULTIMO")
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
        self.assertEqual(Compra.objects.filter(codigo_descuento=codigo).count(), 1)
