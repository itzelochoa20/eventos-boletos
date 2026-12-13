from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import resolve, reverse

from .views import VistaInicio


class PruebasInicio(TestCase):
    def setUp(self):
        self.respuesta = self.client.get(reverse("inicio"))

    def test_plantilla_inicio(self):
        self.assertEqual(self.respuesta.status_code, 200)
        self.assertTemplateUsed(self.respuesta, "inicio.html")
        self.assertTemplateUsed(self.respuesta, "_base.html")

    def test_url_inicio(self):
        vista = resolve("/")
        self.assertEqual(vista.func.view_class, VistaInicio)

    def test_menu_sin_sesion(self):
        self.assertContains(self.respuesta, reverse("account_login"))
        self.assertContains(self.respuesta, reverse("account_signup"))


@override_settings(ADMINS=[("Administración", "admin@ejemplo.mx")])
class PruebasErrores(TestCase):
    def test_pagina_404_propia(self):
        respuesta = self.client.get("/no-existe/")
        self.assertEqual(respuesta.status_code, 404)
        self.assertTemplateUsed(respuesta, "404.html")
        self.assertContains(respuesta, "No encontramos esa página", status_code=404)

    def test_error_500_muestra_pagina_y_avisa(self):
        self.client.raise_request_exception = False
        with patch.object(
            VistaInicio, "get_context_data", side_effect=RuntimeError("falla de prueba")
        ):
            respuesta = self.client.get(reverse("inicio"))
        self.assertContains(respuesta, "Algo salió mal", status_code=500)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("falla de prueba", mail.outbox[0].body)
