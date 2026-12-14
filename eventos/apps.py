from django.apps import AppConfig


class EventosConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "eventos"

    def ready(self):
        from . import signals  # noqa: F401  registra las señales de la caché
