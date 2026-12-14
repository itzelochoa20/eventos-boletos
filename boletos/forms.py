# boletos/forms.py
import re

from django import forms
from django.conf import settings
from django.core.validators import FileExtensionValidator
from PIL import Image

from eventos.models import TipoBoleto

from .models import CodigoDescuento, Compra
from .servicios import usos_del_codigo

TAMANO_MAXIMO_CREDENCIAL = 2 * 1024 * 1024  # 2 MB
EXTENSIONES_CREDENCIAL = ["pdf", "jpg", "jpeg", "png"]


class FormularioCompra(forms.Form):
    metodo = forms.ChoiceField(
        label="Forma de pago",
        choices=Compra.Metodo.choices,
        initial=Compra.Metodo.TARJETA,
        widget=forms.RadioSelect,
    )
    codigo = forms.CharField(
        label="Código de descuento", max_length=20, required=False,
        widget=forms.TextInput(attrs={"autocomplete": "off", "class": "text-uppercase"}),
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

    asientos = forms.TypedMultipleChoiceField(coerce=int, required=False)

    def __init__(self, *args, tipos, **kwargs):
        super().__init__(*args, **kwargs)
        self.tipos = tipos
        # Zonas numeradas: se eligen asientos en la tabla; los ocupados no son opción.
        self.fields["asientos"].choices = [
            (asiento.pk, str(asiento))
            for tipo in tipos if getattr(tipo, "numerado", False)
            for _, fila in tipo.filas
            for asiento in fila
            if not asiento.ocupado
        ]
        elegidos = set(self.data.getlist("asientos")) if self.is_bound else set()
        for tipo in tipos:
            if getattr(tipo, "numerado", False):
                for _, fila in tipo.filas:
                    for asiento in fila:  # para no perder lo elegido si hay un error
                        asiento.elegido = str(asiento.pk) in elegidos
                continue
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
        """Boletos por tipo en las zonas sin numerar."""
        return {
            tipo.pk: self.cleaned_data.get(self.nombre_campo(tipo)) or 0
            for tipo in self.tipos
            if not getattr(tipo, "numerado", False)
        }

    def tipos_elegidos(self):
        elegidos = {pk for pk, n in self.cantidades().items() if n}
        asientos = set(self.cleaned_data.get("asientos") or [])
        for tipo in self.tipos:
            if getattr(tipo, "numerado", False) and any(
                asiento.pk in asientos for _, fila in tipo.filas for asiento in fila
            ):
                elegidos.add(tipo.pk)
        return elegidos

    def clean(self):
        cleaned_data = super().clean()
        elegidos = self.tipos_elegidos()
        if not elegidos and "asientos" not in self.errors:
            raise forms.ValidationError("Elige al menos un boleto.")
        pide_credencial = any(
            tipo.requiere_credencial and tipo.pk in elegidos for tipo in self.tipos
        )
        if pide_credencial and not cleaned_data.get("credencial") and "credencial" not in self.errors:
            self.add_error(
                "credencial", "El boleto de estudiante requiere subir tu credencial vigente."
            )
        return cleaned_data


FORMATO_FECHA = "%Y-%m-%dT%H:%M"


class FormularioDescuento(forms.ModelForm):
    class Meta:
        model = CodigoDescuento
        fields = [
            "codigo", "tipo", "valor", "valido_desde", "valido_hasta", "usos_maximos", "tipos",
            "activo",
        ]
        widgets = {
            "valido_desde": forms.DateTimeInput(attrs={"type": "datetime-local"}, format=FORMATO_FECHA),
            "valido_hasta": forms.DateTimeInput(attrs={"type": "datetime-local"}, format=FORMATO_FECHA),
            "tipos": forms.CheckboxSelectMultiple,
        }

    def __init__(self, *args, organizacion, **kwargs):
        super().__init__(*args, **kwargs)
        self.organizacion = organizacion
        # Solo tipos de boleto de los eventos de esta organización.
        self.fields["tipos"].queryset = (
            TipoBoleto.objects.filter(evento__organizacion=organizacion)
            .select_related("evento")
            .order_by("evento__inicio", "nombre")
        )
        self.fields["tipos"].label_from_instance = lambda t: f"{t.evento.titulo} · {t.nombre}"

    def clean_codigo(self):
        codigo = self.cleaned_data["codigo"].strip().upper()
        if not re.fullmatch(r"[A-Z0-9-]{3,20}", codigo):
            raise forms.ValidationError("Usa de 3 a 20 letras, números o guiones, sin espacios.")
        repetido = self.organizacion.codigos_descuento.filter(codigo__iexact=codigo)
        if self.instance.pk:
            repetido = repetido.exclude(pk=self.instance.pk)
        if repetido.exists():
            raise forms.ValidationError("Ya tienes un código igual.")
        return codigo

    def clean(self):
        cleaned_data = super().clean()
        tipo, valor = cleaned_data.get("tipo"), cleaned_data.get("valor")
        if valor is not None and valor <= 0:
            self.add_error("valor", "El descuento debe ser mayor que cero.")
        elif tipo == CodigoDescuento.Tipo.PORCENTAJE and valor is not None and valor > 100:
            self.add_error("valor", "Un porcentaje no puede pasar de 100.")
        desde, hasta = cleaned_data.get("valido_desde"), cleaned_data.get("valido_hasta")
        if desde and hasta and hasta <= desde:
            self.add_error("valido_hasta", "Debe terminar después de empezar.")
        usos = cleaned_data.get("usos_maximos")
        if self.instance.pk and usos is not None:
            ya_usado = usos_del_codigo(self.instance)
            if usos < ya_usado:
                self.add_error("usos_maximos", f"Ya se usó {ya_usado} veces; no puede ser menos.")
        if usos == 0:
            self.add_error("usos_maximos", "Debe permitir al menos un uso.")
        return cleaned_data


class FormularioTransferencia(forms.Form):
    correo = forms.EmailField(
        label="Correo de la persona que recibe el boleto",
        help_text="Debe tener cuenta en Taquilla. Al transferir, tu código deja de servir.",
    )
