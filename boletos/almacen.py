# boletos/almacen.py
import os

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible


@deconstructible
class AlmacenPrivado(FileSystemStorage):
    """Guarda archivos fuera de MEDIA_ROOT: no tienen URL pública.

    La carpeta se lee de settings en cada uso, así las pruebas pueden cambiarla
    con override_settings(ARCHIVOS_PRIVADOS=...).
    """

    @property
    def base_location(self):
        return settings.ARCHIVOS_PRIVADOS

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    def url(self, name):
        raise ValueError("Los archivos privados solo se descargan desde una vista con permisos.")
