# accesos/urls.py
from django.urls import path

from .views import VistaAcceso

urlpatterns = [
    path("o/<slug:slug>/eventos/<uuid:pk>/acceso/", VistaAcceso.as_view(), name="acceso"),
]
