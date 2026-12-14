import pytest

from mcp_server import queries
from mcp_server.allowlist import ALLOWED_TABLES
from mcp_server.guard import SqlGuardError, assert_allowlisted, referenced_tables

PERIOD = ("2025-01-01", "2025-12-31")

BUILDERS = {
    "resumen_ventas": lambda: queries.resumen_ventas(*PERIOD),
    "ventas_por_cliente": lambda: queries.ventas_por_cliente(*PERIOD),
    "ventas_por_producto": lambda: queries.ventas_por_producto(*PERIOD),
    "cartera_por_cliente": lambda: queries.cartera_por_cliente(),
    "cartera_por_cliente_vencida": lambda: queries.cartera_por_cliente(True),
    "cartera_vencida": lambda: queries.cartera_vencida(),
    "pagos_recientes": lambda: queries.pagos_recientes(*PERIOD),
    "resumen_gastos": lambda: queries.resumen_gastos(*PERIOD),
    "gastos_por_categoria": lambda: queries.gastos_por_categoria(*PERIOD),
    "compras_por_producto": lambda: queries.compras_por_producto(*PERIOD),
    "compras_por_productor": lambda: queries.compras_por_productor(*PERIOD),
    "saldo_mensual": lambda: queries.saldo_mensual(2025, 1),
    "resumen_financiero": lambda: queries.resumen_financiero(*PERIOD),
    "resumen_cfdi": lambda: queries.resumen_cfdi(*PERIOD),
    "listar_cfdi": lambda: queries.listar_cfdi(*PERIOD),
    "listar_cfdi_filtros": lambda: queries.listar_cfdi(*PERIOD, "i", "vigente", "Costa"),
    "cfdi_descargados_sat": lambda: queries.cfdi_descargados_sat(*PERIOD),
    "cfdi_descargados_sat_recibidos": lambda: queries.cfdi_descargados_sat(*PERIOD, "recibidos"),
}


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_curated_sql_is_select_and_allowlisted(name):
    sql, _params = BUILDERS[name]()
    assert_allowlisted(sql)
    tables = set(referenced_tables(sql))
    assert tables
    assert tables <= set(ALLOWED_TABLES), f"{name} usa tablas no permitidas: {tables - set(ALLOWED_TABLES)}"


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_curated_sql_has_no_pii_columns(name):
    sql, _params = BUILDERS[name]()
    lowered = sql.lower()
    for column in ("rfc", "clabe", "correo", "telefono", "direccion"):
        assert column not in lowered, f"{name} referencia {column}"


def test_invalid_date_rejected():
    with pytest.raises(ValueError):
        queries.resumen_ventas("2025-13-01", "2025-12-31")
    with pytest.raises(ValueError):
        queries.resumen_ventas("2025-12-31", "2025-01-01")
    with pytest.raises(ValueError):
        queries.resumen_ventas(*PERIOD, agrupacion="semana")


def test_limit_is_clamped():
    assert queries.clamp_limit(0, 100) == 1
    assert queries.clamp_limit(10_000, 100) == 100
    assert queries.clamp_limit("25", 100) == 25
    with pytest.raises(ValueError):
        queries.clamp_limit("abc", 100)


def test_saldo_mensual_validates_ranges():
    with pytest.raises(ValueError):
        queries.saldo_mensual(2025, 13)
    with pytest.raises(ValueError):
        queries.saldo_mensual(1800, 1)


def test_guard_still_rejects_curated_pii_if_changed():
    with pytest.raises(SqlGuardError):
        assert_allowlisted("SELECT id FROM auth_user")


def test_cfdi_filtros_validados_y_parametrizados():
    sql, params = queries.listar_cfdi(*PERIOD, "i", "vigente", "Costa")
    assert params["tipo"] == "I" and params["estado"] == "VIGENTE"
    assert params["cliente"] == "%Costa%" and "Costa" not in sql
    with pytest.raises(ValueError):
        queries.listar_cfdi(*PERIOD, tipo="X")
    with pytest.raises(ValueError):
        queries.cfdi_descargados_sat(*PERIOD, tipo_descarga="todos")


def test_cfdi_columnas_crudas_ocultas():
    from mcp_server.allowlist import BLOCKED_COLUMNS

    for col in ("emisor_rfc", "receptor_rfc", "archivo_xml", "conceptos", "detalle"):
        assert col in BLOCKED_COLUMNS
    for name in ("resumen_cfdi", "listar_cfdi_filtros", "cfdi_descargados_sat"):
        sql = BUILDERS[name]()[0].lower()
        for col in ("archivo", "conceptos", "detalle", "_rfc"):
            assert col not in sql, f"{name} referencia {col}"


def test_tabla_no_permitida_sugiere_nombre_real():
    from mcp_server.allowlist import tabla_no_permitida

    assert "ventas_ventas" in tabla_no_permitida("ventas")
    assert "gastos_gastos" in tabla_no_permitida("gastos")
