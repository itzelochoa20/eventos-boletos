#!/usr/bin/env bash
# despliegue/respaldar.sh
# Respaldo diario de la Taquilla: base de datos, imágenes de eventos y credenciales.
# Se ejecuta con cron desde el servidor (ver el README). Guarda los respaldos fuera
# del proyecto y borra los de más de 7 días.
set -euo pipefail

PROYECTO=${PROYECTO:-/srv/eventos}
DESTINO=${DESTINO:-"$HOME/respaldos/eventos"}
FECHA=$(date +%F)

mkdir -p "$DESTINO"
chmod 700 "$DESTINO"  # los respaldos tienen datos personales
cd "$PROYECTO"

# -T: sin terminal de por medio, para que la salida llegue intacta al archivo.
docker compose exec -T db pg_dump -U postgres postgres | gzip > "$DESTINO/base-$FECHA.sql.gz"
docker compose exec -T web tar -czf - -C /code media privado > "$DESTINO/archivos-$FECHA.tar.gz"

# Un respaldo vacío es peor que ninguno: si pg_dump no escribió nada, falla.
[ "$(gzip -dc "$DESTINO/base-$FECHA.sql.gz" | head -c 1 | wc -c)" -eq 1 ]

find "$DESTINO" -name "*.gz" -mtime +7 -delete
echo "$(date '+%F %T') respaldo listo: $(du -sh "$DESTINO" | cut -f1) en total"
