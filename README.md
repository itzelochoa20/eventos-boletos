# Taquilla: eventos y boletos

Proyecto final de Desarrollo Web Full Stack II (tema 9, "Eventos y boletos"), con los módulos **+2 (códigos de descuento)** y **+3 (asientos numerados y transferencia de boletos)**.

Organizaciones que publican eventos con sus sedes y tipos de boleto; el público compra con tarjeta u OXXO por Stripe, recibe sus boletos con un código único y los presenta en la puerta, donde el personal de acceso los valida una sola vez.

Sitio publicado: **https://eventos.23130018.fs2.jcarlos19.com**

## Equipo

| Integrante | Parte del proyecto |
|---|---|
| _(nombre)_ | |
| _(nombre)_ | |
| _(nombre)_ | |

## Funciones

**Público**
- Cartelera con búsqueda sin acentos (título, descripción, sede, ciudad u organizador), filtros combinables por ciudad, fechas y precio máximo, orden por fecha o precio y paginación que conserva los filtros.
- Compra con tarjeta u OXXO (Stripe Checkout). Los lugares se apartan 10 minutos con tarjeta y lo que dura la ficha con OXXO; si el pago no llega, el lugar se libera solo.
- Máximo 6 boletos por persona y evento. Los boletos de estudiante piden una credencial (PDF, JPG o PNG) que solo ve la organización.
- Códigos de descuento por porcentaje o monto fijo, con vigencia, usos máximos y tipos de boleto a los que aplican.
- Elección de asiento en un mapa para las zonas numeradas.
- "Mis compras" y "Mis boletos"; transferencia de un boleto a otra cuenta, que cambia el código para que el anterior deje de servir.

**Organizaciones** (con aprobación de la plataforma)
- Miembros con rol de organizador o de personal de acceso, por invitación.
- Sedes, eventos con imagen y flujo de estados (borrador → publicado → acceso abierto → finalizado, o cancelado), tipos de boleto con preventa y zonas con asientos.
- Panel por periodo: ingresos, boletos, compras, descuentos, reembolsos, ventas por día y por tipo de boleto, y asistencia real (pagados contra los que entraron).
- Lista de ventas con filtros y búsqueda por correo, código de boleto o código de descuento.
- Control de acceso en la puerta: cada código se acepta una sola vez y cada intento queda registrado con su motivo.

## Decisiones técnicas

- **Sin sobreventa:** la compra bloquea los tipos de boleto, el código de descuento y los asientos con `select_for_update` dentro de una transacción. Hay pruebas con hilos que compran a la vez el último lugar.
- **Apartados que vencen solos:** un lugar cuenta contra el cupo si está pagado o si su apartado sigue vigente (`ocupa_cupo`), así que no hace falta una tarea programada para liberarlo. Si un pago llega tarde y ya no hay lugar, se reembolsa automáticamente.
- **Webhook de Stripe idempotente:** verifica la firma y guarda el id de cada evento; si Stripe lo reenvía, no se procesa dos veces.
- **Archivos privados:** las credenciales se guardan fuera de `MEDIA_ROOT`, en un volumen que el contenedor de archivos públicos no monta, y solo se descargan desde una vista con permisos.
- **Caché de la cartelera en Redis:** cada búsqueda se guarda con una clave versionada; las señales de eventos, tipos de boleto, sedes, organizaciones y cambios de estado suben la versión. La duración termina en el siguiente cambio por tiempo (fin de una preventa o de un evento), con un máximo de 10 minutos.
- **Sin N+1:** las páginas con listas usan `select_related`, `prefetch_related`, `annotate` y `Exists`, y las pruebas lo vigilan con `assertNumQueries`. Índices en los campos que se filtran: `Evento(estado, fin, inicio)`, `Compra(evento, estado)`, `Compra.pagada_en`, `Sede.ciudad` y `RegistroAcceso(evento, resultado)`.

## Modelo de datos

