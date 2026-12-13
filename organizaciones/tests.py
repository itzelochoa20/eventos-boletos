# organizaciones/tests.py
import io
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import mail
from django.core.management import call_command
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import VIGENCIA_INVITACION, Invitacion, Membresia, Organizacion

CLAVE = "Clave-segura-2026"


def crear_usuario(nombre):
    return get_user_model().objects.create_user(
        username=nombre, email=f"{nombre}@ejemplo.mx", password=CLAVE
    )


def crear_organizacion(nombre, slug, dueno, estado=Organizacion.Estado.APROBADA):
    organizacion = Organizacion.objects.create(
        nombre=nombre, slug=slug, dueno=dueno, estado=estado
    )
    Membresia.objects.create(
        usuario=dueno, organizacion=organizacion, rol=Membresia.Rol.ORGANIZADOR
    )
    return organizacion


class DatosOrganizaciones(TestCase):
    """Dos organizaciones con personal de cada rol, y usuarios sin membresía."""

    @classmethod
    def setUpTestData(cls):
        cls.duena = crear_usuario("duena")
        cls.organizador = crear_usuario("organizador")
        cls.acceso = crear_usuario("acceso")
        cls.lector = crear_usuario("lector")  # asistente: sin membresía
        cls.ajeno = crear_usuario("ajeno")  # dueño de la otra organización
        cls.foro = crear_organizacion("Foro Laguna", "foro-laguna", cls.duena)
        cls.rock = crear_organizacion("Rock Norte", "rock-norte", cls.ajeno)
        cls.m_organizador = Membresia.objects.create(
            usuario=cls.organizador, organizacion=cls.foro, rol=Membresia.Rol.ORGANIZADOR
        )
        cls.m_acceso = Membresia.objects.create(
            usuario=cls.acceso, organizacion=cls.foro, rol=Membresia.Rol.ACCESO
        )

    def url(self, nombre, *args, organizacion=None):
        organizacion = organizacion or self.foro
        return reverse(nombre, args=[organizacion.slug, *args])


class PruebasModelos(DatosOrganizaciones):
    def test_una_membresia_por_organizacion(self):
        with self.assertRaises(IntegrityError):
            Membresia.objects.create(
                usuario=self.acceso, organizacion=self.foro, rol=Membresia.Rol.ORGANIZADOR
            )

    def test_mismo_usuario_en_dos_organizaciones(self):
        Membresia.objects.create(
            usuario=self.acceso, organizacion=self.rock, rol=Membresia.Rol.ORGANIZADOR
        )
        self.assertEqual(self.acceso.organizaciones.count(), 2)

    def test_una_invitacion_pendiente_por_correo(self):
        Invitacion.objects.create(
            organizacion=self.foro, correo="nuevo@ejemplo.mx",
            rol=Membresia.Rol.ACCESO, invitada_por=self.duena,
        )
        with self.assertRaises(IntegrityError):
            Invitacion.objects.create(
                organizacion=self.foro, correo="nuevo@ejemplo.mx",
                rol=Membresia.Rol.ACCESO, invitada_por=self.duena,
            )

    def test_invitacion_aceptada_permite_otra(self):
        Invitacion.objects.create(
            organizacion=self.foro, correo="nuevo@ejemplo.mx", rol=Membresia.Rol.ACCESO,
            invitada_por=self.duena, fecha_aceptada=timezone.now(),
        )
        Invitacion.objects.create(
            organizacion=self.foro, correo="nuevo@ejemplo.mx",
            rol=Membresia.Rol.ACCESO, invitada_por=self.duena,
        )
        self.assertEqual(Invitacion.objects.count(), 2)

    def test_vigencia_de_la_invitacion_en_el_limite(self):
        invitacion = Invitacion.objects.create(
            organizacion=self.foro, correo="nuevo@ejemplo.mx",
            rol=Membresia.Rol.ACCESO, invitada_por=self.duena,
        )
        un_minuto = timedelta(minutes=1)
        invitacion.creada = timezone.now() - VIGENCIA_INVITACION + un_minuto
        self.assertFalse(invitacion.vencida)
        invitacion.creada = timezone.now() - VIGENCIA_INVITACION
        self.assertTrue(invitacion.vencida)


