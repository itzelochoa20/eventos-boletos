# eventos/tests.py
import io
import os
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from organizaciones.models import Membresia, Organizacion
from organizaciones.tests import DatosOrganizaciones, crear_organizacion

from .models import (
    TAMANO_MINIATURA,
    CambioEstadoEvento,
    Evento,
    Sede,
    TipoBoleto,
    TransicionInvalida,
    cambiar_estado,
)

MEDIA_DE_PRUEBA = tempfile.mkdtemp()


def imagen_de_prueba(nombre="cartel.jpg", tamano=(1200, 800), color="navy"):
    archivo = io.BytesIO()
    Image.new("RGB", tamano, color).save(archivo, "JPEG")
    return SimpleUploadedFile(nombre, archivo.getvalue(), content_type="image/jpeg")


class DatosEventos(DatosOrganizaciones):
    """Organizaciones del día 1, más una sede y un evento con un tipo de boleto."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.ahora = timezone.now()
        cls.sede = Sede.objects.create(
            organizacion=cls.foro, nombre="Teatro Isauro Martínez",
            direccion="Matamoros 194", ciudad="Torreón",
        )
        cls.sede_rock = Sede.objects.create(
            organizacion=cls.rock, nombre="Explanada", direccion="Centro", ciudad="Gómez Palacio"
        )
        cls.evento = Evento.objects.create(
            organizacion=cls.foro, sede=cls.sede, titulo="Congreso de Software",
            inicio=cls.ahora + timedelta(days=10), fin=cls.ahora + timedelta(days=10, hours=8),
            responsable=cls.organizador,
        )
        cls.general = TipoBoleto.objects.create(
            evento=cls.evento, nombre="General", cupo=100, precio=Decimal("300.00"),
            precio_preventa=Decimal("250.00"), fin_preventa=cls.ahora + timedelta(days=5),
        )
        cls.evento_rock = Evento.objects.create(
            organizacion=cls.rock, sede=cls.sede_rock, titulo="Rock en el Norte",
            inicio=cls.ahora + timedelta(days=20), fin=cls.ahora + timedelta(days=20, hours=5),
            responsable=cls.ajeno,
        )

    def poner_estado(self, evento, estado, **fechas):
        Evento.objects.filter(pk=evento.pk).update(estado=estado, **fechas)
        evento.refresh_from_db()


class PruebasModelosEventos(DatosEventos):
    def test_precio_de_preventa_y_cambio_en_el_limite(self):
        fin = self.general.fin_preventa
        self.assertEqual(self.general.precio_actual(fin - timedelta(seconds=1)), Decimal("250.00"))
        self.assertEqual(self.general.precio_actual(fin), Decimal("300.00"))  # justo al terminar
        self.assertEqual(self.general.precio_actual(fin + timedelta(days=1)), Decimal("300.00"))

    def test_sin_preventa_siempre_precio_normal(self):
        vip = TipoBoleto.objects.create(evento=self.evento, nombre="VIP", cupo=10, precio=900)
        self.assertEqual(vip.precio_actual(), 900)
        self.assertFalse(vip.en_preventa())

    def test_restricciones_de_la_base_de_datos(self):
        casos = [
            dict(nombre="General", cupo=5, precio=100),  # nombre repetido
            dict(nombre="Cero", cupo=0, precio=100),  # sin cupo
            dict(nombre="Media", cupo=5, precio=100, precio_preventa=80),  # falta la fecha
            dict(  # preventa más cara
                nombre="Cara", cupo=5, precio=100, precio_preventa=120,
                fin_preventa=timezone.now() + timedelta(days=1),
            ),
        ]
        for datos in casos:
            with self.subTest(datos=datos), self.assertRaises(IntegrityError):
                with transaction.atomic():
                    TipoBoleto.objects.create(evento=self.evento, **datos)

    def test_el_evento_termina_despues_de_empezar(self):
        with self.assertRaises(IntegrityError):
            Evento.objects.create(
                organizacion=self.foro, sede=self.sede, titulo="Al revés",
                inicio=self.ahora + timedelta(days=2), fin=self.ahora + timedelta(days=1),
                responsable=self.duena,
            )

    def test_es_el_dia(self):
        self.assertFalse(self.evento.es_el_dia())
        self.assertTrue(self.evento.es_el_dia(self.evento.inicio))
        self.assertTrue(self.evento.es_el_dia(self.evento.fin))
        self.assertFalse(self.evento.es_el_dia(self.evento.fin + timedelta(days=1)))


@override_settings(MEDIA_ROOT=MEDIA_DE_PRUEBA)
class PruebasImagenes(DatosEventos):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_DE_PRUEBA, ignore_errors=True)

    def datos_evento(self, **extra):
        return {
            "titulo": "Concierto de Jazz", "descripcion": "", "sede": self.sede.pk,
            "inicio": (self.ahora + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M"),
            "fin": (self.ahora + timedelta(days=3, hours=3)).strftime("%Y-%m-%dT%H:%M"),
            **extra,
        }

    def test_crear_evento_genera_miniatura(self):
        self.client.force_login(self.organizador)
        respuesta = self.client.post(
            self.url("nuevo_evento"), self.datos_evento(imagen=imagen_de_prueba())
        )
        evento = Evento.objects.get(titulo="Concierto de Jazz")
        self.assertRedirects(respuesta, evento.url_organizacion())
        self.assertEqual(evento.estado, Evento.Estado.BORRADOR)
        self.assertEqual(evento.responsable, self.organizador)
        with Image.open(evento.miniatura.path) as miniatura:
            self.assertEqual(miniatura.size, TAMANO_MINIATURA)

    def test_cambiar_la_imagen_regenera_la_miniatura(self):
        self.evento.imagen = imagen_de_prueba("uno.jpg")
        self.evento.save()
        primera = self.evento.miniatura.name
        self.evento.imagen = imagen_de_prueba("dos.jpg", color="red")
        self.evento.save()
        self.evento.refresh_from_db()
        self.assertNotEqual(self.evento.miniatura.name, primera)
        self.assertIn("dos", self.evento.miniatura.name)

    def test_la_miniatura_respeta_el_giro_de_la_foto_del_celular(self):
        # Foto acostada: mitad izquierda roja, mitad derecha azul. El celular la tomó
        # vertical y lo anota en EXIF (Orientation=6: girar 90° a la derecha).
        foto = Image.new("RGB", (800, 400), "red")
        foto.paste(Image.new("RGB", (400, 400), "blue"), (400, 0))
        exif = Image.Exif()
        exif[0x0112] = 6
        archivo = io.BytesIO()
        foto.save(archivo, "JPEG", exif=exif)
        self.evento.imagen = SimpleUploadedFile("celular.jpg", archivo.getvalue(), "image/jpeg")
        self.evento.save()
        with Image.open(self.evento.miniatura.path) as miniatura:
            arriba, abajo = miniatura.getpixel((10, 5)), miniatura.getpixel((10, 264))
        # Ya derecha, el rojo queda arriba y el azul abajo; sin girarla, los dos serían rojos.
        self.assertGreater(arriba[0], 200)
        self.assertGreater(abajo[2], 200)

    def test_rechaza_archivo_que_no_es_imagen(self):
        self.client.force_login(self.organizador)
        falsa = SimpleUploadedFile("falsa.jpg", b"no es imagen", content_type="image/jpeg")
        respuesta = self.client.post(self.url("nuevo_evento"), self.datos_evento(imagen=falsa))
        self.assertEqual(respuesta.status_code, 200)
        self.assertFalse(Evento.objects.filter(titulo="Concierto de Jazz").exists())

    def test_rechaza_imagen_de_mas_de_3_mb(self):
        self.client.force_login(self.organizador)
        archivo = io.BytesIO()
        Image.frombytes("RGB", (1400, 1400), os.urandom(1400 * 1400 * 3)).save(
            archivo, "PNG"
        )
        grande = SimpleUploadedFile("grande.png", archivo.getvalue(), content_type="image/png")
        respuesta = self.client.post(self.url("nuevo_evento"), self.datos_evento(imagen=grande))
        self.assertContains(respuesta, "no puede pesar más de 3 MB")

    def test_fin_antes_del_inicio(self):
        self.client.force_login(self.organizador)
        datos = self.datos_evento()
        datos["fin"], datos["inicio"] = datos["inicio"], datos["fin"]
        respuesta = self.client.post(self.url("nuevo_evento"), datos)
        self.assertContains(respuesta, "debe terminar después de empezar")

    def test_sede_de_otra_organizacion_no_es_valida(self):
        self.client.force_login(self.organizador)
        respuesta = self.client.post(
            self.url("nuevo_evento"), self.datos_evento(sede=self.sede_rock.pk)
        )
        self.assertEqual(respuesta.status_code, 200)
        self.assertFalse(Evento.objects.filter(titulo="Concierto de Jazz").exists())


class PruebasFlujoDeEstados(DatosEventos):
    def membresia(self, usuario):
        return Membresia.objects.get(usuario=usuario, organizacion=self.foro)

    def cambiar(self, usuario, a, comentario=""):
        self.client.force_login(usuario)
        return self.client.post(
            self.url("cambiar_estado_evento", self.evento.pk),
            {"a": a, "comentario": comentario},
            follow=True,
        )

    def test_publicar_deja_historial(self):
        respuesta = self.cambiar(self.organizador, "publicado", "Listo para vender")
        self.evento.refresh_from_db()
        self.assertEqual(self.evento.estado, Evento.Estado.PUBLICADO)
        cambio = CambioEstadoEvento.objects.get()
        self.assertEqual(
            (cambio.usuario, cambio.de, cambio.a, cambio.comentario),
            (self.organizador, "borrador", "publicado", "Listo para vender"),
        )
        self.assertContains(respuesta, "Borrador → Publicado")
        self.assertContains(respuesta, "organizador@ejemplo.mx")

    def test_no_se_publica_sin_tipos_de_boleto(self):
        self.general.delete()
        respuesta = self.cambiar(self.organizador, "publicado")
        self.assertContains(respuesta, "Agrega al menos un tipo de boleto")
        self.evento.refresh_from_db()
        self.assertEqual(self.evento.estado, Evento.Estado.BORRADOR)

    def test_no_se_publica_un_evento_que_ya_empezo(self):
        self.poner_estado(self.evento, "borrador", inicio=self.ahora - timedelta(minutes=1))
        respuesta = self.cambiar(self.organizador, "publicado")
        self.assertContains(respuesta, "ya empezó")

    def test_el_personal_de_acceso_no_publica(self):
        # Aunque envíe el formulario a mano, el servidor lo rechaza.
        respuesta = self.cambiar(self.acceso, "publicado")
        self.assertContains(respuesta, "Solo el rol «Organizador»")
        self.evento.refresh_from_db()
        self.assertEqual(self.evento.estado, Evento.Estado.BORRADOR)
        self.assertFalse(CambioEstadoEvento.objects.exists())

    def test_transicion_inexistente_se_rechaza(self):
        respuesta = self.cambiar(self.organizador, "finalizado")
        self.assertContains(respuesta, "No se puede pasar de «Borrador» a «Finalizado»")
        respuesta = self.cambiar(self.organizador, "inventado")
        self.assertContains(respuesta, "Cambio de estado no válido")
        self.evento.refresh_from_db()
        self.assertEqual(self.evento.estado, Evento.Estado.BORRADOR)

    def test_abrir_acceso_solo_el_personal_y_solo_el_dia(self):
        self.poner_estado(self.evento, "publicado")
        respuesta = self.cambiar(self.organizador, "acceso")
        self.assertContains(respuesta, "Solo el rol «Personal de acceso»")
        respuesta = self.cambiar(self.acceso, "acceso")
        self.assertContains(respuesta, "solo se abre el día del evento")
        self.poner_estado(
            self.evento, "publicado",
            inicio=self.ahora - timedelta(minutes=5), fin=self.ahora + timedelta(hours=3),
        )
        self.cambiar(self.acceso, "acceso")
        self.evento.refresh_from_db()
        self.assertEqual(self.evento.estado, Evento.Estado.ACCESO_ABIERTO)

    def test_finalizar(self):
        self.poner_estado(self.evento, "acceso")
        self.cambiar(self.acceso, "finalizado")
        self.evento.refresh_from_db()
        self.assertEqual(self.evento.estado, Evento.Estado.ACCESO_ABIERTO)
        self.cambiar(self.organizador, "finalizado")
        self.evento.refresh_from_db()
        self.assertEqual(self.evento.estado, Evento.Estado.FINALIZADO)

    def test_cancelar_pide_comentario(self):
        self.poner_estado(self.evento, "publicado")
        respuesta = self.cambiar(self.organizador, "cancelado", "   ")
        self.assertContains(respuesta, "Escribe el motivo")
        self.cambiar(self.organizador, "cancelado", "La sede cerró")
        self.evento.refresh_from_db()
        self.assertEqual(self.evento.estado, Evento.Estado.CANCELADO)

    def test_cancelado_y_finalizado_son_finales(self):
        for final in ["cancelado", "finalizado"]:
            self.poner_estado(self.evento, final)
            for destino in ["borrador", "publicado", "acceso", "finalizado", "cancelado"]:
                with self.assertRaises(TransicionInvalida):
                    cambiar_estado(self.evento, destino, self.membresia(self.duena), "x")

    def test_doble_clic_no_cambia_dos_veces(self):
        vieja = Evento.objects.get(pk=self.evento.pk)  # copia con el estado anterior
        cambiar_estado(self.evento, "publicado", self.membresia(self.organizador))
        with self.assertRaises(TransicionInvalida):
            cambiar_estado(vieja, "publicado", self.membresia(self.organizador))
        self.assertEqual(CambioEstadoEvento.objects.count(), 1)

    def test_botones_segun_el_rol(self):
        self.client.force_login(self.acceso)
        respuesta = self.client.get(self.url("evento_org", self.evento.pk))
        self.assertNotContains(respuesta, "Publicar")
        self.client.force_login(self.organizador)
        respuesta = self.client.get(self.url("evento_org", self.evento.pk))
        self.assertContains(respuesta, "Publicar")
        self.assertContains(respuesta, "Cancelar")

    def test_otra_organizacion_no_cambia_el_estado(self):
        self.client.force_login(self.ajeno)
        url = reverse("cambiar_estado_evento", args=[self.rock.slug, self.evento.pk])
        self.assertEqual(self.client.post(url, {"a": "publicado"}).status_code, 404)
        self.evento.refresh_from_db()
        self.assertEqual(self.evento.estado, Evento.Estado.BORRADOR)


class PruebasVistasPorRol(DatosEventos):
    """Cada vista de eventos, con anónimo, ajeno, personal de acceso y organizadores."""

    def urls(self):
        e = self.evento.pk
        return {
            "eventos_org": self.url("eventos_org"),
            "evento_org": self.url("evento_org", e),
            "nuevo_evento": self.url("nuevo_evento"),
            "editar_evento": self.url("editar_evento", e),
            "nuevo_tipo": self.url("nuevo_tipo", e),
            "editar_tipo": self.url("editar_tipo", e, self.general.pk),
            "eliminar_tipo": self.url("eliminar_tipo", e, self.general.pk),
            "sedes": self.url("sedes"),
            "nueva_sede": self.url("nueva_sede"),
            "editar_sede": self.url("editar_sede", self.sede.pk),
        }

    def estados(self, usuario):
        if usuario:
            self.client.force_login(usuario)
        return {nombre: self.client.get(url).status_code for nombre, url in self.urls().items()}

    def test_anonimo(self):
        self.assertEqual(set(self.estados(None).values()), {302})

    def test_quien_no_es_miembro(self):
        for usuario in [self.lector, self.ajeno]:
            self.assertEqual(set(self.estados(usuario).values()), {404}, usuario)

    def test_personal_de_acceso(self):
        estados = self.estados(self.acceso)
        self.assertEqual(estados.pop("eventos_org"), 200)
        self.assertEqual(estados.pop("evento_org"), 200)
        self.assertEqual(set(estados.values()), {403})

    def test_organizador_responsable(self):
        self.assertEqual(set(self.estados(self.organizador).values()), {200})

    def test_la_duena_edita_eventos_de_otros(self):
        self.assertEqual(set(self.estados(self.duena).values()), {200})

    def test_organizador_que_no_es_responsable(self):
        otro = Membresia.objects.create(
            usuario=self.lector, organizacion=self.foro, rol=Membresia.Rol.ORGANIZADOR
        ).usuario
        estados = self.estados(otro)
        for vista in ["editar_evento", "nuevo_tipo", "editar_tipo", "eliminar_tipo"]:
            self.assertEqual(estados[vista], 403, vista)
        for vista in ["eventos_org", "evento_org", "nuevo_evento", "sedes"]:
            self.assertEqual(estados[vista], 200, vista)

    def test_evento_de_otra_organizacion_responde_404(self):
        self.client.force_login(self.duena)
        for nombre in ["evento_org", "editar_evento", "nuevo_tipo"]:
            url = self.url(nombre, self.evento_rock.pk)
            self.assertEqual(self.client.get(url).status_code, 404, nombre)

    def test_sede_de_otra_organizacion_responde_404(self):
        self.client.force_login(self.duena)
        url = self.url("editar_sede", self.sede_rock.pk)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_evento_finalizado_no_se_edita(self):
        self.poner_estado(self.evento, "finalizado")
        self.client.force_login(self.organizador)
        respuesta = self.client.post(
            self.url("editar_evento", self.evento.pk), {"titulo": "Otro"}, follow=True
        )
        self.assertContains(respuesta, "ya no se puede modificar")
        self.evento.refresh_from_db()
        self.assertEqual(self.evento.titulo, "Congreso de Software")

    def test_tipo_solo_se_elimina_en_borrador(self):
        self.poner_estado(self.evento, "publicado")
        self.client.force_login(self.organizador)
        self.client.post(self.url("eliminar_tipo", self.evento.pk, self.general.pk))
        self.assertTrue(TipoBoleto.objects.filter(pk=self.general.pk).exists())


class PruebasFormularios(DatosEventos):
    def test_tipo_de_boleto_con_preventa_valida(self):
        self.client.force_login(self.organizador)
        respuesta = self.client.post(
            self.url("nuevo_tipo", self.evento.pk),
            {
                "nombre": "Estudiante", "requiere_credencial": "on", "cupo": 50,
                "precio": "150.00", "precio_preventa": "120.00",
                "fin_preventa": (self.ahora + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
            },
        )
        self.assertRedirects(respuesta, self.evento.url_organizacion())
        self.assertTrue(self.evento.tipos_boleto.get(nombre="Estudiante").requiere_credencial)

    def test_tipo_de_boleto_invalido(self):
        self.client.force_login(self.organizador)
        url = self.url("nuevo_tipo", self.evento.pk)
        despues = (self.evento.inicio + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        casos = {
            "debe ser menor que el normal": {"precio_preventa": "400", "fin_preventa": despues},
            "o ninguno": {"precio_preventa": "100"},
            "antes de que empiece el evento": {"precio_preventa": "100", "fin_preventa": despues},
            "con ese nombre": {"nombre": "general"},
            "mayor o igual a 1": {"cupo": "0"},
        }
        for mensaje, cambios in casos.items():
            datos = {"nombre": "VIP", "cupo": 10, "precio": "300", **cambios}
            with self.subTest(mensaje=mensaje):
                self.assertContains(self.client.post(url, datos), mensaje)
        self.assertEqual(self.evento.tipos_boleto.count(), 1)

    def test_sede_repetida(self):
        self.client.force_login(self.organizador)
        respuesta = self.client.post(
            self.url("nueva_sede"),
            {"nombre": "teatro isauro martínez", "direccion": "x", "ciudad": "Torreón"},
        )
        self.assertContains(respuesta, "Ya tienes una sede con ese nombre")


class PruebasPaginasPublicas(DatosEventos):
    def test_cartelera_solo_eventos_a_la_venta(self):
        self.poner_estado(self.evento, "publicado")
        borrador = Evento.objects.create(
            organizacion=self.foro, sede=self.sede, titulo="Todavía en borrador",
            inicio=self.ahora + timedelta(days=4), fin=self.ahora + timedelta(days=4, hours=2),
            responsable=self.duena,
        )
        pasado = Evento.objects.create(
            organizacion=self.foro, sede=self.sede, titulo="Ya terminó",
            inicio=self.ahora - timedelta(days=4), fin=self.ahora - timedelta(days=4, hours=-2),
            responsable=self.duena, estado=Evento.Estado.PUBLICADO,
        )
        pendiente = crear_organizacion(
            "Sin aprobar", "sin-aprobar", self.lector, Organizacion.Estado.PENDIENTE
        )
        Evento.objects.create(
            organizacion=pendiente, sede=Sede.objects.create(
                organizacion=pendiente, nombre="X", direccion="X", ciudad="X"
            ),
            titulo="De organización pendiente", inicio=self.ahora + timedelta(days=1),
            fin=self.ahora + timedelta(days=1, hours=1), responsable=self.lector,
            estado=Evento.Estado.PUBLICADO,
        )
        respuesta = self.client.get(reverse("cartelera"))
        self.assertContains(respuesta, "Congreso de Software")
        self.assertContains(respuesta, "Desde <strong>$250.00</strong>")  # con preventa
        for titulo in [borrador.titulo, pasado.titulo, "De organización pendiente"]:
            self.assertNotContains(respuesta, titulo)

    def test_cartelera_sin_consultas_n_mas_1(self):
        for numero in range(5):
            evento = Evento.objects.create(
                organizacion=self.foro, sede=self.sede, titulo=f"Evento {numero}",
                inicio=self.ahora + timedelta(days=numero + 1),
                fin=self.ahora + timedelta(days=numero + 1, hours=2),
                responsable=self.duena, estado=Evento.Estado.PUBLICADO,
            )
            TipoBoleto.objects.create(evento=evento, nombre="General", cupo=5, precio=100)
        with self.assertNumQueries(2):  # las ciudades del filtro y los eventos con su precio
            self.client.get(reverse("cartelera"))

    def test_detalle_publico(self):
        respuesta = self.client.get(self.evento.get_absolute_url())
        self.assertEqual(respuesta.status_code, 404)  # borrador
        self.poner_estado(self.evento, "publicado")
        respuesta = self.client.get(self.evento.get_absolute_url())
        self.assertContains(respuesta, "Preventa")
        self.assertContains(respuesta, "$250.00")
        self.poner_estado(self.evento, "cancelado")
        self.assertContains(self.client.get(self.evento.get_absolute_url()), "Cancelado")