```mermaid
erDiagram
    Usuario ||--o{ Membresia : "pertenece"
    Organizacion ||--o{ Membresia : "tiene"
    Organizacion ||--o{ Invitacion : "envía"
    Organizacion ||--o{ Sede : "tiene"
    Organizacion ||--o{ Evento : "organiza"
    Organizacion ||--o{ CodigoDescuento : "ofrece"
    Sede ||--o{ Evento : "aloja"
    Evento ||--o{ TipoBoleto : "vende"
    Evento ||--o{ CambioEstadoEvento : "historial"
    TipoBoleto ||--o{ Asiento : "zona numerada"
    CodigoDescuento }o--o{ TipoBoleto : "aplica a"
    Usuario ||--o{ Compra : "hace"
    Evento ||--o{ Compra : "recibe"
    CodigoDescuento |o--o{ Compra : "se usa en"
    Compra ||--|{ Boleto : "incluye"
    TipoBoleto ||--o{ Boleto : "de tipo"
    Asiento |o--o{ Boleto : "ocupa"
    Usuario ||--o{ Boleto : "titular"
    Boleto ||--o{ Transferencia : "pasa de mano"
    Evento ||--o{ RegistroAcceso : "en la puerta"
    Boleto |o--o{ RegistroAcceso : "se presenta"

    Organizacion {
        string nombre
        slug slug
        string estado "pendiente, aprobada, rechazada"
    }
    Membresia {
        string rol "organizador, acceso"
    }
    Evento {
        uuid id
        string titulo
        datetime inicio
        datetime fin
        string estado "borrador, publicado, acceso, finalizado, cancelado"
        image imagen
    }
    TipoBoleto {
        string nombre
        int cupo
        decimal precio
        decimal precio_preventa
        datetime fin_preventa
        bool requiere_credencial
    }
    Asiento {
        string fila
        int numero
    }
    CodigoDescuento {
        string codigo
        string tipo "porcentaje, monto"
        decimal valor
        datetime valido_desde
        datetime valido_hasta
        int usos_maximos
    }
    Compra {
        uuid id
        string estado "apartada, ficha, pagada, cancelada, reembolsada"
        string metodo "tarjeta, oxxo"
        decimal total
        decimal descuento
        datetime apartado_hasta
        file credencial "privada"
        string stripe_sesion
    }
    Boleto {
        uuid id
        string codigo "único"
        decimal precio
        bool asiento_vendido
    }
    Transferencia {
        string codigo_anterior
        datetime fecha
    }
    RegistroAcceso {
        string codigo
        string resultado "aceptado o motivo de rechazo"
        datetime fecha
    }
```

`EventoStripe` (los ids de los eventos del webhook ya procesados) no tiene relaciones y no aparece en el diagrama.

## En tu computadora

```
cp .env.ejemplo .env
python3 -c "import secrets; print(secrets.token_urlsafe(50))"   # pégala en SECRET_KEY
docker compose up -d --build
docker compose exec web python manage.py migrate
docker compose exec web python manage.py crear_grupos
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py test
```

El sitio queda en http://127.0.0.1:8000/ (o el puerto de `PUERTO`). Los correos aparecen en `docker compose logs web`.

Para pagar con Stripe en modo de prueba, pon tu `STRIPE_SECRET_KEY` (`sk_test_...`) en el `.env` y copia el secreto del webhook que imprime:

```
docker compose run --rm stripe listen --print-secret
```

en `STRIPE_WEBHOOK_SECRET`. El servicio `stripe` de Compose reenvía los eventos a `/stripe/webhook/`.

## Publicar en el servidor

Sigue el tema 4.11 con estos datos. En la carpeta `despliegue/` están los archivos de Nginx y el script de respaldo.