class PruebasRegistrarOrganizacion(DatosOrganizaciones):
    def test_anonimo_va_al_login(self):
        respuesta = self.client.get(reverse("nueva_organizacion"))
        self.assertRedirects(
            respuesta, f"{reverse('account_login')}?next={reverse('nueva_organizacion')}"
        )

    def test_registrar_queda_pendiente_y_el_dueno_es_organizador(self):
        self.client.force_login(self.lector)
        respuesta = self.client.post(
            reverse("nueva_organizacion"), {"nombre": "Foro Laguna", "descripcion": ""},
            follow=True,
        )
        organizacion = Organizacion.objects.get(dueno=self.lector)
        self.assertEqual(organizacion.estado, Organizacion.Estado.PENDIENTE)
        self.assertEqual(organizacion.slug, "foro-laguna-2")  # el slug no se repite
        self.assertTrue(
            organizacion.membresias.filter(
                usuario=self.lector, rol=Membresia.Rol.ORGANIZADOR
            ).exists()
        )
        self.assertContains(respuesta, "Pendiente de aprobación")

    def test_organizacion_pendiente_no_se_abre(self):
        pendiente = crear_organizacion(
            "Nueva", "nueva", self.lector, Organizacion.Estado.PENDIENTE
        )
        self.client.force_login(self.lector)
        respuesta = self.client.get(self.url("panel_organizacion", organizacion=pendiente))
        self.assertEqual(respuesta.status_code, 404)


class PruebasAprobacion(DatosOrganizaciones):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        call_command("crear_grupos", stdout=io.StringIO())
        cls.plataforma = crear_usuario("plataforma")
        cls.plataforma.groups.add(Group.objects.get(name="Plataforma"))
        cls.pendiente = crear_organizacion(
            "Teatro Sur", "teatro-sur", cls.lector, Organizacion.Estado.PENDIENTE
        )
        cls.url_lista = reverse("organizaciones_pendientes")
        cls.url_resolver = reverse("resolver_organizacion", args=["teatro-sur"])

    def test_anonimo_va_al_login(self):
        respuesta = self.client.get(self.url_lista)
        self.assertRedirects(respuesta, f"{reverse('account_login')}?next={self.url_lista}")

    def test_sin_permiso_recibe_403(self):
        for usuario in [self.lector, self.duena, self.acceso]:
            self.client.force_login(usuario)
            self.assertEqual(self.client.get(self.url_lista).status_code, 403)
            respuesta = self.client.post(self.url_resolver, {"accion": "aprobar"})
            self.assertEqual(respuesta.status_code, 403)
        self.pendiente.refresh_from_db()
        self.assertEqual(self.pendiente.estado, Organizacion.Estado.PENDIENTE)

    def test_menu_solo_para_la_plataforma(self):
        self.client.force_login(self.lector)
        self.assertNotContains(self.client.get(reverse("inicio")), self.url_lista)
        self.client.force_login(self.plataforma)
        self.assertContains(self.client.get(reverse("inicio")), self.url_lista)

    def test_aprobar_avisa_al_dueno(self):
        self.client.force_login(self.plataforma)
        self.assertContains(self.client.get(self.url_lista), "Teatro Sur")
        self.client.post(self.url_resolver, {"accion": "aprobar"})
        self.pendiente.refresh_from_db()
        self.assertEqual(self.pendiente.estado, Organizacion.Estado.APROBADA)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["lector@ejemplo.mx"])
        self.assertIn("fue aprobada", mail.outbox[0].subject)
        self.assertEqual(mail.outbox[0].alternatives[0][1], "text/html")

    def test_rechazar(self):
        self.client.force_login(self.plataforma)
        self.client.post(self.url_resolver, {"accion": "rechazar"})
        self.pendiente.refresh_from_db()
        self.assertEqual(self.pendiente.estado, Organizacion.Estado.RECHAZADA)

    def test_solo_desde_pendiente(self):
        self.client.force_login(self.plataforma)
        self.client.post(self.url_resolver, {"accion": "rechazar"})
        respuesta = self.client.post(self.url_resolver, {"accion": "aprobar"}, follow=True)
        self.assertContains(respuesta, "ya estaba resuelta")
        self.pendiente.refresh_from_db()
        self.assertEqual(self.pendiente.estado, Organizacion.Estado.RECHAZADA)
        self.assertEqual(len(mail.outbox), 1)

    def test_accion_invalida_y_get(self):
        self.client.force_login(self.plataforma)
        self.client.post(self.url_resolver, {"accion": "borrar"})
        self.pendiente.refresh_from_db()
        self.assertEqual(self.pendiente.estado, Organizacion.Estado.PENDIENTE)
        self.assertEqual(self.client.get(self.url_resolver).status_code, 405)

    def test_crear_grupos_se_puede_repetir(self):
        call_command("crear_grupos", stdout=io.StringIO())
        grupo = Group.objects.get(name="Plataforma")
        self.assertEqual(Group.objects.filter(name="Plataforma").count(), 1)
        self.assertIn(
            "aprobar_organizacion", grupo.permissions.values_list("codename", flat=True)
        )


