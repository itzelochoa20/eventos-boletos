# accesos/tests.py
import threading
from datetime import timedelta

from django.db import IntegrityError, connection
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from boletos.models import Boleto, Compra
from boletos.servicios import apartar, transferir
from boletos.tests import PRIVADO, DatosVenta
from eventos.models import Evento, Sede, TipoBoleto
from organizaciones.tests import crear_organizacion, crear_usuario

from .models import RegistroAcceso
from .servicios import registrar_acceso

R = RegistroAcceso.Resultado


class DatosAcceso(DatosVenta):
    def setUp(self):
        # El evento es hoy y su acceso está abierto.
        ahora = timezone.now()
        Evento.objects.filter(pk=self.evento.pk).update(
            estado=Evento.Estado.ACCESO_ABIERTO,
            inicio=ahora - timedelta(hours=1), fin=ahora + timedelta(hours=3),
        )
        self.evento.refresh_from_db()
        self.compra = self.comprar(self.compradora, {self.general: 2}, Compra.Estado.PAGADA)
        self.boleto = self.compra.boletos.first()

    def leer(self, codigo, usuario=None, **extra):
        return registrar_acceso(self.evento, codigo, usuario or self.acceso, **extra)


class PruebasReglasDeAcceso(DatosAcceso):
    def test_entra_una_sola_vez(self):
        primero = self.leer(self.boleto.codigo)
        self.assertEqual(primero.resultado, R.ACEPTADO)
        self.assertIn("compradora@ejemplo.mx", primero.motivo)
        segundo = self.leer(self.boleto.codigo, self.organizador)
        self.assertEqual(segundo.resultado, R.YA_USADO)
        self.assertIn("lo registró acceso@ejemplo.mx", segundo.motivo)

    def test_acepta_el_codigo_como_se_dicte(self):
        codigo = self.boleto.codigo
        dictado = f" {codigo[:5].lower()}-{codigo[5:]} "
        self.assertEqual(self.leer(dictado).resultado, R.ACEPTADO)

    def test_codigo_inexistente(self):
        registro = self.leer("NOEXISTE22")
        self.assertEqual((registro.resultado, registro.boleto), (R.NO_EXISTE, None))

    def test_boleto_de_otro_evento_de_la_organizacion(self):
        otro = Evento.objects.create(
            organizacion=self.foro, sede=self.sede, titulo="Taller de Python",
            responsable=self.duena, estado=Evento.Estado.PUBLICADO,
            inicio=self.ahora + timedelta(days=3), fin=self.ahora + timedelta(days=3, hours=2),
        )
        tipo = TipoBoleto.objects.create(evento=otro, nombre="General", cupo=5, precio=100)
        compra = apartar(self.otra, otro, {tipo.pk: 1}, "tarjeta")
        Compra.objects.filter(pk=compra.pk).update(estado=Compra.Estado.PAGADA)
        registro = self.leer(compra.boletos.get().codigo)
        self.assertEqual(registro.resultado, R.OTRO_EVENTO)
        self.assertIn("«Taller de Python»", registro.motivo)

    def test_boleto_de_otra_organizacion_no_revela_datos(self):
        Evento.objects.filter(pk=self.evento_rock.pk).update(estado=Evento.Estado.PUBLICADO)
        tipo = TipoBoleto.objects.create(evento=self.evento_rock, nombre="G", cupo=5, precio=10)
        compra = apartar(self.otra, self.evento_rock, {tipo.pk: 1}, "tarjeta")
        registro = self.leer(compra.boletos.get().codigo)
        self.assertEqual(registro.motivo, "Este boleto es de otro evento.")

    def test_boleto_sin_pagar(self):
        apartada = self.comprar(self.otra, {self.vip: 1})
        self.assertEqual(self.leer(apartada.boletos.get().codigo).resultado, R.NO_PAGADO)
        cancelada = self.comprar(self.lector, {self.vip: 1}, Compra.Estado.REEMBOLSADA)
        self.assertEqual(self.leer(cancelada.boletos.get().codigo).resultado, R.NO_PAGADO)

    def test_otra_fecha(self):
        manana = self.evento.fin + timedelta(days=1)
        registro = self.leer(self.boleto.codigo, momento=manana)
        self.assertEqual(registro.resultado, R.OTRA_FECHA)
        self.assertIn("hoy es", registro.motivo)
        # El rechazo no gasta el boleto: el día del evento sí entra.
        self.assertEqual(self.leer(self.boleto.codigo).resultado, R.ACEPTADO)

    def test_acceso_cerrado(self):
        Evento.objects.filter(pk=self.evento.pk).update(estado=Evento.Estado.PUBLICADO)
        self.assertEqual(self.leer(self.boleto.codigo).resultado, R.ACCESO_CERRADO)

    def test_codigo_viejo_de_un_boleto_transferido(self):
        viejo = self.boleto.codigo
        transferir(self.boleto, self.compradora, "otra@ejemplo.mx")
        self.boleto.refresh_from_db()
        self.assertEqual(self.leer(viejo).resultado, R.NO_EXISTE)
        registro = self.leer(self.boleto.codigo)
        self.assertEqual(registro.resultado, R.ACEPTADO)
        self.assertIn("otra@ejemplo.mx", registro.motivo)

    def test_la_base_de_datos_impide_dos_entradas(self):
        self.leer(self.boleto.codigo)
        with self.assertRaises(IntegrityError):
            RegistroAcceso.objects.create(
                evento=self.evento, boleto=self.boleto, codigo="X", resultado=R.ACEPTADO,
                motivo="a mano", registrado_por=self.duena,
            )


