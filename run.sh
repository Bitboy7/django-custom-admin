#!/usr/bin/env bash
# =============================================================================
# run.sh — Prepara y arranca el proyecto en macOS o Linux.
#
#   1. Verifica/instala Python 3.12+ y librerías de sistema (mysqlclient).
#   2. Crea el entorno virtual ./venv e instala requirements.txt.
#   3. Genera .env de desarrollo si no existe.
#   4. Asegura una base MySQL disponible (Docker, Homebrew o la ya configurada).
#   5. Aplica migraciones y arranca runserver + worker OCR + servidor MCP.
#
# Uso:
#   ./run.sh              # todo el flujo
#   ./run.sh --yes        # no pregunta (acepta instalaciones)
#   ./run.sh --no-ocr     # no arranca el worker OCR
#   ./run.sh --no-mcp     # no arranca el servidor MCP de reportes
#   ./run.sh --setup-only # prepara todo pero no arranca el servidor
#   ./run.sh --full       # fuerza la preparación completa aunque ya esté lista
#   PORT=8001 ./run.sh    # otro puerto
#
# Si ./venv, .env y requirements.txt ya están instalados, salta la instalación
# (pasos 1–3 y el chequeo de superusuario) y sólo verifica MySQL, migra y arranca.
#
# El servidor MCP (asistente de datos) arranca en 127.0.0.1:$MCP_HTTP_PORT si .env
# trae MCP_HTTP_TOKEN y MCP_DB_PASSWORD. Si el usuario mcp_readonly no existe, se
# crea con SELECT sobre las tablas de mcp_server/allowlist.py (requiere que DB_USER
# pueda crear usuarios; si no, corre scripts/create_mcp_readonly_user.sql como root).
# =============================================================================
set -euo pipefail

cd "$(dirname "$0")"
PROJECT_DIR="$(pwd)"
VENV_DIR="$PROJECT_DIR/venv"
PORT="${PORT:-8000}"
ASSUME_YES=0
RUN_OCR=1
RUN_MCP=1
SETUP_ONLY=0
FORCE_FULL=0

for arg in "$@"; do
  case "$arg" in
    -y|--yes) ASSUME_YES=1 ;;
    --no-ocr) RUN_OCR=0 ;;
    --no-mcp) RUN_MCP=0 ;;
    --setup-only) SETUP_ONLY=1 ;;
    --full) FORCE_FULL=1 ;;
    -h|--help) sed -n '2,28p' "$0"; exit 0 ;;
    *) echo "Opción desconocida: $arg"; exit 1 ;;
  esac
done

# ---------- utilidades -------------------------------------------------------
c_info()  { printf '\033[1;34m[i]\033[0m %s\n' "$*"; }
c_ok()    { printf '\033[1;32m[✓]\033[0m %s\n' "$*"; }
c_warn()  { printf '\033[1;33m[!]\033[0m %s\n' "$*"; }
c_err()   { printf '\033[1;31m[x]\033[0m %s\n' "$*" >&2; }
die()     { c_err "$*"; exit 1; }
have()    { command -v "$1" >/dev/null 2>&1; }

confirm() {
  [[ $ASSUME_YES -eq 1 ]] && return 0
  [[ -t 0 ]] || return 1
  read -r -p "$1 [s/N] " ans
  [[ "$ans" =~ ^[sSyY] ]]
}

OS="$(uname -s)"
case "$OS" in
  Darwin) PLATFORM=mac ;;
  Linux)  PLATFORM=linux ;;
  *) die "Sistema no soportado: $OS (usa runserver.bat en Windows)" ;;
esac

SUDO=""
if [[ $PLATFORM == linux && $EUID -ne 0 ]] && have sudo; then SUDO="sudo"; fi

linux_pkg_install() {
  if have apt-get; then
    $SUDO apt-get update -y && $SUDO apt-get install -y "$@"
  elif have dnf; then
    $SUDO dnf install -y "$@"
  elif have pacman; then
    $SUDO pacman -Sy --noconfirm "$@"
  else
    die "No encontré apt/dnf/pacman. Instala manualmente: $*"
  fi
}

py_ok() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)' 2>/dev/null; }

file_hash() { local h; h="$(shasum -a 256 "$1" 2>/dev/null || sha256sum "$1")"; echo "${h%% *}"; }
req_stamp() { echo "$VENV_DIR/.$(basename "$1" .txt).sha"; }