class PruebasAislamientoYRoles(DatosOrganizaciones):
    """Cada vista de la organización, con cada rol y con un anónimo."""

    def vistas_get(self):
        return [self.url("panel_organizacion"), self.url("miembros"), self.url("invitar")]

    def vistas_post(self):
        return [
            self.url("cambiar_rol", self.m_acceso.pk),
            self.url("quitar_miembro", self.m_acceso.pk),
        ]

    def test_anonimo_va_al_login(self):
        for url in self.vistas_get() + self.vistas_post():
            respuesta = self.client.get(url)
            self.assertEqual(respuesta.status_code, 302, url)
            self.assertTrue(respuesta.url.startswith(reverse("account_login")), url)

    def test_quien_no_es_miembro_recibe_404(self):
        for usuario in [self.lector, self.ajeno]:
            self.client.force_login(usuario)
            for url in self.vistas_get():
                self.assertEqual(self.client.get(url).status_code, 404, url)
            for url in self.vistas_post():
                self.assertEqual(self.client.post(url, {"rol": "organizador"}).status_code, 404)
        self.m_acceso.refresh_from_db()
        self.assertEqual(self.m_acceso.rol, Membresia.Rol.ACCESO)

    def test_objeto_de_otra_organizacion_responde_404(self):
        # El dueño de Rock Norte intenta cambiar una membresía del Foro desde su
        # propia organización: el objeto no es de su organización.
        self.client.force_login(self.ajeno)
        url = self.url("cambiar_rol", self.m_acceso.pk, organizacion=self.rock)
        self.assertEqual(self.client.post(url, {"rol": "organizador"}).status_code, 404)
        self.m_acceso.refresh_from_db()
        self.assertEqual(self.m_acceso.rol, Membresia.Rol.ACCESO)

    def test_personal_de_acceso(self):
        self.client.force_login(self.acceso)
        respuesta = self.client.get(self.url("panel_organizacion"))
        self.assertEqual(respuesta.status_code, 200)
        self.assertNotContains(respuesta, self.url("miembros"))  # el menú no lo muestra
        self.assertEqual(self.client.get(self.url("miembros")).status_code, 403)
        self.assertEqual(self.client.get(self.url("invitar")).status_code, 403)
        for url in self.vistas_post():
            self.assertEqual(self.client.post(url, {"rol": "organizador"}).status_code, 403)

    def test_organizador_que_no_es_dueno(self):
        self.client.force_login(self.organizador)
        respuesta = self.client.get(self.url("miembros"))
        self.assertEqual(respuesta.status_code, 200)
        self.assertNotContains(respuesta, self.url("invitar"))
        self.assertEqual(self.client.get(self.url("invitar")).status_code, 403)
        for url in self.vistas_post():
            self.assertEqual(self.client.post(url, {"rol": "organizador"}).status_code, 403)
        self.assertTrue(Membresia.objects.filter(pk=self.m_acceso.pk).exists())

    def test_duena(self):
        self.client.force_login(self.duena)
        for url in self.vistas_get():
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertContains(self.client.get(self.url("miembros")), self.url("invitar"))

    def test_roles_distintos_en_dos_organizaciones(self):
        # organizador en el Foro, personal de acceso en Rock Norte
        Membresia.objects.create(
            usuario=self.organizador, organizacion=self.rock, rol=Membresia.Rol.ACCESO
        )
        self.client.force_login(self.organizador)
        self.assertEqual(self.client.get(self.url("miembros")).status_code, 200)
        url_rock = self.url("miembros", organizacion=self.rock)
        self.assertEqual(self.client.get(url_rock).status_code, 403)
        respuesta = self.client.get(reverse("mis_organizaciones"))
        self.assertContains(respuesta, "Foro Laguna")
        self.assertContains(respuesta, "Rock Norte")

    def test_mis_organizaciones_solo_muestra_las_propias(self):
        self.client.force_login(self.acceso)
        respuesta = self.client.get(reverse("mis_organizaciones"))
        self.assertContains(respuesta, "Foro Laguna")
        self.assertNotContains(respuesta, "Rock Norte")


