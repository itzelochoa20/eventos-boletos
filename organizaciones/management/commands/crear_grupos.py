# organizaciones/management/commands/crear_grupos.py
from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

# Roles de la plataforma (los roles dentro de cada organización son membresías).
GRUPOS = {
    "Plataforma": [
        ("organizaciones", "aprobar_organizacion"),
        ("organizaciones", "view_organizacion"),
        ("organizaciones", "view_membresia"),
    ],
}


class Command(BaseCommand):
    help = "Crea los grupos de la plataforma con sus permisos. Se puede repetir."

    def handle(self, *args, **options):
        for nombre, permisos in GRUPOS.items():
            grupo, creado = Group.objects.get_or_create(name=nombre)
            encontrados = [
                Permission.objects.get(content_type__app_label=app, codename=codigo)
                for app, codigo in permisos
            ]
            grupo.permissions.set(encontrados)
            accion = "Creado" if creado else "Actualizado"
            self.stdout.write(
                self.style.SUCCESS(f"{accion}: {nombre} ({len(encontrados)} permisos)")
            )
