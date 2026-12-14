# eventos/forms.py
from django import forms

from .models import LETRAS_FILA, Evento, Sede, TipoBoleto

FORMATO_FECHA = "%Y-%m-%dT%H:%M"


def campo_fecha():
    return forms.DateTimeInput(attrs={"type": "datetime-local"}, format=FORMATO_FECHA)


class FormularioSede(forms.ModelForm):
    class Meta:
        model = Sede
        fields = ["nombre", "direccion", "ciudad"]

    def __init__(self, *args, organizacion, **kwargs):
        super().__init__(*args, **kwargs)
        self.organizacion = organizacion

    def clean_nombre(self):
        nombre = self.cleaned_data["nombre"]
        repetida = self.organizacion.sedes.filter(nombre__iexact=nombre)
        if self.instance.pk:
            repetida = repetida.exclude(pk=self.instance.pk)
        if repetida.exists():
            raise forms.ValidationError("Ya tienes una sede con ese nombre.")
        return nombre


class FormularioEvento(forms.ModelForm):
    class Meta:
        model = Evento
        fields = ["titulo", "descripcion", "sede", "inicio", "fin", "imagen"]
        widgets = {
            "descripcion": forms.Textarea(attrs={"rows": 4}),
            "inicio": campo_fecha(),
            "fin": campo_fecha(),
        }
        help_texts = {"imagen": "JPG o PNG, de máximo 3 MB. Se genera una miniatura."}

    def __init__(self, *args, organizacion, **kwargs):
        super().__init__(*args, **kwargs)
        # Solo las sedes de esta organización: una sede ajena no es una opción válida.
        self.fields["sede"].queryset = organizacion.sedes.all()


class FormularioTipoBoleto(forms.ModelForm):
    class Meta:
        model = TipoBoleto
        fields = [
            "nombre",
            "requiere_credencial",
            "cupo",
            "precio",
            "precio_preventa",
            "fin_preventa",
        ]
        widgets = {"fin_preventa": campo_fecha()}
        help_texts = {
            "precio_preventa": "Opcional. Debe ser menor que el precio normal.",
            "fin_preventa": "Al llegar esta fecha, el precio cambia solo al normal.",
        }

    def __init__(self, *args, evento, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.evento = evento  # para que clean() del modelo conozca el evento

    def clean_cupo(self):
        cupo = self.cleaned_data["cupo"]
        if self.instance.pk:
            asientos = self.instance.asientos.count()
            if asientos and cupo != asientos:
                raise forms.ValidationError(
                    f"Esta zona tiene {asientos} asientos numerados: el cupo debe ser {asientos}."
                )
        return cupo

    def clean_nombre(self):
        nombre = self.cleaned_data["nombre"]
        repetido = self.instance.evento.tipos_boleto.filter(nombre__iexact=nombre)
        if self.instance.pk:
            repetido = repetido.exclude(pk=self.instance.pk)
        if repetido.exists():
            raise forms.ValidationError("Este evento ya tiene un tipo de boleto con ese nombre.")
        return nombre


class FormularioAsientos(forms.Form):
    filas = forms.IntegerField(
        min_value=1, max_value=len(LETRAS_FILA), help_text="Se nombran A, B, C…"
    )
    por_fila = forms.IntegerField(label="Asientos por fila", min_value=1, max_value=40)


class FormularioCambioEstado(forms.Form):
    a = forms.ChoiceField(choices=Evento.Estado.choices)
    comentario = forms.CharField(max_length=300, required=False)
