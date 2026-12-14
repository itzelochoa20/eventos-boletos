# eventos/signals.py
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from organizaciones.models import Organizacion

from .cartelera import invalidar
from .models import CambioEstadoEvento, Evento, Sede, TipoBoleto


@receiver([post_save, post_delete], sender=Evento)
@receiver([post_save, post_delete], sender=TipoBoleto)
@receiver([post_save, post_delete], sender=Sede)
@receiver([post_save, post_delete], sender=Organizacion)
# El flujo de estados cambia el evento con update() (no manda post_save), pero
# siempre deja un renglón en el historial: con eso sabemos que cambió.
@receiver(post_save, sender=CambioEstadoEvento)
def cartelera_cambio(sender, **kwargs):
    """Lo que se ve en la cartelera cambió: la próxima visita la vuelve a calcular."""
    invalidar()
