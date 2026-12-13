"""
Estados y montos con color para las columnas del admin.

Todas las tablas usan los mismos cinco tonos (clases en static/css/tables.css,
colores --estado-* en tokens.css), así respetan la paleta y el modo oscuro.
No pongas colores en línea en un list_display: usa estas funciones.

    ok      pagado, al corriente, entrada, saldo a favor
    aviso   pendiente, por vencer, requiere revisión
    info    parcial, en proceso
    riesgo  vencido, incobrable, error, saldo negativo
    neutro  sin dato, anulado, no aplica
"""
from django.utils.html import format_html

TONOS = ('ok', 'aviso', 'info', 'riesgo', 'neutro')


def _tono(tono):
    if tono not in TONOS:
        raise ValueError(f'Tono desconocido: {tono!r}')
    return tono


def dinero(cantidad):
    """$1,234.56 (formato US, como el resto del sistema)."""
    return f'${float(cantidad):,.2f}'


def texto(valor, tono, fuerte=False):
    """Texto coloreado; para montos y conteos dentro de una celda."""
    extra = ' erp-tono--fuerte' if fuerte else ''
    return format_html('<span class="erp-tono erp-tono--{}{}">{}</span>', _tono(tono), extra, valor)


def insignia(valor, tono, icono=None):
    """Píldora de estado. `icono`: clase de Font Awesome sin el prefijo, p. ej. 'check'."""
    if icono:
        return format_html(
            '<span class="erp-insignia erp-insignia--{}"><i class="fas fa-{}" aria-hidden="true"></i>{}</span>',
            _tono(tono), icono, valor,
        )
    return format_html('<span class="erp-insignia erp-insignia--{}">{}</span>', _tono(tono), valor)


def punto(tono, etiqueta):
    """Punto de color con su significado para lectores de pantalla y tooltip."""
    return format_html(
        '<span class="erp-punto erp-punto--{}" role="img" aria-label="{}" title="{}"></span>',
        _tono(tono), etiqueta, etiqueta,
    )