class PruebasMiembros(DatosOrganizaciones):
    def test_cambiar_rol(self):
        self.client.force_login(self.duena)
        self.client.post(self.url("cambiar_rol", self.m_acceso.pk), {"rol": "organizador"})
        self.m_acceso.refresh_from_db()
        self.assertEqual(self.m_acceso.rol, Membresia.Rol.ORGANIZADOR)

    def test_rol_invalido(self):
        self.client.force_login(self.duena)
        self.client.post(self.url("cambiar_rol", self.m_acceso.pk), {"rol": "rey"})
        self.m_acceso.refresh_from_db()
        self.assertEqual(self.m_acceso.rol, Membresia.Rol.ACCESO)

    def test_la_duena_siempre_es_organizadora(self):
        propia = self.foro.membresias.get(usuario=self.duena)
        self.client.force_login(self.duena)
        self.client.post(self.url("cambiar_rol", propia.pk), {"rol": "acceso"})
        self.client.post(self.url("quitar_miembro", propia.pk))
        propia.refresh_from_db()
        self.assertEqual(propia.rol, Membresia.Rol.ORGANIZADOR)

    def test_quitar_miembro(self):
        self.client.force_login(self.duena)
        self.client.post(self.url("quitar_miembro", self.m_acceso.pk))
        self.assertFalse(Membresia.objects.filter(pk=self.m_acceso.pk).exists())
        self.client.force_login(self.acceso)
        self.assertEqual(self.client.get(self.url("panel_organizacion")).status_code, 404)