# ¿Están instaladas todas las líneas del archivo de requisitos (default
# requirements.txt) en el venv? Rápido si el sello coincide; si no, lo comprueba
# con los metadatos instalados.
reqs_installed() {
  local file="${1:-requirements.txt}" py="$VENV_DIR/bin/python"
  local stamp hash; stamp="$(req_stamp "$file")"; hash="$(file_hash "$file")"
  [[ -x "$py" ]] && py_ok "$py" || return 1
  [[ -f "$stamp" && "$(cat "$stamp")" == "$hash" ]] && return 0
  "$py" - "$file" <<'PY' 2>/dev/null || return 1
import sys
from importlib.metadata import version, PackageNotFoundError
try:
    from packaging.requirements import Requirement
except ImportError:
    from pip._vendor.packaging.requirements import Requirement
for line in open(sys.argv[1], encoding="utf-8"):
    line = line.split("#", 1)[0].strip()
    if not line or line.startswith("-"):
        continue
    req = Requirement(line)
    if req.marker and not req.marker.evaluate():
        continue
    try:
        if not req.specifier.contains(version(req.name), prereleases=True):
            sys.exit(1)
    except PackageNotFoundError:
        sys.exit(1)
PY
  echo "$hash" > "$stamp"
}

FAST=0
if [[ $FORCE_FULL -eq 0 && -f .env ]] && reqs_installed; then
  FAST=1
  c_ok "Entorno ya preparado: se salta la instalación (usa --full para forzarla)"
fi

if [[ $FAST -eq 0 ]]; then
# ---------- 1. Python 3.12+ --------------------------------------------------

find_python() {
  local candidates=(python3.13 python3.12 python3)
  if [[ $PLATFORM == mac ]] && have brew; then
    local bp; bp="$(brew --prefix 2>/dev/null)"
    candidates=("$bp/bin/python3.13" "$bp/bin/python3.12" "${candidates[@]}")
  fi
  for c in "${candidates[@]}"; do
    if have "$c" && py_ok "$c"; then command -v "$c"; return 0; fi
  done
  return 1
}

if [[ -x "$VENV_DIR/bin/python" ]] && py_ok "$VENV_DIR/bin/python"; then
  PYTHON="$VENV_DIR/bin/python"
elif PYTHON="$(find_python)"; then
  :
else
  c_warn "No se encontró Python 3.12+."
  confirm "¿Instalar Python 3.12?" || die "Se requiere Python 3.12+."
  if [[ $PLATFORM == mac ]]; then
    have brew || die "Instala Homebrew primero: https://brew.sh"
    brew install python@3.12
  else
    if have apt-get; then
      linux_pkg_install python3.12 python3.12-venv python3.12-dev \
        || die "Tu distro no trae python3.12; agrega el PPA deadsnakes o usa pyenv."
    else
      linux_pkg_install python3.12 || linux_pkg_install python3
    fi
  fi
  PYTHON="$(find_python)" || die "Python 3.12+ sigue sin estar disponible."
fi
c_ok "Python: $("$PYTHON" --version) ($PYTHON)"

