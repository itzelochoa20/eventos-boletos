# eventos/tests_cartelera.py
"""Búsqueda de la cartelera y su caché."""
from datetime import timedelta
from decimal import Decimal

from django.core.cache import caches
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from organizaciones.models import Membresia

from .cartelera import VIGENCIA_MAXIMA, buscar, vigencia
from .models import Evento, Sede, TipoBoleto, cambiar_estado
from .tests import DatosEventos

CACHE_LOCAL = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    "cartelera": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "cartelera-pruebas",
    },
}


class DatosCartelera(DatosEventos):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Evento.objects.filter(pk=cls.evento.pk).update(estado=Evento.Estado.PUBLICADO)
        cls.gomez = Sede.objects.create(
            organizacion=cls.foro, nombre="Auditorio Municipal", direccion="Centro",
            ciudad="Gómez Palacio",
        )
        cls.jazz = cls.publicar("Noche de Jazz", cls.gomez, dias=3, precio=380)
        cls.teatro = cls.publicar("Teatro clásico", cls.sede, dias=30, precio=150,
                                  descripcion="Obra de Shakespeare en el Isauro")

    @classmethod
    def publicar(cls, titulo, sede, dias, precio, **extra):
        evento = Evento.objects.create(
            organizacion=cls.foro, sede=sede, titulo=titulo, responsable=cls.duena,
            inicio=cls.ahora + timedelta(days=dias),
            fin=cls.ahora + timedelta(days=dias, hours=3),
            estado=Evento.Estado.PUBLICADO, **extra,
        )
        TipoBoleto.objects.create(evento=evento, nombre="General", cupo=10, precio=precio)
        return evento

    def titulos(self, **filtros):
        respuesta = self.client.get(reverse("cartelera"), filtros)
        return [evento.titulo for evento in respuesta.context["eventos"]]


class PruebasBusqueda(DatosCartelera):
    def test_sin_filtros_por_fecha(self):
        self.assertEqual(self.titulos(),
                         ["Noche de Jazz", "Congreso de Software", "Teatro clásico"])

    def test_sin_acentos_ni_mayusculas_y_varias_palabras(self):
        self.assertEqual(self.titulos(q="GOMEZ"), ["Noche de Jazz"])  # ciudad con acento
        self.assertEqual(self.titulos(q="clasico"), ["Teatro clásico"])
        self.assertEqual(self.titulos(q="shakespeare isauro"), ["Teatro clásico"])  # descripción y sede
        self.assertEqual(self.titulos(q="laguna"), [  # nombre de la organización
            "Noche de Jazz", "Congreso de Software", "Teatro clásico"])
        self.assertEqual(self.titulos(q="jazz torreon"), [])  # cada palabra debe coincidir

    def test_filtros_combinables(self):
        self.assertEqual(self.titulos(ciudad="Torreón"), ["Congreso de Software", "Teatro clásico"])
        hoy = timezone.localdate(self.ahora)
        self.assertEqual(
            self.titulos(ciudad="Torreón", desde=hoy + timedelta(days=20)), ["Teatro clásico"]
        )
        self.assertEqual(self.titulos(hasta=hoy + timedelta(days=5)), ["Noche de Jazz"])
        # El Congreso cuesta 300 pero está en preventa a 250: el filtro usa el precio vigente.
        self.assertEqual(self.titulos(precio_max=260), ["Congreso de Software", "Teatro clásico"])
        self.assertEqual(self.titulos(precio_max=260, q="clasico"), ["Teatro clásico"])
        # "teatro" también está en el nombre de la sede del Congreso.
        self.assertEqual(self.titulos(precio_max=260, q="teatro"),
                         ["Congreso de Software", "Teatro clásico"])

    def test_ordenar_por_precio(self):
        self.assertEqual(self.titulos(orden="precio"),
                         ["Teatro clásico", "Congreso de Software", "Noche de Jazz"])

    def test_solo_ciudades_con_eventos_a_la_venta(self):
        Sede.objects.create(organizacion=self.foro, nombre="Vacía", direccion="X", ciudad="Lerdo")
        opciones = self.client.get(reverse("cartelera")).context["form"].fields["ciudad"].choices
        self.assertEqual([valor for valor, _ in opciones], ["", "Gómez Palacio", "Torreón"])

    def test_filtro_invalido_no_truena(self):
        respuesta = self.client.get(reverse("cartelera"), {"precio_max": "barato", "q": "jazz"})
        self.assertContains(respuesta, "Revisa los filtros")
        self.assertEqual(len(respuesta.context["eventos"]), 3)

    def test_la_paginacion_conserva_los_filtros(self):
        for numero in range(10):
            self.publicar(f"Concierto {numero}", self.sede, dias=40 + numero, precio=100)
        respuesta = self.client.get(reverse("cartelera"), {"q": "concierto", "ciudad": "Torreón"})
        self.assertEqual(len(respuesta.context["eventos"]), 9)
        self.assertContains(respuesta, "10 eventos encontrados")
        self.assertContains(respuesta, "?q=concierto&amp;ciudad=Torre%C3%B3n&amp;page=2")
        segunda = self.client.get(reverse("cartelera"),
                                  {"q": "concierto", "ciudad": "Torreón", "page": 2})
        self.assertEqual([e.titulo for e in segunda.context["eventos"]], ["Concierto 9"])


