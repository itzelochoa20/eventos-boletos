# Proyecto base

Punto de partida para el proyecto final de Desarrollo Web Full Stack II. Ya tiene resuelto lo que construiste en la Librería y que todos los proyectos necesitan, para que dediques la semana a las funciones de tu tema:

- Django 5.2 con PostgreSQL y Redis en Docker Compose.
- Usuario personalizado (`cuentas.UsuarioPersonalizado`) desde la primera migración.
- django-allauth: registro e ingreso con correo, confirmación obligatoria, cambio y reinicio de contraseña, límite de intentos y, opcionalmente, GitHub y Google.
- Correos propios en texto y HTML; servicio de correo configurable desde el `.env`.
- Bootstrap 5 y crispy-forms, con la barra de navegación, los mensajes y las páginas 403, 404 y 500.
- Configuración con environs: ningún secreto en el código.
- Barra de depuración en desarrollo y caché con Redis.
- Producción: `Dockerfile.prod` (Gunicorn, WhiteNoise, usuario sin privilegios), `compose.prod.yaml` y ajustes de HTTPS.
- 17 pruebas que pasan, ejecutadas en GitHub Actions con cada `git push`.

## Primeros pasos

1. Descarga `proyecto-base.tgz` de la plataforma, descomprímelo (funciona igual en Linux, macOS y en la terminal de Windows) y cámbiale el nombre a la carpeta. Antes de modificar nada, haz el primer commit con el proyecto base tal como viene:

   ```
   $ tar -xzf proyecto-base.tgz
   $ mv proyecto-base mi-proyecto
   $ cd mi-proyecto
   $ git init
   $ git add .
   $ git commit -m "Proyecto base"
   ```

   En GitHub crea un repositorio **privado** y vacío (sin README ni `.gitignore`) y súbelo:

   ```
   $ git remote add origin https://github.com/tu-usuario/mi-proyecto.git
   $ git branch -M main
   $ git push -u origin main
   ```

   Un solo repositorio por equipo. En **Settings → Collaborators**, agrega a tus compañeros y al profesor.
2. Cambia el nombre del sitio: busca `Mi proyecto` en todo el proyecto (en VS Code, Ctrl + Shift + F) y reemplázalo por el nombre de tu aplicación.
3. Crea tu `.env` y genera una clave secreta:

   ```
   $ cp .env.ejemplo .env
   $ python3 -c "import secrets; print(secrets.token_urlsafe(50))"
   ```

   Pega la clave en `SECRET_KEY`. Si tu Librería sigue corriendo en el puerto 8000, detenla con `docker compose down` o cambia `PUERTO` en el `.env`.
4. Arranca, crea las tablas y el superusuario, y corre las pruebas:

   ```
   $ docker compose up -d --build
   $ docker compose exec web python manage.py migrate
   $ docker compose exec web python manage.py createsuperuser
   $ docker compose exec web python manage.py test
   ```

5. Abre http://127.0.0.1:8000/. Los correos (confirmación, reinicio) aparecen en `docker compose logs web` hasta que configures el servicio de correo.

### Pruebas automáticas

Cada `git push` ejecuta en GitHub Actions lo mismo que hará el profesor: crea el `.env` a partir de `.env.ejemplo`, construye con Docker Compose, aplica las migraciones, revisa que no falten migraciones y corre las pruebas. El resultado aparece como una palomita verde (o una cruz roja) junto al último commit, y el detalle en la pestaña **Actions** de tu repositorio. Si sale en rojo, abre el paso que falló para ver el error.

Por eso, toda variable nueva que necesite tu proyecto debe estar en `.env.ejemplo`, con un valor que sirva para desarrollo.

Para un paquete nuevo: instálalo en un entorno virtual, actualiza `requirements.txt` con `pip freeze` y reconstruye con `docker compose up -d --build`, como en el tema 3.5.

## Tu primera app

```
$ docker compose exec web python manage.py startapp citas
```

1. Agrega `"citas"` a `INSTALLED_APPS`, en "Apps locales".
2. Crea `citas/urls.py` e inclúyelo en `config/urls.py`, antes de la línea de `paginas.urls`:

   ```python
   path("citas/", include("citas.urls")),
   ```

3. Las plantillas van en `plantillas/citas/` y extienden `_base.html`. Los enlaces del menú van en `plantillas/_base.html`, en la lista marcada.
4. Registra tus modelos en `citas/admin.py`.

### Permisos y su prueba

