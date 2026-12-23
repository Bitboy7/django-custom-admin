# AGENTS.md — django-custom-admin

## Project

Django 5.1 / Python 3.12+ / MySQL 8.0 / Redis. ERP-style admin for "Agrícola de la Costa San Luis" (Sinaloa, MX). Spanish (es-MX) default, English available.

## Settings & entrypoints

- Settings: `DJANGO_SETTINGS_MODULE=app.settings` — loads `.env` via python-dotenv
- WSGI: `app.wsgi:application`
- Root URLconf: `app.urls` — uses `i18n_patterns` (admin at `/es/admin/`, `/en/admin/`)
- Login: `two_factor:login` (2FA required for all admin access)
- Custom admin site: `app.admin_site.CustomAdminSite` (enforces 2FA via `AdminSiteOTPRequiredMixin`)

## Apps

| App                    | Purpose                                                                               |
| ---------------------- | ------------------------------------------------------------------------------------- |
| `app/`                 | Core — settings, urls, views, middleware, services, custom admin, management commands |
| `auditoria/`           | Audit logging (LogActividad, UserProfile, SiteConfiguration), middleware              |
| `catalogo/`            | Catalog — products, producers, countries, states, branches                            |
| `gastos/`              | Expenses, purchases, AI invoice recognition (LangChain + Google Gemini)               |
| `ventas/`              | Sales, clients, accounts receivable, payment tracking                                 |
| `capital_inversiones/` | Capital and investments                                                               |
| `reportes/`            | AI executive reports, email dispatch                                                  |
| `mcp_server/`          | Standalone read-only MCP report server (SQLAlchemy, no Django import)                  |

## Services layer

All in `app/services/`:

- `cache_service.py` — centralized Redis caching with `@cache_result` decorator, key hashing, warm-up, pattern invalidation
- `base_report_service.py` — abstract `BaseReportService` with template method pattern for balance/statistics/period aggregation
- `balance_service.py` — concrete for Gastos
- `compras_service.py`, `ventas_service.py` — additional concrete services
- `excel_service.py` — Excel report generation

## Dev commands

```bash
# Local
python manage.py runserver

# Windows shortcut
runserver.bat

# Docker dev (MySQL on port 3307, Redis on 6379)
make dev-up           # docker-compose -f docker-compose.dev.yml up -d
make migrate-dev
make superuser-dev
make shell-dev

# Docker production
make up              # docker-compose up -d
make migrate
make setup-roles     # python manage.py setup_roles --create-roles
```

## MCP report server (read-only)

Standalone package in `mcp_server/` (no Django import). Connects to MySQL with the
`mcp_readonly` user (SELECT-only) + code allowlist + SQL guard.

```bash
pip install -r requirements-mcp.txt
mysql -u root -p < scripts/create_mcp_readonly_user.sql   # once per environment
python -m mcp_server --transport stdio                    # local clients
python -m mcp_server --transport http                     # requires MCP_HTTP_TOKEN
pytest mcp_server/tests -p no:django -q
```

See `mcp_server/README.md` for env vars and client configuration. Follows
`.agents/skills/backend-dev-guidelines/SKILL.md`.

## Django admin commands

```bash
# Role management
python manage.py setup_roles --create-roles
python manage.py setup_roles --assign-role <username> Administrador
python manage.py setup_roles --list-roles
python manage.py setup_roles --show-user-role <username>

# Other
python manage.py compilemessages
python manage.py collectstatic --noinput --clear
python manage.py optimize_database
```

## Testing

```bash
pytest                                          # all tests (--tb=short by default)
pytest app/tests/test_money_widget.py            # single file
pytest app/tests/test_cache_service.py           # cache unit tests
pytest app/tests/test_cache_integration.py       # cache integration tests (needs Redis)
pytest app/tests/test_integration.py             # cross-app integration tests
pytest app/tests/test_security.py                # OWASP coverage tests
pytest -m slow                                   # slow tests only
pytest -m performance                            # performance tests only

# Per-app tests (need DB)
pytest gastos/tests.py ventas/tests.py

# Integration tests (per-app, need DB)
pytest gastos/tests_integration.py ventas/tests_integration.py capital_inversiones/tests_integration.py

# Standalone scripts (NOT pytest)
python app/tests/test_normalizacion.py
python app/tests/test_categoria_seleccion.py
python app/tests/test_ai_system.py
```

### Test markers

- `slow` — long-running tests
- `performance` — stress/performance tests
- Filter warnings: `DeprecationWarning` ignored globally

## Features to know

