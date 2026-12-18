# Sistema de Gestión Empresarial — Agrícola de la Costa

<div align="center">
  <img src="static/img/logo-sm.png" alt="Logo Agrícola de la Costa" width="200">
  <p><em>ERP administrativo y financiero con inteligencia artificial para operaciones agrícolas</em></p>
</div>

---

## El problema que resolvemos

Agrícola de la Costa llevaba sus finanzas repartidas entre hojas de cálculo, facturas en PDF/XML, estados de cuenta bancarios y el portal del SAT. Eso provocaba:

- **Captura lenta y con errores**: cada gasto y cada factura se transcribía a mano.
- **Poca visibilidad**: saber cuánto se vendió, cuánto se gastó o cuánto debe un cliente, por sucursal o categoría, requería armar reportes a mano.
- **Cobranza difícil de seguir**: ventas, anticipos y pagos (en MXN y USD) no se cruzaban con los CFDI emitidos, así que los saldos de clientes no eran confiables.
- **Conciliación fiscal manual**: comparar lo registrado contra lo que el SAT tiene timbrado implicaba descargar y revisar XML uno por uno.
- **Control de acceso débil**: información financiera sensible sin permisos por rol ni registro de quién cambió qué.

### Lo resuelto hasta la fecha

- **Un solo sistema** para gastos, compras de fruta, ventas nacionales y de exportación, clientes, tesorería, capital e inversiones.
- **Menos captura manual**: facturas leídas con IA y comprobantes leídos por OCR.
- **Cuentas por cobrar confiables**: pagos, anticipos y estados de cuenta por cliente, con antigüedad de saldos y alertas de vencimiento.
- **Facturación conectada al SAT**: el Centro SAT descarga y valida CFDI con la e.firma, los importa por lote, los concilia contra las ventas y cuadra los totales contra el SAT.
- **Información a la mano**: panel de inicio, análisis de ventas, acumulado de gastos, proyecciones, resúmenes ejecutivos por correo y un asistente con IA que responde preguntas sobre los datos sin poder modificarlos.
- **Seguridad y trazabilidad**: 2FA obligatorio, captcha, bloqueo por fuerza bruta, roles con permisos, y bitácora de toda la actividad (incluido el asistente).

### Lo que falta por hacer

- **Infraestructura de producción**: confirmar que nginx no expone `media/` y que los archivos en R2 son privados; que el bloqueo por fuerza bruta registra la IP real detrás del proxy; correr `pip-audit` y `npm audit`.
- **Pruebas**: convertir a pytest los tres scripts de prueba independientes y complementar la auditoría con pruebas dinámicas (DAST / pentest) antes de releases mayores.
- **Dependencias**: unificar `pyproject.toml` y `requirements.txt` (las dependencias de IA solo están activas en este último).
- **Documentación**: depurar y consolidar la carpeta `Docs/` (más de 40 documentos, algunos de iteraciones ya cerradas).
- **Uso en campo**: validar la interfaz en tablets bajo luz solar (contraste y tamaños de texto).

---

## Tabla de Contenidos

