#!/bin/bash

# Entrypoint específico para Railway.app
set -e

echo "Iniciando configuración..."

# Instalar dependencias si no están instaladas
echo "Verificando e instalando dependencias... 📦 "
pip install -r requirements.txt

# Esperar un poco para asegurar que todo esté listo
echo "Esperando inicialización..."
sleep 5

# Verificar la configuración de Django
echo "Verificando configuración de Django..."
python manage.py check --deploy --settings=app.settings || echo "⚠️ Advertencias de configuración detectadas, continuando..."

# Ejecutar migraciones de forma más robusta
echo "Ejecutando migraciones..."
python manage.py migrate --fake-initial || python manage.py migrate --run-syncdb || echo "⚠️ Error en migraciones, continuando..."
python manage.py makemigrations || echo "⚠️ Error al crear migraciones, continuando..."
python manage.py migrate ventas  
# Crear superusuario si no existe (de forma más segura)
echo "Verificando superusuario..."
python manage.py shell -c "
import os
from django.contrib.auth import get_user_model
try:
    User = get_user_model()
    if not User.objects.filter(is_superuser=True).exists():
        print('Creando superusuario por defecto...')
        User.objects.create_superuser(
            os.environ.get('DJANGO_SUPERUSER_NAME'),
            os.environ.get('DJANGO_SUPERUSER_EMAIL'),
            os.environ.get('DJANGO_SUPERUSER_PASSWORD')
        )
        print(f'Superusuario creado: {os.environ.get(\"DJANGO_SUPERUSER_NAME\")}')
    else:
        print('Superusuario ya existe')
except Exception as e:
    print(f'Error al verificar/crear superusuario: {e}')
" || echo "⚠️ Error al configurar superusuario, continuando..."

# Configurar roles si no existen
echo "Configurando roles del sistema..."
python manage.py setup_roles --create-roles || echo "Los roles ya están configurados o hubo un error"

# Recopilar archivos estáticos
echo "Recopilando archivos estáticos... 📦 "
python manage.py collectstatic --noinput --clear || echo "⚠️ Error al recopilar estáticos, continuando..."

# Compilar mensajes de traducción
echo "Compilando mensajes de traducción..."
python manage.py compilemessages || echo "⚠️ Error al compilar traducciones, continuando..."

echo "Configuración completada"

# El OCR se ejecuta en el mismo contenedor por defecto, por lo que la imagen se
# puede desplegar sin Docker Compose. En Compose se puede desactivar en `web`
# cuando se use un contenedor OCR dedicado.
OCR_WORKER_ENABLED=${OCR_WORKER:-true}
OCR_WORKER_SLEEP=${OCR_WORKER_SLEEP:-2}
OCR_WORKER_PID=""

case "${OCR_WORKER_ENABLED,,}" in
    1|true|yes|on)
        echo "Iniciando worker OCR (intervalo: ${OCR_WORKER_SLEEP}s)..."
        python manage.py process_receipt_ocr --loop --sleep "$OCR_WORKER_SLEEP" &
        OCR_WORKER_PID=$!
        ;;
    *)
        echo "Worker OCR desactivado (OCR_WORKER=${OCR_WORKER_ENABLED})."
        ;;
esac

# Servidor MCP de reportes (solo lectura) para el asistente de datos.
# Escucha solo en 127.0.0.1: no queda expuesto a Internet; Django lo consume en
# http://127.0.0.1:${MCP_HTTP_PORT}/mcp con el mismo MCP_HTTP_TOKEN.
# Requiere MCP_HTTP_TOKEN (>= 32 caracteres) y MCP_DB_PASSWORD (usuario
# mcp_readonly). MCP_SERVER=false lo desactiva (p. ej. si corre en otro servicio).
MCP_SERVER_ENABLED=${MCP_SERVER:-true}
MCP_SERVER_PID=""

run_mcp_server() {
    local child=""
    trap '[ -n "$child" ] && kill -TERM "$child" 2>/dev/null; wait "$child" 2>/dev/null; exit 0' TERM INT
    while true; do
        python -m mcp_server --transport http &
        child=$!
        wait "$child" || true
        echo "⚠️ El servidor MCP se detuvo; reiniciando en 5s..."
        sleep 5 &
        wait $!
    done
}

case "${MCP_SERVER_ENABLED,,}" in
    1|true|yes|on)
        if [ -z "${MCP_HTTP_TOKEN:-}" ] || [ -z "${MCP_DB_PASSWORD:-}" ]; then
            echo "⚠️ Servidor MCP no iniciado: faltan MCP_HTTP_TOKEN o MCP_DB_PASSWORD."
        else
            export MCP_HTTP_HOST=127.0.0.1
            export MCP_HTTP_PORT=${MCP_HTTP_PORT:-8765}
            echo "Iniciando servidor MCP en 127.0.0.1:${MCP_HTTP_PORT}..."
            run_mcp_server &
            MCP_SERVER_PID=$!
        fi
        ;;
    *)
        echo "Servidor MCP desactivado (MCP_SERVER=${MCP_SERVER_ENABLED})."
        ;;
esac

stop_children() {
    trap - TERM INT
    echo "Deteniendo procesos hijos..."
    if [ -n "$OCR_WORKER_PID" ]; then
        kill -TERM "$OCR_WORKER_PID" 2>/dev/null || true
    fi
    if [ -n "$MCP_SERVER_PID" ]; then
        kill -TERM "$MCP_SERVER_PID" 2>/dev/null || true
    fi
    if [ -n "${GUNICORN_PID:-}" ]; then
        kill -TERM "$GUNICORN_PID" 2>/dev/null || true
    fi
    wait 2>/dev/null || true
    exit 0
}

trap stop_children TERM INT

echo "Iniciando servidor..."

# Obtener el puerto de Railway o usar 8000 por defecto
PORT=${PORT:-8000}

# Ejecutar Gunicorn y mantener el entrypoint como PID 1 para reenviar señales
# tanto al servidor como al worker OCR.
gunicorn app.wsgi:application \
    --bind 0.0.0.0:$PORT \
    --workers 2 \
    --timeout 120 \
    --keep-alive 2 \
    --max-requests 1000 \
    --max-requests-jitter 100 \
    --access-logfile - \
    --error-logfile - \
    --log-level info &
GUNICORN_PID=$!

if wait "$GUNICORN_PID"; then
    GUNICORN_STATUS=0
else
    GUNICORN_STATUS=$?
fi

if [ -n "$OCR_WORKER_PID" ]; then
    kill -TERM "$OCR_WORKER_PID" 2>/dev/null || true
    wait "$OCR_WORKER_PID" 2>/dev/null || true
fi

if [ -n "$MCP_SERVER_PID" ]; then
    kill -TERM "$MCP_SERVER_PID" 2>/dev/null || true
    wait "$MCP_SERVER_PID" 2>/dev/null || true
fi

exit "$GUNICORN_STATUS"
