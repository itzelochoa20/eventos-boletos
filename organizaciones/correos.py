# organizaciones/correos.py
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string


def enviar_aviso(plantilla, contexto, destinatarios):
    """Envía un correo en texto y HTML.

    Usa tres plantillas: correos/<plantilla>_asunto.txt, correos/<plantilla>.txt
    y correos/<plantilla>.html.
    """
    asunto = render_to_string(f"correos/{plantilla}_asunto.txt", contexto)
    asunto = settings.EMAIL_SUBJECT_PREFIX + " ".join(asunto.split())
    texto = render_to_string(f"correos/{plantilla}.txt", contexto)
    html = render_to_string(f"correos/{plantilla}.html", contexto)
    correo = EmailMultiAlternatives(asunto, texto, None, list(destinatarios))
    correo.attach_alternative(html, "text/html")
    correo.send()
