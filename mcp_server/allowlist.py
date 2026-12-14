"""Tables and columns the read-only connector may expose.

Keep this list in sync with scripts/create_mcp_readonly_user.sql. The
database user is the real boundary; this list is the second barrier and
also drives the schema-discovery tools.
"""

from __future__ import annotations

ALLOWED_TABLES: dict[str, str] = {
    "ventas_ventas": "Ventas (ingresos, crédito, cobranza). Fechas: fecha_salida_manifiesto, fecha_vencimiento.",
    "ventas_pagoventa": "Pagos individuales de ventas a crédito.",
    "ventas_cliente": "Clientes y términos de crédito.",
    "gastos_gastos": "Gastos operativos. Fecha: fecha.",
    "gastos_compra": "Compras de producto a productores. Fecha: fecha_compra.",
    "gastos_catgastos": "Categorías de gasto.",
    "gastos_cuenta": "Cuentas bancarias.",
    "gastos_banco": "Bancos.",
    "gastos_saldomensual": "Saldos mensuales por cuenta bancaria.",
    "catalogo_producto": "Productos (nombre y variedad).",
    "catalogo_productor": "Productores.",
    "catalogo_sucursal": "Sucursales.",
    "catalogo_pais": "Países.",
    "catalogo_estado": "Estados / provincias.",
    "ventas_documentocfdi": (
        "Facturas CFDI registradas en el ERP. tipo: I ingreso, E egreso (nota de crédito), "
        "P pago (REP). estado: VIGENTE o CANCELADO. Fecha: fecha_emision. Monto: monto, "
        "moneda en monto_currency."
    ),
    "ventas_cfdidescargadosat": (
        "CFDI descargados del SAT (Centro SAT). tipo_descarga: emitidos o recibidos. "
        "tipo_comprobante: I, E, P. estatus: Vigente o Cancelado. Fecha: fecha_emision. "
        "Monto: total, moneda."
    ),
}

def tabla_no_permitida(table: str) -> str:
    """Mensaje de error que sugiere el nombre real (los modelos suelen omitir el prefijo)."""
    import difflib

    name = table.strip().strip("`").lower()
    if f"{name}_{name}" in ALLOWED_TABLES:  # "ventas" -> ventas_ventas
        return (
            f"Tabla '{table}' no permitida. ¿Quisiste decir {name}_{name}? "
            "Tablas permitidas: " + ", ".join(ALLOWED_TABLES) + "."
        )
    sugeridas = [t for t in ALLOWED_TABLES if t.endswith("_" + name) or t.startswith(name + "_")]
    sugeridas = sugeridas or difflib.get_close_matches(name, list(ALLOWED_TABLES), n=3, cutoff=0.6)
    msg = f"Tabla '{table}' no permitida."
    if sugeridas:
        msg += " ¿Quisiste decir " + " o ".join(sugeridas) + "?"
    return msg + " Tablas permitidas: " + ", ".join(ALLOWED_TABLES) + "."


BLOCKED_COLUMNS: frozenset[str] = frozenset(
    {
        "rfc",
        "clabe",
        "clabe_interbancaria",
        "numero_cuenta",
        "num_cuenta",
        "correo",
        "telefono",
        "direccion",
        "numero_registro_fiscal",
        "codigo_postal_fiscal",
        "imagen",
        "logotipo",
        # CFDI: RFC de las partes y archivos/JSON crudos del comprobante.
        "emisor_rfc",
        "receptor_rfc",
        "receptor_id_trib",
        "archivo",
        "archivo_xml",
        "archivo_pdf",
        "conceptos",
        "detalle",
        "detalle_complemento",
    }
)

FORBIDDEN_SCHEMAS: frozenset[str] = frozenset(
    {"information_schema", "performance_schema", "mysql", "sys"}
)