# ---------- 2. Dependencias de sistema (mysqlclient) -------------------------
if [[ $PLATFORM == mac ]]; then
  have brew || die "Instala Homebrew primero: https://brew.sh"
  missing=()
  brew list --versions mysql-client >/dev/null 2>&1 || missing+=(mysql-client)
  have pkg-config || missing+=(pkg-config)
  if (( ${#missing[@]} )); then
    c_info "Instalando con Homebrew: ${missing[*]}"
    brew install "${missing[@]}"
  fi
  MYSQL_CLIENT_PREFIX="$(brew --prefix mysql-client)"
  export PKG_CONFIG_PATH="$MYSQL_CLIENT_PREFIX/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
  export PATH="$MYSQL_CLIENT_PREFIX/bin:$PATH"
else
  if ! pkg-config --exists mysqlclient 2>/dev/null && ! pkg-config --exists mariadb 2>/dev/null; then
    c_info "Instalando librerías de sistema para mysqlclient…"
    if have apt-get; then
      linux_pkg_install build-essential pkg-config python3-dev default-libmysqlclient-dev
    elif have dnf; then
      linux_pkg_install gcc pkgconf-pkg-config python3-devel mysql-devel
    elif have pacman; then
      linux_pkg_install base-devel pkgconf mariadb-libs
    fi
  fi
fi
c_ok "Librerías de sistema listas"

# ---------- 3. Entorno virtual + requirements --------------------------------
if [[ ! -x "$VENV_DIR/bin/python" ]] || ! py_ok "$VENV_DIR/bin/python"; then
  c_info "Creando entorno virtual en ./venv"
  rm -rf "$VENV_DIR"
  "$PYTHON" -m venv "$VENV_DIR"
fi
# shellcheck disable=SC1091
source "$VENV_DIR/bin/activate"

if [[ $FORCE_FULL -eq 1 ]] || ! reqs_installed; then
  c_info "Instalando dependencias de requirements.txt (puede tardar varios minutos)…"
  python -m pip install --upgrade pip setuptools wheel
  python -m pip install -r requirements.txt
  file_hash requirements.txt > "$(req_stamp requirements.txt)"
  c_ok "Dependencias instaladas"
else
  c_ok "Dependencias al día (requirements.txt sin cambios)"
fi
fi  # FAST

# shellcheck disable=SC1091
source "$VENV_DIR/bin/activate"

# ---------- 4. .env ----------------------------------------------------------
if [[ ! -f .env ]]; then
  c_info "Creando .env de desarrollo"
  SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(50))')"
  cat > .env <<EOF
# Generado por run.sh para desarrollo local. Ver .env-example para todas las opciones.
SECRET_KEY=$SECRET
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1
CSRF_TRUSTED_ORIGINS=http://localhost:$PORT,http://127.0.0.1:$PORT

DB_NAME=agricola_dev
DB_USER=dev_user
DB_PASSWORD=dev_password
DB_HOST=127.0.0.1
DB_PORT=3306
DB_ROOT_PASSWORD=root_password

# REDIS_URL=redis://127.0.0.1:6379/1   # sin esto se usa caché en memoria
# GOOGLE_API_KEY=
EOF
  ENV_CREATED=1
else
  ENV_CREATED=0
fi

env_get() { grep -E "^$1=" .env | tail -n1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//'; }
env_set() {
  if grep -qE "^$1=" .env; then
    sed -i.bak -E "s|^$1=.*|$1=$2|" .env && rm -f .env.bak
  else
    echo "$1=$2" >> .env
  fi
}

# ---------- 5. Base de datos MySQL -------------------------------------------
db_check() {
  python - <<'PY' 2>/dev/null
import os, sys, MySQLdb
from dotenv import load_dotenv
load_dotenv(".env", override=True)
try:
    MySQLdb.connect(host=os.getenv("DB_HOST") or "127.0.0.1", port=int(os.getenv("DB_PORT") or 3306),
                    user=os.getenv("DB_USER"), passwd=os.getenv("DB_PASSWORD") or "",
                    db=os.getenv("DB_NAME"), connect_timeout=3).close()
except Exception as e:
    print(e, file=sys.stderr); sys.exit(1)
PY
}

wait_db() {
  local tries=${1:-30}
  for ((i = 1; i <= tries; i++)); do
    db_check && return 0
    sleep 2
  done
  return 1
}

if db_check; then
  c_ok "MySQL accesible ($(env_get DB_HOST):$(env_get DB_PORT)/$(env_get DB_NAME))"
else
  c_warn "No se pudo conectar a MySQL con los datos de .env."
  if have docker && docker info >/dev/null 2>&1; then
    c_info "Levantando MySQL y Redis con docker-compose.dev.yml"
    if docker compose version >/dev/null 2>&1; then DC="docker compose"; else DC="docker-compose"; fi
    $DC -f docker-compose.dev.yml up -d db redis
    env_set DB_HOST 127.0.0.1
    env_set DB_PORT 3307
    grep -qE '^REDIS_URL=' .env || env_set REDIS_URL redis://127.0.0.1:6379/1
    c_info "Esperando a MySQL…"
    wait_db 45 || die "MySQL (Docker) no respondió a tiempo."
  elif [[ $PLATFORM == mac ]] && confirm "¿Instalar/iniciar MySQL 8 local con Homebrew y crear la base?"; then
    brew list --versions mysql@8.0 >/dev/null 2>&1 || brew install mysql@8.0
    MYSQL_PREFIX="$(brew --prefix mysql@8.0)"
    brew services start mysql@8.0
    c_info "Esperando a MySQL…"
    for _ in $(seq 1 30); do "$MYSQL_PREFIX/bin/mysqladmin" -uroot ping >/dev/null 2>&1 && break; sleep 2; done
    DBN="$(env_get DB_NAME)"; DBU="$(env_get DB_USER)"; DBP="$(env_get DB_PASSWORD)"
    "$MYSQL_PREFIX/bin/mysql" -uroot <<SQL || die "No pude crear la base (¿root de MySQL tiene contraseña?)."
CREATE DATABASE IF NOT EXISTS \`$DBN\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS '$DBU'@'localhost' IDENTIFIED BY '$DBP';
CREATE USER IF NOT EXISTS '$DBU'@'127.0.0.1' IDENTIFIED BY '$DBP';
GRANT ALL PRIVILEGES ON \`$DBN\`.* TO '$DBU'@'localhost';
GRANT ALL PRIVILEGES ON \`$DBN\`.* TO '$DBU'@'127.0.0.1';
-- pytest crea test_<db>
GRANT ALL PRIVILEGES ON \`test_$DBN\`.* TO '$DBU'@'localhost';
GRANT ALL PRIVILEGES ON \`test_$DBN\`.* TO '$DBU'@'127.0.0.1';
FLUSH PRIVILEGES;
SQL
    env_set DB_HOST 127.0.0.1
    env_set DB_PORT 3306
    wait_db 15 || die "MySQL local sigue sin aceptar conexiones."
  else
    [[ $ENV_CREATED -eq 1 ]] && c_warn "Se generó .env con valores por defecto; ajústalos a tu servidor."
    die "Configura una base MySQL 8 (DB_* en .env), instala Docker, o en Linux: sudo apt install mysql-server."
  fi
  c_ok "MySQL listo"
fi

# ---------- 6. Migraciones y superusuario ------------------------------------
mkdir -p logs media   # settings.LOGGING escribe en logs/app.log
c_info "Aplicando migraciones…"
python manage.py migrate --noinput

if [[ $FAST -eq 0 && -d locale ]]; then
  python manage.py compilemessages >/dev/null 2>&1 || c_warn "compilemessages falló (¿falta gettext?). Se continúa."
fi

HAS_SUPERUSER=1
[[ $FAST -eq 1 ]] || HAS_SUPERUSER="$(python manage.py shell -c "from django.contrib.auth import get_user_model as g; print(int(g().objects.filter(is_superuser=True).exists()))" 2>/dev/null | tail -n1)"
if [[ "$HAS_SUPERUSER" != "1" ]]; then
  c_warn "No hay superusuario."
  if [[ -t 0 ]] && confirm "¿Crear uno ahora?"; then
    python manage.py createsuperuser
  else
    c_info "Créalo luego con: source venv/bin/activate && python manage.py createsuperuser"
  fi
fi

# ---------- 6b. Servidor MCP de reportes (solo lectura) ----------------------
MCP_READY=0
if [[ $RUN_MCP -eq 1 && -f requirements-mcp.txt ]]; then
  if [[ -z "$(env_get MCP_HTTP_TOKEN)" || -z "$(env_get MCP_DB_PASSWORD)" ]]; then
    c_warn "Servidor MCP omitido: faltan MCP_HTTP_TOKEN o MCP_DB_PASSWORD en .env (ver mcp_server/README.md)."
  else
    if ! reqs_installed requirements-mcp.txt; then
      c_info "Instalando dependencias del servidor MCP (requirements-mcp.txt)…"
      python -m pip install -r requirements-mcp.txt
      file_hash requirements-mcp.txt > "$(req_stamp requirements-mcp.txt)"
    fi
    # Comprueba (y si falta, crea) el usuario de solo lectura mcp_readonly.
    if MCP_MSG="$(python - <<'PY' 2>&1
import os, sys, MySQLdb
from dotenv import load_dotenv
from mcp_server.allowlist import ALLOWED_TABLES
load_dotenv(".env", override=True)
host = os.getenv("MCP_DB_HOST") or os.getenv("DB_HOST") or "127.0.0.1"
port = int(os.getenv("MCP_DB_PORT") or os.getenv("DB_PORT") or 3306)
name = os.getenv("MCP_DB_NAME") or os.getenv("DB_NAME")
user = os.getenv("MCP_DB_USER") or "mcp_readonly"
pw = os.getenv("MCP_DB_PASSWORD")
try:
    conn = MySQLdb.connect(host=host, port=port, user=user, passwd=pw, db=name, connect_timeout=3)
    faltan = []
    for t in ALLOWED_TABLES:  # tablas nuevas en la allowlist sin GRANT todavía
        try:
            conn.cursor().execute(f"SELECT 1 FROM `{t}` LIMIT 0")
        except MySQLdb.Error:
            faltan.append(t)
    conn.close()
    if not faltan:
        sys.exit(0)
except MySQLdb.OperationalError as e:
    if e.args[0] != 1045:  # sólo "Access denied" se arregla creando el usuario
        print(e); sys.exit(1)
try:
    c = MySQLdb.connect(host=os.getenv("DB_HOST") or "127.0.0.1", port=int(os.getenv("DB_PORT") or 3306),
                        user=os.getenv("DB_USER"), passwd=os.getenv("DB_PASSWORD") or "", connect_timeout=3)
    cur = c.cursor()
    for h in ("localhost", "127.0.0.1", "%"):
        cur.execute("CREATE USER IF NOT EXISTS %s@%s IDENTIFIED BY %s", (user, h, pw))
        cur.execute("ALTER USER %s@%s IDENTIFIED BY %s", (user, h, pw))
        for t in ALLOWED_TABLES:
            cur.execute(f"GRANT SELECT ON `{name}`.`{t}` TO %s@%s", (user, h))
    c.close()
    print(f"usuario {user} actualizado: SELECT sobre {len(ALLOWED_TABLES)} tablas de {name}")
except Exception as e:
    print(f"no pude crear {user} con DB_USER ({e}); ejecuta scripts/create_mcp_readonly_user.sql como root")
    sys.exit(1)
PY
)"; then
      [[ -n "$MCP_MSG" ]] && c_ok "MCP: $MCP_MSG"
      MCP_READY=1
    else
      c_warn "Servidor MCP omitido: $MCP_MSG"
    fi
  fi
fi

if [[ $SETUP_ONLY -eq 1 ]]; then
  c_ok "Preparación terminada. Arranca con: ./run.sh"
  exit 0
fi

# ---------- 7. Arranque ------------------------------------------------------
OCR_PID=""
MCP_PID=""
cleanup() {
  [[ -n "$OCR_PID" ]] && kill "$OCR_PID" 2>/dev/null || true
  [[ -n "$MCP_PID" ]] && kill "$MCP_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

if [[ $RUN_OCR -eq 1 ]]; then
  c_info "Worker OCR en segundo plano (log: logs/ocr_worker.log)"
  python -u manage.py process_receipt_ocr --loop --sleep 2 > logs/ocr_worker.log 2>&1 &
  OCR_PID=$!
fi

if [[ $MCP_READY -eq 1 ]]; then
  MCP_PORT="$(env_get MCP_HTTP_PORT)"; MCP_PORT="${MCP_PORT:-8765}"
  if lsof -nP -iTCP:"$MCP_PORT" -sTCP:LISTEN >/dev/null 2>&1; then
    c_warn "El puerto $MCP_PORT ya está en uso: se asume un servidor MCP ya corriendo."
  else
    c_info "Servidor MCP en http://127.0.0.1:$MCP_PORT/mcp (log: logs/mcp_server.log)"
    # .env manda sobre variables viejas exportadas en la terminal (como en db_check).
    python -u -c "from dotenv import load_dotenv; load_dotenv('.env', override=True)
import os, runpy, sys; os.environ['MCP_HTTP_HOST'] = '127.0.0.1'
sys.argv = ['mcp_server', '--transport', 'http']; runpy.run_module('mcp_server', run_name='__main__')" \
      > logs/mcp_server.log 2>&1 &
    MCP_PID=$!
  fi
fi

URL="http://localhost:$PORT/es/admin/"
c_ok "Servidor en $URL  (Ctrl+C para detener)"
( sleep 3
  if [[ $PLATFORM == mac ]]; then open "$URL"
  elif have xdg-open; then xdg-open "$URL" >/dev/null 2>&1
  fi ) &

python manage.py runserver "0.0.0.0:$PORT"
