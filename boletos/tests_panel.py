# boletos/tests_panel.py
"""Panel de indicadores por periodo y búsqueda de ventas."""
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from accesos.servicios import registrar_acceso
from organizaciones.tests import crear_usuario
from eventos.models import Evento, TipoBoleto

from .models import Compra
from .servicios import apartar
from .tests import DatosVenta


class DatosPanel(DatosVenta):
    def setUp(self):
        hoy = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)
        self.hoy, self.ayer = hoy, hoy - timedelta(days=1)
        # Ayer: 2 General (preventa 250) · Hoy: 1 VIP (900) + 1 General · Hace 60 días: 1 General
        self.vendida(self.compradora, {self.general: 2}, self.ayer)
        self.vendida(self.otra, {self.vip: 1, self.general: 1}, self.hoy)
        self.vendida(self.lector, {self.general: 1}, hoy - timedelta(days=60))
        self.comprar(self.acceso, {self.general: 3})  # apartada: no es venta
        self.comprar(self.organizador, {self.vip: 1}, Compra.Estado.REEMBOLSADA)
        # Otra organización vende también: no debe sumarse.
        Evento.objects.filter(pk=self.evento_rock.pk).update(estado=Evento.Estado.PUBLICADO)
        tipo = TipoBoleto.objects.create(evento=self.evento_rock, nombre="G", cupo=9, precio=999)
        ajena = apartar(self.ajeno, self.evento_rock, {tipo.pk: 2}, "tarjeta")
        Compra.objects.filter(pk=ajena.pk).update(estado=Compra.Estado.PAGADA, pagada_en=self.hoy)

    def vendida(self, usuario, cantidades, cuando):
        compra = self.comprar(usuario, cantidades)
        Compra.objects.filter(pk=compra.pk).update(estado=Compra.Estado.PAGADA, pagada_en=cuando)
        return compra

    def panel(self, usuario=None, **filtros):
        self.client.force_login(usuario or self.duena)
        return self.client.get(self.url("panel_organizacion"), filtros)


