"""Verificación de Cloudflare Turnstile (captcha del inicio de sesión).

El navegador resuelve el reto y envía el token en ``cf-turnstile-response``.
El servidor lo confirma con Cloudflare (siteverify) antes de revisar la
contraseña, así un bot sin token no llega a probar credenciales.

Configuración (variables de entorno → settings):
    TURNSTILE_SITE_KEY    llave pública que va en la página
    TURNSTILE_SECRET_KEY  llave secreta para siteverify
    TURNSTILE_ENABLED     se activa sola si existen ambas llaves

Llaves de prueba de Cloudflare (siempre aprueban):
    site 1x00000000000000000000AA · secret 1x0000000000000000000000000000000AA
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
RESPONSE_FIELD = "cf-turnstile-response"
TIMEOUT_SECONDS = 5


@dataclass(frozen=True)
class TurnstileResult:
    ok: bool
    # missing-token | invalid | unavailable (Cloudflare no respondió)
    reason: str = ""


def is_enabled() -> bool:
    return bool(
        getattr(settings, "TURNSTILE_ENABLED", False)
        and getattr(settings, "TURNSTILE_SITE_KEY", "")
        and getattr(settings, "TURNSTILE_SECRET_KEY", "")
    )


def site_key() -> str:
    return getattr(settings, "TURNSTILE_SITE_KEY", "") if is_enabled() else ""


def client_ip(request) -> str:
    """IP del visitante; detrás del proxy de Railway llega en X-Forwarded-For."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "")


def verify(token: str, remote_ip: str = "") -> TurnstileResult:
    """Confirma el token con Cloudflare. Falla cerrado si no hay respuesta."""
    if not token:
        return TurnstileResult(False, "missing-token")

    data = {"secret": settings.TURNSTILE_SECRET_KEY, "response": token[:2048]}
    if remote_ip:
        data["remoteip"] = remote_ip

    try:
        resp = requests.post(SITEVERIFY_URL, data=data, timeout=TIMEOUT_SECONDS)
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Turnstile siteverify no disponible: %s", type(exc).__name__)
        return TurnstileResult(False, "unavailable")

    if payload.get("success") is True:
        return TurnstileResult(True)

    logger.info("Turnstile rechazó el token: %s", payload.get("error-codes"))
    return TurnstileResult(False, "invalid")


def verify_request(request) -> TurnstileResult:
    """Verifica el token del POST; aprueba si Turnstile está desactivado."""
    if not is_enabled():
        return TurnstileResult(True)
    return verify(request.POST.get(RESPONSE_FIELD, ""), client_ip(request))
