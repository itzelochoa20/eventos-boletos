# boletos/forms.py
from django import forms
from django.conf import settings
from django.core.validators import FileExtensionValidator
from PIL import Image

from .models import Compra

TAMANO_MAXIMO_CREDENCIAL = 2 * 1024 * 1024  # 2 MB
EXTENSIONES_CREDENCIAL = ["pdf", "jpg", "jpeg", "png"]


class FormularioCompra(forms.Form):
    metodo = forms.ChoiceField(
        label="Forma de pago",
        choices=Compra.Metodo.choices,
        initial=Compra.Metodo.TARJETA,
        widget=forms.RadioSelect,
    )
    credencial = forms.FileField(
        label="Credencial de estudiante",
        required=False,
        validators=[
            FileExtensionValidator(
                EXTENSIONES_CREDENCIAL, message="Sube la credencial en PDF, JPG o PNG."
            )
        ],
        help_text="PDF, JPG o PNG de máximo 2 MB. Solo la ve el organizador.",
    )

    def __init__(self, *args, tipos, **kwargs):
        super().__init__(*args, **kwargs)
        self.tipos = tipos
        for tipo in tipos:
            self.fields[self.nombre_campo(tipo)] = forms.IntegerField(
                label=tipo.nombre,
                min_value=0,
                max_value=settings.MAXIMO_BOLETOS_POR_EVENTO,
                initial=0,
                required=False,
            )
            tipo.campo = self[self.nombre_campo(tipo)]

    @staticmethod
    def nombre_campo(tipo):
        return f"tipo_{tipo.pk}"

    def clean_credencial(self):
        archivo = self.cleaned_data.get("credencial")
        if not archivo:
            return archivo
        if archivo.size > TAMANO_MAXIMO_CREDENCIAL:
            raise forms.ValidationError("La credencial no puede pesar más de 2 MB.")
        # La extensión se puede cambiar a mano: revisamos también el contenido.
        if archivo.name.lower().endswith(".pdf"):
            valido = archivo.read(5) == b"%PDF-"
        else:
            try:
                Image.open(archivo).verify()
                valido = True
            except Exception:
                valido = False
        archivo.seek(0)
        if not valido:
            raise forms.ValidationError("El archivo no es un PDF o una imagen válida.")
        return archivo

    def cantidades(self):
        return {
            tipo.pk: self.cleaned_data.get(self.nombre_campo(tipo)) or 0 for tipo in self.tipos
        }

    def clean(self):
        cleaned_data = super().clean()
        cantidades = self.cantidades()
        if not any(cantidades.values()):
            raise forms.ValidationError("Elige al menos un boleto.")
        pide_credencial = any(
            tipo.requiere_credencial and cantidades[tipo.pk] for tipo in self.tipos
        )
        if pide_credencial and not cleaned_data.get("credencial") and "credencial" not in self.errors:
            self.add_error(
                "credencial", "El boleto de estudiante requiere subir tu credencial vigente."
            )
        return cleaned_data
