# boletos/tests_asientos.py
"""Módulo +3: asientos numerados por zona y transferencias con historial."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.core import mail
from django.db import IntegrityError
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from accesos.servicios import registrar_acceso
from eventos.models import Asiento, Evento, generar_asientos

from .models import Boleto, Compra, Transferencia
from .servicios import CompraRechazada, TransferenciaRechazada, apartar, transferir
from .tests import DatosVenta, cuerpo_evento, firmar


class DatosAsientos(DatosVenta):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        generar_asientos(cls.vip, filas=2, por_fila=3)  # A1–A3, B1–B3
        cls.vip.refresh_from_db()

    def asiento(self, nombre):
        return Asiento.objects.get(tipo=self.vip, fila=nombre[0], numero=int(nombre[1:]))

    def con_asientos(self, usuario, *nombres, estado=None, **extra):
        compra = apartar(usuario, self.evento, extra.pop("cantidades", {}), "tarjeta",
                         asientos=[self.asiento(n).pk for n in nombres], **extra)
        if estado:
            Compra.objects.filter(pk=compra.pk).update(estado=estado)
            compra.refresh_from_db()
        return compra


class PruebasAsientos(DatosAsientos):
    def test_generar_ajusta_el_cupo(self):
        self.assertEqual(self.vip.cupo, 6)
        self.assertEqual([str(a) for a in self.vip.asientos.all()],
                         ["A1", "A2", "A3", "B1", "B2", "B3"])

    def test_elegir_asientos(self):
        compra = self.con_asientos(self.compradora, "A2", "B1",
                                   cantidades={self.general.pk: 1})
        self.assertEqual(sorted(str(b.asiento) for b in compra.boletos.filter(tipo=self.vip)),
                         ["A2", "B1"])
        self.assertEqual(compra.boletos.count(), 3)

    def test_asiento_ocupado_no_se_vende_dos_veces(self):
        self.con_asientos(self.otra, "A1")
        with self.assertRaisesMessage(CompraRechazada, "Ya está ocupado: A1"):
            self.con_asientos(self.compradora, "A1", "A2")
        self.con_asientos(self.compradora, "A2")

    def test_apartado_vencido_libera_el_asiento(self):
        vieja = self.con_asientos(self.otra, "A1")
        self.vencer(vieja)
        self.con_asientos(self.compradora, "A1")

    def test_zona_numerada_no_acepta_cantidad(self):
        with self.assertRaisesMessage(CompraRechazada, "elige tus asientos en la tabla"):
            self.comprar(self.compradora, {self.vip: 1})

    def test_asiento_de_otro_evento(self):
        from eventos.models import TipoBoleto

        tipo = TipoBoleto.objects.create(evento=self.evento_rock, nombre="Zona", cupo=1, precio=5)
        generar_asientos(tipo, 1, 1)
        with self.assertRaisesMessage(CompraRechazada, "no es de este evento"):
            apartar(self.compradora, self.evento, {}, "tarjeta",
                    asientos=[tipo.asientos.get().pk])

    def test_al_pagar_la_base_de_datos_protege_el_asiento(self):
        with patch("boletos.servicios.cliente_stripe"):
            compra = self.con_asientos(self.compradora, "B3")
            Compra.objects.filter(pk=compra.pk).update(stripe_sesion="cs_1")
            cuerpo = cuerpo_evento("checkout.session.completed", "cs_1")
            with override_settings(STRIPE_WEBHOOK_SECRET="whsec_prueba"):
                self.client.post(reverse("webhook_stripe"), cuerpo,
                                 content_type="application/json",
                                 headers={"Stripe-Signature": firmar(cuerpo)})
        boleto = compra.boletos.get()
        self.assertTrue(boleto.asiento_vendido)
        self.assertIn("asiento B3", mail.outbox[0].body)
        otra = self.con_asientos(self.otra, "A1")
        with self.assertRaises(IntegrityError):
            otra.boletos.update(asiento=boleto.asiento, asiento_vendido=True)

    @patch("boletos.servicios.cliente_stripe")
    def test_pago_tardio_con_asiento_tomado_se_reembolsa(self, cliente):
        tarde = self.con_asientos(self.compradora, "A3")
        Compra.objects.filter(pk=tarde.pk).update(stripe_sesion="cs_tarde")
        self.vencer(tarde)
        self.con_asientos(self.otra, "A3", estado=Compra.Estado.PAGADA)
        cuerpo = cuerpo_evento("checkout.session.completed", "cs_tarde")
        self.client.post(reverse("webhook_stripe"), cuerpo, content_type="application/json",
                         headers={"Stripe-Signature": firmar(cuerpo)})
        tarde.refresh_from_db()
        self.assertEqual(tarde.estado, Compra.Estado.REEMBOLSADA)


@patch("boletos.servicios.cliente_stripe")
class PruebasTablaDeAsientos(DatosAsientos):
    def test_la_tabla_marca_los_ocupados(self, cliente):
        self.con_asientos(self.otra, "A1")
        respuesta = self.client.get(self.evento.get_absolute_url())
        self.assertContains(respuesta, 'title="Asiento A1 ocupado"')
        self.assertContains(respuesta, f'value="{self.asiento("A2").pk}"')
        self.assertNotContains(respuesta, f'value="{self.asiento("A1").pk}"')
        self.assertNotContains(respuesta, f'name="tipo_{self.vip.pk}"')

    def test_comprar_desde_la_tabla(self, cliente):
        cliente.return_value.v1.checkout.sessions.create.return_value = SimpleNamespace(
            id="cs_1", url="https://checkout.stripe.com/c/1")
        self.client.force_login(self.compradora)
        self.client.post(reverse("comprar", args=[self.evento.pk]), {
            "asientos": [self.asiento("B1").pk, self.asiento("B2").pk], "metodo": "tarjeta",
        })
        compra = Compra.objects.get()
        self.assertEqual(sorted(str(b.asiento) for b in compra.boletos.all()), ["B1", "B2"])

    def test_asiento_que_se_ocupo_mientras_elegia(self, cliente):
        self.client.force_login(self.compradora)
        self.con_asientos(self.otra, "B1")
        respuesta = self.client.post(reverse("comprar", args=[self.evento.pk]), {
            "asientos": [self.asiento("B1").pk, self.asiento("B2").pk], "metodo": "tarjeta",
        })
        self.assertContains(respuesta, "ya no está disponible", status_code=400)
        self.assertContains(respuesta, "checked", status_code=400)  # B2 sigue marcado
        self.assertEqual(Compra.objects.count(), 1)

    def test_pagina_de_asientos_del_organizador(self, cliente):
        Evento.objects.filter(pk=self.evento.pk).update(estado=Evento.Estado.BORRADOR)
        url = self.url("asientos", self.evento.pk, self.general.pk)
        self.client.force_login(self.acceso)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.ajeno)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.organizador)
        respuesta = self.client.post(url, {"filas": 3, "por_fila": 4}, follow=True)
        self.assertContains(respuesta, "ahora tiene 12 asientos numerados")
        self.general.refresh_from_db()
        self.assertEqual(self.general.cupo, 12)
        Evento.objects.filter(pk=self.evento.pk).update(estado=Evento.Estado.PUBLICADO)
        respuesta = self.client.post(url, {"filas": 1, "por_fila": 1}, follow=True)
        self.assertContains(respuesta, "ya no se puede modificar")
        self.assertEqual(self.general.asientos.count(), 12)

    def test_el_cupo_de_una_zona_numerada_no_se_desajusta(self, cliente):
        self.client.force_login(self.organizador)
        respuesta = self.client.post(self.url("editar_tipo", self.evento.pk, self.vip.pk),
                                     {"nombre": "VIP", "cupo": 10, "precio": "900"})
        self.assertContains(respuesta, "el cupo debe ser 6")


class PruebasTransferencias(DatosAsientos):
    def setUp(self):
        self.compra = self.con_asientos(self.compradora, "A1", estado=Compra.Estado.PAGADA)
        self.boleto = self.compra.boletos.get()

    def test_transferir_cambia_titular_codigo_e_historial(self):
        viejo = self.boleto.codigo
        with self.captureOnCommitCallbacks(execute=True):
            transferir(self.boleto, self.compradora, "OTRA@ejemplo.mx")
        self.boleto.refresh_from_db()
        self.assertEqual(self.boleto.titular, self.otra)
        self.assertNotEqual(self.boleto.codigo, viejo)
        historial = Transferencia.objects.get()
        self.assertEqual((historial.de, historial.a, historial.codigo_anterior),
                         (self.compradora, self.otra, viejo))
        self.assertEqual(mail.outbox[0].to, ["otra@ejemplo.mx"])
        self.assertIn(self.boleto.codigo, mail.outbox[0].body)
        self.assertNotIn(viejo, mail.outbox[0].body)

    def test_cadena_de_transferencias(self):
        transferir(self.boleto, self.compradora, "otra@ejemplo.mx")
        transferir(self.boleto, self.otra, "lector@ejemplo.mx")
        self.assertEqual(
            [(t.de.username, t.a.username) for t in self.boleto.transferencias.all()],
            [("compradora", "otra"), ("otra", "lector")],
        )
        with self.assertRaisesMessage(TransferenciaRechazada, "ya no es tuyo"):
            transferir(self.boleto, self.compradora, "ajeno@ejemplo.mx")

    def test_reglas(self):
        casos = {
            "No hay ninguna cuenta": "nadie@ejemplo.mx",
            "a ti misma": "compradora@ejemplo.mx",
        }
        for motivo, correo in casos.items():
            with self.subTest(motivo=motivo), self.assertRaisesMessage(
                TransferenciaRechazada, motivo
            ):
                transferir(self.boleto, self.compradora, correo)

    def test_maximo_seis_para_quien_recibe(self):
        self.comprar(self.otra, {self.general: 6}, Compra.Estado.PAGADA)
        with self.assertRaisesMessage(TransferenciaRechazada, "ya tiene 6 boletos"):
            transferir(self.boleto, self.compradora, "otra@ejemplo.mx")

    def test_no_se_transfiere_sin_pagar_usado_o_terminado(self):
        apartada = self.con_asientos(self.compradora, "B1").boletos.get()
        with self.assertRaisesMessage(TransferenciaRechazada, "Solo se transfieren boletos pagados"):
            transferir(apartada, self.compradora, "otra@ejemplo.mx")
        ahora = timezone.now()
        Evento.objects.filter(pk=self.evento.pk).update(
            estado=Evento.Estado.ACCESO_ABIERTO, inicio=ahora - timedelta(hours=1),
            fin=ahora + timedelta(hours=2),
        )
        self.evento.refresh_from_db()
        registrar_acceso(self.evento, self.boleto.codigo, self.acceso)
        with self.assertRaisesMessage(TransferenciaRechazada, "ya se usó para entrar"):
            transferir(self.boleto, self.compradora, "otra@ejemplo.mx")
        segundo = self.comprar(self.compradora, {self.general: 1}, Compra.Estado.PAGADA)
        Evento.objects.filter(pk=self.evento.pk).update(estado=Evento.Estado.CANCELADO)
        with self.assertRaisesMessage(TransferenciaRechazada, "El evento está cancelado"):
            transferir(segundo.boletos.get(), self.compradora, "otra@ejemplo.mx")


class PruebasPaginasDeTransferencia(DatosAsientos):
    def setUp(self):
        self.compra = self.con_asientos(self.compradora, "A2", estado=Compra.Estado.PAGADA)
        self.boleto = self.compra.boletos.get()
        self.url_transferir = reverse("transferir", args=[self.boleto.pk])

    def test_solo_el_titular(self):
        self.assertEqual(self.client.get(self.url_transferir).status_code, 302)
        self.client.force_login(self.otra)
        self.assertEqual(self.client.get(self.url_transferir).status_code, 404)
        self.assertEqual(
            self.client.post(self.url_transferir, {"correo": "otra@ejemplo.mx"}).status_code, 404
        )
        self.client.force_login(self.compradora)
        self.assertContains(self.client.get(self.url_transferir), "Asiento A2")

    def test_transferir_desde_la_pagina(self):
        self.client.force_login(self.compradora)
        respuesta = self.client.post(self.url_transferir, {"correo": "otra@ejemplo.mx"},
                                     follow=True)
        self.assertContains(respuesta, "Transferiste tu boleto a otra@ejemplo.mx")
        self.assertNotContains(respuesta, "Asiento <strong>A2</strong>")  # ya no está en mis boletos
        self.boleto.refresh_from_db()
        compra = self.client.get(self.compra.get_absolute_url())
        self.assertContains(compra, "Transferido a otra@ejemplo.mx")
        self.assertNotContains(compra, self.boleto.codigo)
        self.client.force_login(self.otra)
        respuesta = self.client.get(reverse("mis_boletos"))
        self.assertContains(respuesta, self.boleto.codigo)
        self.assertContains(respuesta, "compradora@ejemplo.mx → otra@ejemplo.mx")

    def test_error_en_el_formulario(self):
        self.client.force_login(self.compradora)
        respuesta = self.client.post(self.url_transferir, {"correo": "nadie@ejemplo.mx"})
        self.assertContains(respuesta, "Pídele que se registre primero")

    def test_mis_boletos_sin_n_mas_1(self):
        for _ in range(3):
            compra = self.comprar(self.otra, {self.general: 1}, Compra.Estado.PAGADA)
            transferir(compra.boletos.get(), self.otra, "compradora@ejemplo.mx")
        self.client.force_login(self.compradora)
        with self.assertNumQueries(7):
            # sesión, usuario, conteo para paginar, 2 de permisos del menú,
            # los boletos con su evento y asiento, y sus transferencias
            respuesta = self.client.get(reverse("mis_boletos"))
        self.assertEqual(len(respuesta.context["boletos"]), 4)
