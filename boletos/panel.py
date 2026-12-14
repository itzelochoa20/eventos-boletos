# boletos/panel.py
"""Indicadores del panel de la organización. Todo se calcula en la base de datos
con annotate/aggregate: unas cuantas consultas, sin importar cuántas ventas haya."""
from datetime import datetime, time, timedelta

from django import forms
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from accesos.models import RegistroAcceso
from eventos.models import Evento, TipoBoleto

from .models import Boleto, Compra

DIAS_POR_DEFECTO = 30
DIAS_MAXIMOS = 366


class FormularioPeriodo(forms.Form):
    desde = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    hasta = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    evento = forms.ModelChoiceField(
        queryset=Evento.objects.none(), required=False, empty_label="Todos los eventos",
        to_field_name="pk",
    )

    def __init__(self, *args, organizacion, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["evento"].queryset = organizacion.eventos.order_by("-inicio")
        self.fields["evento"].widget.attrs["class"] = "form-select"

    @staticmethod
    def inicial():
        hoy = timezone.localdate()
        return {"desde": hoy - timedelta(days=DIAS_POR_DEFECTO - 1), "hasta": hoy}

    def clean(self):
        cleaned_data = super().clean()
        desde, hasta = cleaned_data.get("desde"), cleaned_data.get("hasta")
        if desde and hasta:
            if hasta < desde:
                self.add_error("hasta", "Debe ser igual o posterior a «desde».")
            elif (hasta - desde).days >= DIAS_MAXIMOS:
                self.add_error("hasta", "El periodo puede ser de máximo un año.")
        return cleaned_data


def limites(desde, hasta):
    """Del primer instante de `desde` al primero del día después de `hasta`, en hora local."""
    zona = timezone.get_current_timezone()
    inicio = timezone.make_aware(datetime.combine(desde, time.min), zona)
    fin = timezone.make_aware(datetime.combine(hasta + timedelta(days=1), time.min), zona)
    return inicio, fin


def indicadores(organizacion, desde, hasta, evento=None):
    inicio, fin = limites(desde, hasta)
    en_periodo = Q(compra__estado=Compra.Estado.PAGADA, compra__pagada_en__gte=inicio,
                   compra__pagada_en__lt=fin)
    alcance = Q(compra__evento__organizacion=organizacion)
    if evento:
        alcance &= Q(compra__evento=evento)
    vendidos = Boleto.objects.filter(alcance, en_periodo)

    totales = vendidos.aggregate(
        boletos=Count("pk"),
        compras=Count("compra", distinct=True),
        ingresos=Sum("precio"),
        descuentos=Sum("descuento"),
    )
    reembolsos = Compra.objects.filter(
        evento__organizacion=organizacion, estado=Compra.Estado.REEMBOLSADA,
        creada__gte=inicio, creada__lt=fin, **({"evento": evento} if evento else {}),
    ).count()

    por_dia = list(
        vendidos.annotate(dia=TruncDate("compra__pagada_en"))
        .values("dia")
        .annotate(boletos=Count("pk"), compras=Count("compra", distinct=True),
                  ingresos=Sum("precio"))
        .order_by("dia")
    )
    maximo = max((fila["ingresos"] for fila in por_dia), default=0) or 1
    for fila in por_dia:
        fila["porcentaje"] = round(fila["ingresos"] * 100 / maximo)

    filtro_tipo = Q(boletos__compra__estado=Compra.Estado.PAGADA,
                    boletos__compra__pagada_en__gte=inicio, boletos__compra__pagada_en__lt=fin)
    tipos = TipoBoleto.objects.filter(evento__organizacion=organizacion)
    if evento:
        tipos = tipos.filter(evento=evento)
    por_tipo = list(
        tipos.annotate(
            vendidos=Count("boletos", filter=filtro_tipo),
            ingresos=Sum("boletos__precio", filter=filtro_tipo),
        )
        .filter(vendidos__gt=0)
        .select_related("evento")
        .order_by("evento__inicio", "-ingresos")
    )

    return {
        "totales": totales,
        "reembolsos": reembolsos,
        "por_dia": por_dia,
        "por_tipo": por_tipo,
        "asistencia": asistencia(organizacion, inicio, fin, evento),
    }


def asistencia(organizacion, inicio, fin, evento=None):
    """Asistencia real de los eventos del periodo: boletos pagados contra los que entraron."""
    eventos = organizacion.eventos.exclude(estado=Evento.Estado.BORRADOR)
    eventos = eventos.filter(pk=evento.pk) if evento else eventos.filter(
        inicio__gte=inicio, inicio__lt=fin
    )
    # Dos conteos separados por consulta para que un JOIN no multiplique al otro.
    pagados = dict(
        Boleto.objects.filter(tipo__evento__in=eventos, compra__estado=Compra.Estado.PAGADA)
        .values_list("tipo__evento")
        .annotate(n=Count("pk"))
    )
    entraron = dict(
        RegistroAcceso.objects.filter(evento__in=eventos, resultado=RegistroAcceso.Resultado.ACEPTADO)
        .values_list("evento")
        .annotate(n=Count("pk"))
    )
    filas = []
    for ev in eventos.order_by("inicio"):
        vendidos, dentro = pagados.get(ev.pk, 0), entraron.get(ev.pk, 0)
        filas.append({
            "evento": ev, "vendidos": vendidos, "entraron": dentro,
            "porcentaje": round(dentro * 100 / vendidos) if vendidos else 0,
        })
    return filas