@override_settings(CACHES=CACHE_LOCAL)
class PruebasCache(DatosCartelera):
    def setUp(self):
        caches["cartelera"].clear()

    def test_la_segunda_visita_no_consulta_la_base(self):
        with self.assertNumQueries(2):
            self.client.get(reverse("cartelera"))
        with self.assertNumQueries(0):
            respuesta = self.client.get(reverse("cartelera"))
        self.assertEqual(len(respuesta.context["eventos"]), 3)

    def test_cada_busqueda_tiene_su_entrada(self):
        self.client.get(reverse("cartelera"))
        with self.assertNumQueries(1):  # las ciudades ya están; la búsqueda nueva no
            self.assertEqual(self.titulos(q="jazz"), ["Noche de Jazz"])

    def test_editar_un_evento_invalida(self):
        self.assertIn("Noche de Jazz", self.titulos())
        self.jazz.titulo = "Noche de Blues"
        self.jazz.save()
        self.assertIn("Noche de Blues", self.titulos())

    def test_cambiar_un_precio_invalida(self):
        self.titulos()
        TipoBoleto.objects.filter(evento=self.teatro).get().delete()
        TipoBoleto.objects.create(evento=self.teatro, nombre="General", cupo=5, precio=99)
        respuesta = self.client.get(reverse("cartelera"))
        self.assertContains(respuesta, "Desde <strong>$99.00</strong>")

    def test_cancelar_desde_el_flujo_invalida(self):
        self.assertIn("Teatro clásico", self.titulos())
        cambiar_estado(self.teatro, Evento.Estado.CANCELADO,
                       Membresia.objects.get(usuario=self.duena, organizacion=self.foro),
                       "Se canceló la obra")
        self.assertNotIn("Teatro clásico", self.titulos())

    def test_la_cache_dura_hasta_que_termina_una_preventa(self):
        momento = timezone.now()
        eventos = list(buscar({}, momento))
        congreso = next(e for e in eventos if e.titulo == "Congreso de Software")
        self.assertEqual(congreso.precio_desde, Decimal("250.00"))
        self.assertEqual(congreso.proximo_fin_preventa, self.general.fin_preventa)
        # La preventa termina en 5 días: tope de 10 minutos.
        self.assertEqual(vigencia(eventos, momento), VIGENCIA_MAXIMA)
        # Si la preventa termina en 2 minutos, la caché dura solo eso.
        TipoBoleto.objects.filter(pk=self.general.pk).update(
            fin_preventa=momento + timedelta(minutes=2)
        )
        eventos = list(buscar({}, momento))
        self.assertEqual(vigencia(eventos, momento), 121)