Ocultar un botón no protege nada. Protege cada vista con un permiso (o con `UserPassesTestMixin` para reglas como "solo el dueño") y pruébalo:

```python
# citas/views.py
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.views.generic import CreateView

from .models import Servicio


class VistaNuevoServicio(LoginRequiredMixin, PermissionRequiredMixin, CreateView):
    model = Servicio
    fields = ["nombre", "duracion", "precio"]
    permission_required = "citas.add_servicio"
```

```python
# citas/tests.py
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import TestCase
from django.urls import reverse


class PruebasPermisos(TestCase):
    @classmethod
    def setUpTestData(cls):
        Usuario = get_user_model()
        cls.cliente = Usuario.objects.create_user(
            username="cliente", email="cliente@ejemplo.mx", password="Clave-segura-2026"
        )
        cls.personal = Usuario.objects.create_user(
            username="personal", email="personal@ejemplo.mx", password="Clave-segura-2026"
        )
        grupo = Group.objects.create(name="Personal")
        grupo.permissions.add(Permission.objects.get(codename="add_servicio"))
        cls.personal.groups.add(grupo)

    def test_cliente_no_agrega_servicios(self):
        self.client.force_login(self.cliente)
        respuesta = self.client.get(reverse("nuevo_servicio"))
        self.assertEqual(respuesta.status_code, 403)

    def test_personal_agrega_servicios(self):
        self.client.force_login(self.personal)
        respuesta = self.client.get(reverse("nuevo_servicio"))
        self.assertEqual(respuesta.status_code, 200)
```

Los grupos de tu proyecto créalos en el sitio de administración, tanto en tu computadora como en el servidor.

### Imágenes y archivos

`MEDIA_URL`, `MEDIA_ROOT` y Pillow ya están configurados. Agrega el `ImageField` o `FileField` a tu modelo, con `upload_to` y un validador de tamaño, y usa `enctype="multipart/form-data"` en el formulario (tema 4.5).

## Publicación

Sigue el tema 4.11 con estos cambios:

1. **DNS:** agrega a tu zona el registro de tu proyecto, por ejemplo `citas IN A <ip-de-tu-servidor>`.
2. **Carpeta:** `/srv/<tu-proyecto>`, con su propio `sftp.json` (`remotePath`), igual que la Librería.
3. **Puertos:** `compose.prod.yaml` usa `127.0.0.1:8020` para Django y `127.0.0.1:8021` para los archivos subidos, para no chocar con la Librería (8010 y 8011). Si ya los usas, cámbialos con `PUERTO_WEB` y `PUERTO_MEDIA` en el `.env`.
4. **.env del servidor:** como el de la Librería, con `COMPOSE_FILE=compose.prod.yaml`, `DEBUG=False`, claves nuevas, tu `ALLOWED_HOSTS` y `CSRF_TRUSTED_ORIGINS`, `ALLAUTH_TRUSTED_PROXY_COUNT=1`, `ADMIN_URL`, `ADMINS` y el correo de OCI. Luego `chmod 600 .env`.
5. **Arranque:** `docker compose up -d --build`, `migrate` y `createsuperuser`.
6. **Nginx:** `/etc/nginx/conf.d/<tu-proyecto>.conf`:

   ```nginx
   server {
       listen 80;
       server_name citas.tu-zona;

       client_max_body_size 3M;

       location /media/ {
           proxy_pass http://127.0.0.1:8021;
       }

       location / {
           proxy_pass http://127.0.0.1:8020;
           proxy_set_header Host $host;
           proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
           proxy_set_header X-Forwarded-Proto $scheme;
       }
   }
   ```

   `sudo nginx -t`, `sudo systemctl reload nginx` y `sudo certbot --nginx -d citas.tu-zona`.
7. **HTTPS:** activa en el `.env` `SECURE_SSL_REDIRECT`, `SECURE_HSTS_SECONDS`, `SESSION_COOKIE_SECURE` y `CSRF_COOKIE_SECURE`, aplica con `docker compose up -d` y revisa con `docker compose exec web python manage.py check --deploy` (solo deben quedar W005 y W021).

Cada actualización: pruebas, commit y push en tu computadora; sincroniza por SFTP; en el servidor, `docker compose up -d --build` y `migrate`.

## Antes de exponer

- Comprueba que el último commit tiene la palomita verde de GitHub Actions.
- Revisa todo en el sitio publicado, con un usuario de cada rol y datos de ejemplo con imágenes.
- Repasa la rúbrica del proyecto.