1. **DNS:** en la zona `23130018.fs2.jcarlos19.com`, el registro `eventos IN A <ip-del-servidor>`; aumenta el serial, `named-checkzone` y `systemctl reload named`.
2. **Código:** `/srv/eventos`, sincronizado por SFTP. En el `ignore` del `sftp.json` van `.venv`, `.git`, `.env`, `media`, `privado` y `staticfiles`.
3. **`.env` del servidor** (`chmod 600 .env`), con claves nuevas:

   ```
   COMPOSE_FILE=compose.prod.yaml
   DEBUG=False
   SECRET_KEY=...
   ALLOWED_HOSTS=eventos.23130018.fs2.jcarlos19.com
   CSRF_TRUSTED_ORIGINS=https://eventos.23130018.fs2.jcarlos19.com
   URL_SITIO=https://eventos.23130018.fs2.jcarlos19.com
   POSTGRES_PASSWORD=...
   DATABASE_URL=postgres://postgres:...@db:5432/postgres
   CACHE_URL=redis://redis:6379/0
   ALLAUTH_TRUSTED_PROXY_COUNT=1
   ADMIN_URL=...
   ADMINS=...
   EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
   EMAIL_HOST=...
   EMAIL_HOST_USER=...
   EMAIL_HOST_PASSWORD='...'
   DEFAULT_FROM_EMAIL="Taquilla <no-responder@23130018.fs2.jcarlos19.com>"
   STRIPE_SECRET_KEY=sk_test_...
   STRIPE_WEBHOOK_SECRET=
   ```

4. **Arranque:** `docker compose up -d --build`, `migrate`, `crear_grupos` y `createsuperuser`. Django espera a que PostgreSQL y Redis pasen su healthcheck; `docker compose ps` debe mostrar `db` y `redis` como `healthy`.
5. **Nginx:** copia `despliegue/00-rechazar.conf` (si no lo tienes ya) y `despliegue/eventos.conf` a `/etc/nginx/conf.d/`, `sudo nginx -t`, `sudo systemctl reload nginx` y `sudo certbot --nginx -d eventos.23130018.fs2.jcarlos19.com`.
6. **HTTPS:** agrega al `.env` `SECURE_SSL_REDIRECT=True`, `SECURE_HSTS_SECONDS=3600`, `SESSION_COOKIE_SECURE=True` y `CSRF_COOKIE_SECURE=True`; `docker compose up -d` y `docker compose exec web python manage.py check --deploy` debe decir "no issues (2 silenced)". Las dos silenciadas son W005 y W021: el sitio es un subdominio del dominio del curso y no nos toca decidir por los demás.
7. **Stripe:** en el panel (modo de prueba), Desarrolladores → Webhooks, un destino con la URL `https://eventos.23130018.fs2.jcarlos19.com/stripe/webhook/` y los eventos `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed` y `checkout.session.expired`. Su secreto `whsec_...` va en `STRIPE_WEBHOOK_SECRET`; luego `docker compose up -d`.
8. **Correo:** `docker compose exec web python manage.py sendtestemail --admins` comprueba el envío y que los errores llegarán a `ADMINS`.
9. **Respaldo diario:**

   ```
   chmod +x /srv/eventos/despliegue/respaldar.sh
   /srv/eventos/despliegue/respaldar.sh        # el primero, a mano
   crontab -e
   ```

   y agrega la línea:

   ```
   30 3 * * * /srv/eventos/despliegue/respaldar.sh >> $HOME/respaldos/eventos.log 2>&1
   ```

   Cada noche a las 3:30 guarda en `~/respaldos/eventos/` la base (`pg_dump`) y los archivos (imágenes y credenciales), y borra los de más de 7 días. Los respaldos tienen datos personales: no van a GitHub. Para restaurar la base en una instalación nueva, antes de `migrate`:

   ```
   gunzip -c base-AAAA-MM-DD.sql.gz | docker compose exec -T db psql -U postgres postgres
   ```

**Actualizar:** pruebas, commit y push en tu computadora; SFTP; en el servidor `docker compose up -d --build` y `migrate`. Nunca `docker compose down -v`: borraría la base y los archivos.
