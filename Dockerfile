# ========== STAGE 1: Build CSS con Node.js 20 Alpine ==========
FROM node:20-alpine AS node-builder

WORKDIR /build

# Instalar dependencias
COPY package*.json ./
RUN npm ci --omit=optional

# Copiar todo lo necesario para Tailwind
COPY . .

# Compilar CSS
RUN npm run build:css

# ========== STAGE 2: Python 3.12 + Gunicorn ==========
FROM python:3.12-slim

# Configurar variables de entorno para Python
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

# Instalar las dependencias del sistema necesarias
RUN apt-get update && apt-get install -y \
    gcc \
    libmariadb-dev \
    pkg-config \
    curl \
    gettext \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Crear usuario no privilegiado
RUN adduser --disabled-password --gecos '' appuser

# Establecer el directorio de trabajo en el contenedor
WORKDIR /app

# Copiar los archivos de requerimientos (app + servidor MCP de reportes)
COPY requirements.txt requirements-mcp.txt ./

# Instalar las dependencias de Python
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir Cython && \
    pip install --no-cache-dir -r requirements.txt -r requirements-mcp.txt && \
    pip install --no-cache-dir gunicorn

# Copiar el resto del código de la aplicación
COPY . .

# Copiar CSS compilado desde stage anterior (stage 1 usa WORKDIR /build)
COPY --from=node-builder /build/static/css/output.css ./static/css/output.css

# Los archivos persistentes viven en Cloudflare R2 en producción.
RUN mkdir -p /app/staticfiles /app/logs

# Dar permisos al script de entrada (ya copiado con COPY . .)
RUN chmod +x /app/entrypoint.sh

# Cambiar permisos ANTES de ejecutar collectstatic
RUN chown -R appuser:appuser /app

# Cambiar al usuario no privilegiado ANTES de ejecutar comandos de Django
USER appuser

# Exponer el puerto que usará la aplicación
EXPOSE 8000

# Comando para correr la aplicación en modo producción con Gunicorn
CMD ["/app/entrypoint.sh"]
