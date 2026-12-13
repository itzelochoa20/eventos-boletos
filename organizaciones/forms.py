# organizaciones/forms.py
from django import forms

from .models import Invitacion, Membresia, Organizacion


class FormularioOrganizacion(forms.ModelForm):
    class Meta:
        model = Organizacion
        fields = ["nombre", "descripcion"]
        widgets = {"descripcion": forms.Textarea(attrs={"rows": 3})}
        help_texts = {"nombre": "Por ejemplo, Foro Cultural Laguna."}


class FormularioInvitacion(forms.Form):
    correo = forms.EmailField(label="Correo de la persona")
    rol = forms.ChoiceField(label="Rol", choices=Membresia.Rol.choices)

    def __init__(self, *args, organizacion, **kwargs):
        super().__init__(*args, **kwargs)
        self.organizacion = organizacion

    def clean_correo(self):
        correo = self.cleaned_data["correo"].lower()
        if self.organizacion.membresias.filter(usuario__email__iexact=correo).exists():
            raise forms.ValidationError("Esa persona ya es miembro de la organización.")
        if Invitacion.objects.filter(
            organizacion=self.organizacion,
            correo__iexact=correo,
            fecha_aceptada__isnull=True,
        ).exists():
            raise forms.ValidationError("Ya hay una invitación pendiente para ese correo.")
        return correo


class FormularioRol(forms.Form):
    rol = forms.ChoiceField(choices=Membresia.Rol.choices)