class PruebasIndicadores(DatosPanel):
    def test_ultimos_30_dias_por_defecto(self):
        contexto = self.panel().context
        self.assertEqual(contexto["totales"]["boletos"], 4)
        self.assertEqual(contexto["totales"]["compras"], 2)
        self.assertEqual(contexto["totales"]["ingresos"], Decimal("1650.00"))  # 500 + 900 + 250
        self.assertEqual(contexto["reembolsos"], 1)

    def test_por_dia_en_hora_local(self):
        por_dia = self.panel().context["por_dia"]
        self.assertEqual(
            [(f["dia"], f["compras"], f["boletos"], f["ingresos"]) for f in por_dia],
            [(self.ayer.date(), 1, 2, Decimal("500.00")),
             (self.hoy.date(), 1, 2, Decimal("1150.00"))],
        )
        self.assertEqual([f["porcentaje"] for f in por_dia], [43, 100])

    def test_por_tipo(self):
        por_tipo = self.panel().context["por_tipo"]
        self.assertEqual(
            [(t.nombre, t.vendidos, t.ingresos) for t in por_tipo],
            [("VIP", 1, Decimal("900.00")), ("General", 3, Decimal("750.00"))],
        )

    def test_periodo_y_evento(self):
        hace_60 = timezone.localdate() - timedelta(days=60)
        contexto = self.panel(desde=hace_60, hasta=hace_60).context
        self.assertEqual(contexto["totales"]["boletos"], 1)
        otro = self.panel(desde=hace_60, hasta=timezone.localdate(),
                          evento=self.evento_rock.pk)
        self.assertIn("evento", otro.context["form"].errors)  # evento de otra organización

    def test_descuentos_otorgados(self):
        from .models import CodigoDescuento

        codigo = CodigoDescuento.objects.create(
            organizacion=self.foro, codigo="X", valor=10, usos_maximos=5,
            valido_desde=self.ayer, valido_hasta=self.hoy + timedelta(days=1),
        )
        codigo.tipos.set([self.vip])
        compra = self.comprar(self.duena, {self.vip: 1}, codigo="X")
        Compra.objects.filter(pk=compra.pk).update(estado=Compra.Estado.PAGADA, pagada_en=self.hoy)
        self.assertEqual(self.panel().context["totales"]["descuentos"], Decimal("90.00"))

    def test_asistencia_real(self):
        ahora = timezone.now()
        Evento.objects.filter(pk=self.evento.pk).update(
            estado=Evento.Estado.ACCESO_ABIERTO, inicio=ahora - timedelta(hours=1),
            fin=ahora + timedelta(hours=2),
        )
        self.evento.refresh_from_db()
        for compra in Compra.objects.filter(usuario=self.compradora):
            for boleto in compra.boletos.all():
                registrar_acceso(self.evento, boleto.codigo, self.acceso)
                registrar_acceso(self.evento, boleto.codigo, self.acceso)  # el repetido no cuenta
        fila = self.panel().context["asistencia"][0]
        self.assertEqual((fila["evento"], fila["vendidos"], fila["entraron"], fila["porcentaje"]),
                         (self.evento, 5, 2, 40))

    def test_periodo_invalido(self):
        hoy = timezone.localdate()
        respuesta = self.panel(desde=hoy, hasta=hoy - timedelta(days=1))
        self.assertContains(respuesta, "Debe ser igual o posterior")
        self.assertNotIn("totales", respuesta.context)
        respuesta = self.panel(desde=hoy - timedelta(days=400), hasta=hoy)
        self.assertContains(respuesta, "máximo un año")

    def test_consultas_constantes(self):
        # Las mismas 15 consultas con 2 compras que con 12: no hay N+1.
        self.panel()
        with self.assertNumQueries(15):
            self.client.get(self.url("panel_organizacion"))
        for numero in range(10):
            usuario = crear_usuario(f"extra{numero}")
            self.vendida(usuario, {self.general: 1}, self.hoy - timedelta(days=numero))
        with self.assertNumQueries(15):
            self.client.get(self.url("panel_organizacion"))


class PruebasRolesDelPanel(DatosPanel):
    def test_el_personal_de_acceso_no_ve_ventas(self):
        respuesta = self.panel(self.acceso)
        self.assertEqual(respuesta.status_code, 200)
        self.assertNotIn("totales", respuesta.context)
        self.assertNotContains(respuesta, "Ingresos")

    def test_eventos_de_hoy_con_enlace_de_acceso(self):
        ahora = timezone.now()
        Evento.objects.filter(pk=self.evento.pk).update(
            estado=Evento.Estado.ACCESO_ABIERTO, inicio=ahora, fin=ahora + timedelta(hours=1))
        respuesta = self.panel(self.acceso)
        self.assertContains(respuesta, "Eventos de hoy")
        self.assertContains(respuesta, self.url("acceso", self.evento.pk))

    def test_anonimo_y_ajenos(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url("panel_organizacion")).status_code, 302)
        self.assertEqual(self.panel(self.ajeno).status_code, 404)


class PruebasBuscarVentas(DatosPanel):
    def buscar(self, q):
        self.client.force_login(self.duena)
        respuesta = self.client.get(self.url("ventas"), {"q": q})
        return {compra.usuario.username: compra.cantidad for compra in respuesta.context["compras"]}

    def test_por_correo_y_por_codigo_de_boleto(self):
        self.assertEqual(self.buscar("OTRA@"), {"otra": 2})
        codigo = Compra.objects.get(usuario=self.compradora).boletos.first().codigo
        # La compra trae sus 2 boletos aunque solo uno coincida con el código.
        self.assertEqual(self.buscar(codigo.lower()), {"compradora": 2})

    def test_no_encuentra_ventas_de_otra_organizacion(self):
        self.assertEqual(self.buscar("ajeno@"), {})