- **Admin theme**: Uses **Jazzmin** (configured in settings.py, ~300 lines). NOT Django Unfold (README is misleading).
- **Admin sidebar**: declared in one list, `SIDEBAR_SECTIONS` in `app/settings.py` (section, icon, links with their own view permission). All apps are in `hide_apps`; a new admin page or model needs a link there. Rules (tested in `app/tests/test_sidebar.py`): section names ≤ 16 chars and never equal to an installed app label in lowercase (Jazzmin would attach the links to that hidden app), links ≤ 21 chars and never named like their section, every registered model reachable. Section icons are applied by `base_site.html` (Jazzmin skips them for non-app groups).
- **State colors in admin tables**: never inline `style="color:…"` in a `list_display` method; use `app/admin_estado.py` (`texto`, `insignia`, `punto`, `dinero`) with the five tones `ok / aviso / info / riesgo / neutro`. Colors are `--estado-*` tokens in `static/css/tokens.css` (AA in light and dark), classes in `static/css/tables.css`. Guarded by `AdminSinColoresEnLineaTest` in `ventas/tests.py`.
- **Site settings / logo**: `SiteConfiguration` page uses its own template (`templates/admin/auditoria/siteconfiguration/`, `static/css/site-config.css`, `static/js/site-config.js`). The sidebar shows only the logo (no brand text) in a round plate; on save, `auditoria/logo_service.py` (Pillow) removes a flat background (optional, `logo_quitar_fondo`), trims and centers it into `company_logo_redondo`, which `company_logo_url` prefers. Tests: `app/tests/test_site_config.py`.
- **2FA**: `django-two-factor-auth` + `django-otp`. All admin access requires TOTP setup. Login at `/account/login/`, redirected to `two_factor:login`.
- **Brute-force protection**: `django-axes` — 5 attempts, 1h cooldown, locked per username+IP.
- **Redis cache**: 3 logical DBs (default `/1`, sessions `/2`, static `/3`). Falls back to `LocMemCache` if `REDIS_URL` unset.
- **i18n**: URLs use `i18n_patterns` (language prefix). PO files in `locale/{en,es,pt,de,fr}/LC_MESSAGES/`.
- **Currency**: `django-money` with MXN default, US number format (`.` decimal, `,` thousands).
- **Template tags**: in `gastos/templatetags/` and `ventas/templatetags/` (NOT in `app/`).
- **Guided tours**: driver.js is vendored in `static/vendor/driverjs/` (no CDN). One script per page: `balance-tours.js` (balances), `asistente-tour.js`, `centro-sat-tour.js` (Centro SAT; walks the four tabs via `window.CentroSAT` from `centro-sat.js`). Each opens once per user (localStorage, versioned key) and again with `?guia=1` or the page's help button. Jest tests in `static/js/__tests__/` (`npx jest`).
- **Static files**: WhiteNoise in production (`CompressedStaticFilesStorage`). CSS: `static/css/admin_custom.css` + Tailwind (no tailwind.config.js found).

## Docker dev quirks

- MySQL port `3307:3306` (avoid local MySQL conflict)
- Redis port `127.0.0.1:6379:6379`
- Code mounted live via volume (edit locally, reload in container)

## Dependency management

- `requirements.txt` — used by Docker and `pip install` (actively maintained)
- `pyproject.toml` — Poetry config (AI deps commented out; use requirements.txt for those)

## Middleware stack (order matters)

1. SecurityMiddleware
2. WhiteNoiseMiddleware
3. SessionMiddleware
4. LocaleMiddleware
5. CommonMiddleware
6. CsrfViewMiddleware
7. AuthenticationMiddleware
8. OTPMiddleware (2FA)
9. MessageMiddleware
10. XFrameOptionsMiddleware
11. CacheMiddleware (app.middleware.cache_middleware)
12. DatabaseCacheInvalidationMiddleware
13. AuthAuditMiddleware (auditoria.middleware)
14. AdminAuditMiddleware (auditoria.admin_middleware)
15. AxesMiddleware (brute-force)

## Known issues

- **C-01** (fixed): `ventas/views.py` now enforces `@login_required` + `@permission_required`; covered by `VentasAuthTests` in `test_security.py`
- AI dependencies active in `requirements.txt` but commented out in `pyproject.toml` (build issue)
- 3 standalone test scripts in `app/tests/` are NOT pytest-compatible

## Security notes

- Last review: 2026-12-11 (see `Docs/SECURITY_AUDIT_REPORT.md`, last section). No critical/high findings open.
- ZIP uploads (`ventas/admin.py::_extraer_archivos`, `sat_descarga_service.extraer_xml`) must keep size/count limits (ZIP bombs). The `importar_cfdi_lote` CLI does not; use only trusted files.
- Login background (`SiteConfiguration.login_background_image` / `login_background_url`, https only) is rendered only through `login_background_css_url`, which percent-encodes characters that could break `url('…')`; never put the raw field in CSS.
- Assistant API errors expose `detalle` (technical cause) only to superusers (`_detalle_para`).
- Any `|safe` inside `<script>` must go through `app.views._json_for_script`.
- Pending infra checks: `pip-audit`/`npm audit`, axes real-IP behind proxy, `media/` not exposed by nginx.