- [El problema que resolvemos](#el-problema-que-resolvemos)
- [Descripción General](#descripción-general)
- [Navegación del Admin](#navegación-del-admin)
- [Requisitos](#requisitos)
- [Inicio Rápido (macOS / Linux)](#inicio-rápido-macos--linux)
- [Instalación Manual](#instalación-manual)
- [Configuración](#configuración)
- [Entorno con Docker](#entorno-con-docker)
- [Servidor MCP de Reportes](#servidor-mcp-de-reportes)
- [Comandos de Desarrollo](#comandos-de-desarrollo)
- [Testing](#testing)
- [Seguridad](#seguridad)
- [Mantenimiento](#mantenimiento)
- [Documentación Adicional](#documentación-adicional)
- [Colaboradores](#colaboradores)

---

## Descripción General

Sistema ERP para **Agrícola de la Costa San Luis S.P.R. de R.L. de C.V.** (Sinaloa, México). Gestiona gastos, compras de fruta, ventas nacionales y de exportación, cuentas por cobrar, facturación electrónica (CFDI), tesorería, capital e inversiones, con interfaz en español (es-MX) e inglés y auditoría completa de actividad.

### Capacidades clave

- **Gastos y compras**: registro de gastos y compras de fruta, captura de facturas con IA y lectura de comprobantes por OCR (worker en segundo plano).
- **Ventas y cobranza**: clientes, pagos recibidos, anticipos, estados de cuenta, antigüedad de saldos y alertas de vencimiento.
- **Facturación SAT**: *Centro SAT* para solicitar, descargar y validar CFDI con la e.firma; importación masiva de XML por lote; conciliación de CFDI contra ventas y cuadre contra el SAT; obligaciones fiscales.
- **Asistente de datos con IA**: chat que responde preguntas sobre la operación consultando la base mediante el servidor MCP de solo lectura (incluye herramientas de CFDI del SAT y dictado por voz).
- **Informes**: análisis de ventas, acumulado de gastos, proyecciones y resúmenes ejecutivos generados con IA y enviados por correo.
- **Panel de inicio**: indicadores con carga diferida y modo claro/oscuro según el sistema.
- **Guías interactivas**: recorridos en las páginas de balances, asistente y Centro SAT (se abren una vez por usuario, o con `?guia=1` o el botón de ayuda).
- **Multimoneda**: MXN por defecto, con conversión de divisas.

---

## Navegación del Admin

- **Barra lateral** — declarada en un solo lugar (`SIDEBAR_SECTIONS` en `app/settings.py`), ordenada por el trabajo diario:
  Gastos y compras → Ventas y cobros → Facturación → Tesorería → Informes → Catálogos → Administración → Auditoría.
  Cada enlace se muestra solo si el usuario tiene permiso para ver lo que abre. Las reglas de nombres y cobertura se validan en `app/tests/test_sidebar.py`.
- **Barra superior** — accesos directos a *Panel de Control*, *Gastos*, *Ventas* y *Clientes*.
- **Buscador de CFDI** — en la barra superior; busca documentos CFDI por UUID, folio, cliente (nombre o RFC) o sucursal. Atajo: `⌘K` / `Ctrl K`. Solo aparece para usuarios con permiso de ver documentos CFDI.

---

## Requisitos

- Python 3.12+
- MySQL 8.0+
- Redis (opcional en desarrollo; sin `REDIS_URL` se usa caché en memoria)
- Node.js y npm (assets frontend y tests de JavaScript)

Opcionales:

- API key de Google Gemini (reconocimiento de facturas) y de OpenAI (asistente de datos)
- Servidor SMTP para el envío de reportes
- Claves de Cloudflare Turnstile (captcha del login)
- e.firma del SAT (descarga masiva de CFDI)

---

## Inicio Rápido (macOS / Linux)

`run.sh` prepara y arranca todo: instala dependencias, crea el `venv` y un `.env` de desarrollo si faltan, asegura una base MySQL (Docker, Homebrew o la configurada), migra y levanta el servidor web, el worker de OCR y el servidor MCP.

```bash
./run.sh              # flujo completo
./run.sh --yes        # sin preguntas
./run.sh --no-ocr     # sin worker de OCR
./run.sh --no-mcp     # sin servidor MCP
./run.sh --setup-only # prepara pero no arranca
./run.sh --full       # fuerza la preparación completa
PORT=8001 ./run.sh    # otro puerto
```

Si el entorno ya está listo, salta la instalación y solo verifica MySQL, migra y arranca. En Windows usa `runserver.bat`.

---

## Instalación Manual

```bash
git clone https://github.com/Bitboy7/django-custom-admin.git
cd django-custom-admin

python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate

pip install -r requirements.txt
npm install
```

> Las dependencias de IA están en `requirements.txt` pero comentadas en `pyproject.toml`; usa `requirements.txt` para una instalación completa.

---

## Configuración

1. **Variables de entorno** (ver `.env-example` para la lista completa):

```bash
cp .env-example .env
```

```env
# Django
SECRET_KEY=change-me-in-production
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1
CSRF_TRUSTED_ORIGINS=http://localhost:8000

# Base de datos
DB_NAME=agricola_costa_db
DB_USER=agricola_user
DB_PASSWORD=secure_password
DB_HOST=localhost
DB_PORT=3306
DB_ROOT_PASSWORD=root_password

# Redis (opcional en dev)
# REDIS_URL=redis://localhost:6379/1

# IA (opcional)
GOOGLE_API_KEY=...
GOOGLE_API_MODEL=gemini-2.5-flash
OPENAI_API_KEY=...
OPENAI_MODEL=...

# Email (opcional)
EMAIL_HOST=smtp.gmail.com
EMAIL_PORT=587
EMAIL_USE_TLS=True
EMAIL_HOST_USER=...
EMAIL_HOST_PASSWORD=...

# Captcha del login (opcional)
TURNSTILE_SITE_KEY=...
TURNSTILE_SECRET_KEY=...

# Descarga masiva del SAT (opcional)
SAT_EFIRMA_PASSWORD=...

# Servidor MCP (opcional, ver sección propia)
MCP_DB_USER=mcp_readonly
MCP_DB_PASSWORD=...
MCP_HTTP_TOKEN=...
```

2. **Base de datos y datos iniciales**:

```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py setup_roles --create-roles
python manage.py compilemessages
python manage.py collectstatic --noinput --clear
```

3. **Acceso**:

- Admin: `http://localhost:8000/es/admin/` (requiere 2FA)
- Login: `http://localhost:8000/account/login/`

---

## Entorno con Docker

### Desarrollo (MySQL en el puerto 3307, Redis en 6379)

```bash
make dev-up
make migrate-dev
make superuser-dev
make shell-dev
```

### Producción

Servicios: `web`, `db`, `redis`, `ocr` (worker de comprobantes) y `nginx` (opcional, `make up-with-nginx`).

```bash
make up
make migrate
make setup-roles
make collectstatic
```

`make help` lista todos los comandos (logs, backups, restore, status, limpieza).

---

## Servidor MCP de Reportes

Paquete independiente en `mcp_server/` (no importa Django) que da al asistente acceso **de solo lectura** a la base: usuario MySQL `mcp_readonly` con permisos SELECT, lista blanca de tablas y guardia de SQL.

```bash
pip install -r requirements-mcp.txt
mysql -u root -p < scripts/create_mcp_readonly_user.sql   # una vez por entorno
python -m mcp_server --transport stdio                    # clientes locales
python -m mcp_server --transport http                     # requiere MCP_HTTP_TOKEN
```

Variables y configuración de clientes en [`mcp_server/README.md`](mcp_server/README.md).

---

## Comandos de Desarrollo

```bash
python manage.py runserver

# Roles
python manage.py setup_roles --create-roles
python manage.py setup_roles --assign-role <username> Administrador
python manage.py setup_roles --list-roles
python manage.py setup_roles --show-user-role <username>

# Worker de OCR de comprobantes
python manage.py process_receipt_ocr --loop --sleep 2

# Mantenimiento
python manage.py optimize_database
python manage.py setup_media_dirs
python manage.py compilemessages
python manage.py collectstatic --noinput --clear
```

---

## Testing

```bash
pytest                                       # todos los tests
pytest app/tests/test_security.py            # seguridad (OWASP)
pytest app/tests/test_sidebar.py             # reglas de la barra lateral
pytest app/tests/test_cache_service.py       # caché unitario
pytest app/tests/test_cache_integration.py   # caché + Redis
pytest app/tests/test_integration.py         # integración entre apps

pytest gastos/tests.py ventas/tests.py       # por app (requieren DB)
pytest gastos/tests_integration.py ventas/tests_integration.py capital_inversiones/tests_integration.py

pytest mcp_server/tests -p no:django -q      # servidor MCP
npx jest                                     # guías interactivas (static/js/__tests__)

pytest -m slow                               # solo tests lentos
pytest -m performance                        # solo tests de rendimiento
```

Scripts independientes (no son pytest): `app/tests/test_normalizacion.py`, `app/tests/test_categoria_seleccion.py`, `app/tests/test_ai_system.py`.

---

## Seguridad

- **2FA obligatorio**: todos los usuarios del admin configuran TOTP antes del primer acceso.
- **Captcha** de Cloudflare Turnstile en el login.
- **Bloqueo por fuerza bruta**: 5 intentos fallidos bloquean 1 hora (por usuario + IP).
- **Contraseñas**: mínimo 12 caracteres (NIST SP 800-63B).
- **Cabeceras de seguridad** en producción: HSTS, nosniff, X-Frame DENY.
- **Sesiones** de 8 horas que expiran al cerrar el navegador.
- **Auditoría**: logins, logouts y cambios en el admin se registran con IP, navegador y campos modificados; también las conversaciones y llamadas a herramientas del asistente.
- **Cargas ZIP** con límites de tamaño y número de archivos.

Última revisión: ver [`Docs/SECURITY_AUDIT_REPORT.md`](Docs/SECURITY_AUDIT_REPORT.md).

---

## Mantenimiento

### Backup

```bash
python manage.py dumpdata > backup_$(date +%Y%m%d).json   # JSON
make backup                                                # SQL (Docker)
```

### Logs

```bash
tail -f logs/app.log            # local
tail -f logs/ocr_worker.log     # worker OCR (run.sh)
make logs                       # Docker
```

### Actualización de dependencias

```bash
pip install -r requirements.txt --upgrade
npm update
python manage.py migrate
python manage.py collectstatic --noinput
```

---

## Documentación Adicional

| Documento | Contenido |
|-----------|-----------|
| [`AGENTS.md`](AGENTS.md) | Guía rápida para desarrolladores y sesiones de IA |
| [`mcp_server/README.md`](mcp_server/README.md) | Servidor MCP de reportes |
| [`Docs/ROLES_GUIDE.md`](Docs/ROLES_GUIDE.md) | Matriz de permisos por rol |
| [`Docs/AI_INVOICE_MODULE.md`](Docs/AI_INVOICE_MODULE.md) | Reconocimiento de facturas con IA |
| [`Docs/REPORTES_VENTAS_Y_CONCILIACION.md`](Docs/REPORTES_VENTAS_Y_CONCILIACION.md) | Reportes de ventas y conciliación de CFDI |
| [`Docs/CUENTAS_POR_COBRAR_USER_MANUAL.md`](Docs/CUENTAS_POR_COBRAR_USER_MANUAL.md) | Manual de cuentas por cobrar |
| [`Docs/DEPLOYMENT_GUIDE.md`](Docs/DEPLOYMENT_GUIDE.md) | Despliegue en producción |
| [`Docs/SECURITY_AUDIT_REPORT.md`](Docs/SECURITY_AUDIT_REPORT.md) | Auditoría de seguridad |
| [`Docs/BACKEND_SERVICES_ARCHITECTURE.md`](Docs/BACKEND_SERVICES_ARCHITECTURE.md) | Capa de servicios |

> La carpeta `Docs/` contiene más de 40 documentos técnicos.

---

## Colaboradores

- **Dev Y** — Desarrollador principal — [@Bitboy7](https://github.com/Bitboy7)

---

## Licencia

Este proyecto es propiedad de **Agrícola de la Costa San Luis S.P.R. de R.L. de C.V.**