class PruebasInvitaciones(DatosOrganizaciones):
    def invitar(self, correo="nuevo@ejemplo.mx", rol="acceso"):
        self.client.force_login(self.duena)
        return self.client.post(self.url("invitar"), {"correo": correo, "rol": rol})

    def test_invitar_envia_correo_con_enlace(self):
        respuesta = self.invitar()
        self.assertRedirects(respuesta, self.url("miembros"))
        invitacion = Invitacion.objects.get()
        self.assertEqual(len(mail.outbox), 1)
        correo = mail.outbox[0]
        self.assertEqual(correo.to, ["nuevo@ejemplo.mx"])
        enlace = reverse("invitacion", args=[invitacion.pk])
        self.assertIn(enlace, correo.body)
        self.assertIn(enlace, correo.alternatives[0][0])

    def test_no_se_invita_dos_veces_ni_a_un_miembro(self):
        self.invitar()
        respuesta = self.invitar(correo="NUEVO@ejemplo.mx")
        self.assertContains(respuesta, "Ya hay una invitación pendiente")
        respuesta = self.invitar(correo="acceso@ejemplo.mx")
        self.assertContains(respuesta, "ya es miembro")
        self.assertEqual(Invitacion.objects.count(), 1)

    def crear_invitacion(self, correo="lector@ejemplo.mx", rol=Membresia.Rol.ACCESO):
        return Invitacion.objects.create(
            organizacion=self.foro, correo=correo, rol=rol, invitada_por=self.duena
        )

    def test_aceptar_crea_la_membresia_con_su_rol(self):
        invitacion = self.crear_invitacion()
        self.client.force_login(self.lector)
        respuesta = self.client.post(reverse("invitacion", args=[invitacion.pk]))
        self.assertRedirects(respuesta, self.url("panel_organizacion"))
        membresia = self.foro.membresias.get(usuario=self.lector)
        self.assertEqual(membresia.rol, Membresia.Rol.ACCESO)
        invitacion.refresh_from_db()
        self.assertEqual(invitacion.aceptada_por, self.lector)

    def test_el_enlace_sirve_una_sola_vez(self):
        invitacion = self.crear_invitacion()
        self.client.force_login(self.lector)
        url = reverse("invitacion", args=[invitacion.pk])
        self.client.post(url)
        # Lo quitan y vuelve a usar el mismo enlace
        self.foro.membresias.filter(usuario=self.lector).delete()
        respuesta = self.client.post(url, follow=True)
        self.assertContains(respuesta, "ya se usó")
        self.assertFalse(self.foro.membresias.filter(usuario=self.lector).exists())

    def test_otro_usuario_no_puede_usarla(self):
        invitacion = self.crear_invitacion()
        self.client.force_login(self.ajeno)
        respuesta = self.client.post(reverse("invitacion", args=[invitacion.pk]), follow=True)
        self.assertContains(respuesta, "Esta invitación es para lector@ejemplo.mx")
        self.assertFalse(self.foro.membresias.filter(usuario=self.ajeno).exists())

    def test_correo_sin_distinguir_mayusculas(self):
        invitacion = self.crear_invitacion(correo="LECTOR@Ejemplo.mx")
        self.client.force_login(self.lector)
        self.client.post(reverse("invitacion", args=[invitacion.pk]))
        self.assertTrue(self.foro.membresias.filter(usuario=self.lector).exists())

    def test_invitacion_vencida(self):
        invitacion = self.crear_invitacion()
        Invitacion.objects.filter(pk=invitacion.pk).update(
            creada=timezone.now() - VIGENCIA_INVITACION
        )
        self.client.force_login(self.lector)
        respuesta = self.client.post(reverse("invitacion", args=[invitacion.pk]), follow=True)
        self.assertContains(respuesta, "venció")
        self.assertFalse(self.foro.membresias.filter(usuario=self.lector).exists())

    def test_ya_es_miembro(self):
        invitacion = self.crear_invitacion(correo="acceso@ejemplo.mx")
        self.client.force_login(self.acceso)
        respuesta = self.client.get(reverse("invitacion", args=[invitacion.pk]))
        self.assertContains(respuesta, "Ya eres miembro")

    def test_anonimo_va_al_login(self):
        invitacion = self.crear_invitacion()
        url = reverse("invitacion", args=[invitacion.pk])
        respuesta = self.client.get(url)
        self.assertRedirects(respuesta, f"{reverse('account_login')}?next={url}")
