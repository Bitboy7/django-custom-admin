"""Ayudas de prueba para sesiones con verificación en dos pasos.

``OTPRequiredMiddleware`` bloquea toda sesión sin OTP verificado, así que las
pruebas que entran al sistema deben iniciar sesión como lo haría un usuario
real: con un dispositivo TOTP confirmado y la sesión marcada como verificada.
"""
from django_otp import DEVICE_ID_SESSION_KEY
from django_otp.plugins.otp_totp.models import TOTPDevice


def login_verificado(client, user):
    """Inicia sesión en ``client`` con ``user`` y su OTP ya verificado."""
    client.force_login(user)
    device, _ = TOTPDevice.objects.get_or_create(
        user=user, name='pruebas', defaults={'confirmed': True}
    )
    session = client.session
    session[DEVICE_ID_SESSION_KEY] = device.persistent_id
    session.save()
    return device