class PruebasVistaAcceso(DatosAcceso):
    def url_acceso(self, evento=None):
        evento = evento or self.evento
        return self.url("acceso", evento.pk, organizacion=evento.organizacion)

    def test_roles(self):
        casos = [(None, 302), (self.lector, 404), (self.ajeno, 404), (self.acceso, 200),
                 (self.organizador, 200), (self.duena, 200)]
        for usuario, esperado in casos:
            with self.subTest(usuario=usuario):
                self.client.logout()
                if usuario:
                    self.client.force_login(usuario)
                self.assertEqual(self.client.get(self.url_acceso()).status_code, esperado)

    def test_evento_de_otra_organizacion_responde_404(self):
        self.client.force_login(self.acceso)
        url = self.url("acceso", self.evento_rock.pk)  # con el slug de su organización
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, {"codigo": self.boleto.codigo}).status_code, 404)
        self.assertFalse(RegistroAcceso.objects.exists())

    def test_registrar_desde_la_puerta(self):
        self.client.force_login(self.acceso)
        respuesta = self.client.post(self.url_acceso(), {"codigo": self.boleto.codigo},
                                     follow=True)
        self.assertContains(respuesta, "Adelante: General")
        self.assertContains(respuesta, "Entraron <strong>1</strong> de 2")
        respuesta = self.client.post(self.url_acceso(), {"codigo": self.boleto.codigo},
                                     follow=True)
        self.assertContains(respuesta, "Rechazado. Este boleto ya entró")

    def test_ultimas_lecturas_sin_n_mas_1(self):
        for boleto in self.compra.boletos.all():
            self.leer(boleto.codigo)
            self.leer(boleto.codigo)
        self.leer("NOEXISTE22")
        self.client.force_login(self.acceso)
        url = self.url_acceso()
        with self.assertNumQueries(10):
            # sesión, usuario, organización, membresía, evento, 2 de permisos del menú,
            # lecturas con su boleto y quién registró, entraron y vendidos.
            self.client.get(url)


@override_settings(ARCHIVOS_PRIVADOS=PRIVADO)
class PruebasConcurrenciaAcceso(TransactionTestCase):
    """Dos o más puertas leen el mismo código al mismo tiempo: entra una sola vez."""

    def test_mismo_codigo_en_cuatro_puertas(self):
        duena = crear_usuario("duena")
        foro = crear_organizacion("Foro", "foro", duena)
        sede = Sede.objects.create(organizacion=foro, nombre="S", direccion="D", ciudad="C")
        ahora = timezone.now()
        evento = Evento.objects.create(
            organizacion=foro, sede=sede, titulo="E", responsable=duena,
            inicio=ahora + timedelta(hours=1), fin=ahora + timedelta(hours=3),
            estado=Evento.Estado.PUBLICADO,
        )
        tipo = TipoBoleto.objects.create(evento=evento, nombre="General", cupo=5, precio=100)
        compra = apartar(duena, evento, {tipo.pk: 1}, "tarjeta")
        Compra.objects.filter(pk=compra.pk).update(estado=Compra.Estado.PAGADA)
        Evento.objects.filter(pk=evento.pk).update(
            estado=Evento.Estado.ACCESO_ABIERTO, inicio=ahora - timedelta(minutes=5)
        )
        evento.refresh_from_db()
        codigo = Boleto.objects.get().codigo
        salida = threading.Barrier(4)
        resultados = []

        def leer():
            try:
                salida.wait()
                resultados.append(registrar_acceso(evento, codigo, duena).resultado)
            finally:
                connection.close()

        hilos = [threading.Thread(target=leer) for _ in range(4)]
        for hilo in hilos:
            hilo.start()
        for hilo in hilos:
            hilo.join()
        self.assertEqual(sorted(resultados), [R.ACEPTADO, R.YA_USADO, R.YA_USADO, R.YA_USADO])
