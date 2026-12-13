"""Configuración común de pytest para todo el proyecto."""
import pytest


@pytest.fixture(autouse=True)
def _sin_captcha_por_defecto(request):
    """Turnstile apagado en pruebas aunque el .env tenga llaves reales:
    las pruebas que lo necesitan lo activan con sus propias llaves.
    Sin pytest-django (p. ej. ``mcp_server`` con ``-p no:django``) no hace nada."""
    if not request.config.pluginmanager.hasplugin("django"):
        return
    request.getfixturevalue("settings").TURNSTILE_ENABLED = False
