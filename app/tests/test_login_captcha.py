"""Captcha de Cloudflare Turnstile en el paso de contraseña del login."""
from unittest import mock

import requests
from axes.models import AccessAttempt, AccessFailureLog
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from app.services import turnstile_service

LLAVES = {
    "TURNSTILE_ENABLED": True,
    "TURNSTILE_SITE_KEY": "1x00000000000000000000AA",
    "TURNSTILE_SECRET_KEY": "secreto-de-prueba",
}


def _respuesta(payload):
    resp = mock.Mock()
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


class LoginCaptchaTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("captcha", password="Pass12345!")
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        self.url = reverse("two_factor:login")

    def _post(self, **extra):
        data = {
            "login_view-current_step": "auth",
            "auth-username": "captcha",
            "auth-password": "Pass12345!",
            **extra,
        }
        return self.client.post(self.url, data, REMOTE_ADDR="203.0.113.7")

    def test_sin_llaves_no_muestra_widget(self):
        resp = self.client.get(self.url)
        self.assertNotContains(resp, "cf-turnstile")
        self.assertNotContains(resp, "challenges.cloudflare.com")

    @override_settings(**LLAVES)
    def test_con_llaves_muestra_widget_y_script(self):
        resp = self.client.get(self.url)
        self.assertContains(resp, 'data-sitekey="1x00000000000000000000AA"')
        self.assertContains(resp, "challenges.cloudflare.com/turnstile/v0/api.js")
        self.assertNotContains(resp, "secreto-de-prueba")

    @override_settings(**LLAVES)
    @mock.patch("app.services.turnstile_service.requests.post")
    def test_sin_token_rechaza_sin_probar_contrasena(self, post):
        resp = self._post()
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Confirma que no eres un robot")
        self.assertNotContains(resp, "El usuario o la contraseña no son correctos")
        post.assert_not_called()
        # No llegó a autenticar: axes no registra intento fallido
        self.assertFalse(AccessAttempt.objects.exists())
        self.assertFalse(AccessFailureLog.objects.exists())

    @override_settings(**LLAVES)
    @mock.patch("app.services.turnstile_service.requests.post")
    def test_token_invalido_rechaza(self, post):
        post.return_value = _respuesta({"success": False, "error-codes": ["invalid-input-response"]})
        resp = self._post(**{"cf-turnstile-response": "malo"})
        self.assertContains(resp, "Confirma que no eres un robot")
        self.assertFalse(AccessAttempt.objects.exists())

    @override_settings(**LLAVES)
    @mock.patch("app.services.turnstile_service.requests.post")
    def test_token_valido_pasa_al_codigo_2fa(self, post):
        post.return_value = _respuesta({"success": True})
        resp = self._post(**{"cf-turnstile-response": "bueno"})
        self.assertContains(resp, "Verificación en dos pasos")
        enviado = post.call_args.kwargs["data"]
        self.assertEqual(enviado["secret"], "secreto-de-prueba")
        self.assertEqual(enviado["response"], "bueno")
        self.assertEqual(enviado["remoteip"], "203.0.113.7")

    @override_settings(**LLAVES)
    @mock.patch("app.services.turnstile_service.requests.post")
    def test_token_valido_con_contrasena_mala_muestra_error_normal(self, post):
        post.return_value = _respuesta({"success": True})
        resp = self._post(**{"cf-turnstile-response": "bueno", "auth-password": "mala"})
        self.assertContains(resp, "El usuario o la contraseña no son correctos")

    @override_settings(**LLAVES)
    @mock.patch("app.services.turnstile_service.requests.post", side_effect=requests.Timeout)
    def test_cloudflare_caido_falla_cerrado(self, _post):
        resp = self._post(**{"cf-turnstile-response": "bueno"})
        self.assertContains(resp, "No pudimos comprobar el captcha")
        self.assertNotContains(resp, "Verificación en dos pasos")


class TurnstileServiceTests(TestCase):
    def test_ip_desde_x_forwarded_for(self):
        req = mock.Mock(META={"HTTP_X_FORWARDED_FOR": "198.51.100.4, 10.0.0.1", "REMOTE_ADDR": "10.0.0.1"})
        self.assertEqual(turnstile_service.client_ip(req), "198.51.100.4")

    @override_settings(TURNSTILE_ENABLED=True, TURNSTILE_SITE_KEY="", TURNSTILE_SECRET_KEY="x")
    def test_sin_llave_publica_queda_desactivado(self):
        self.assertFalse(turnstile_service.is_enabled())
        self.assertEqual(turnstile_service.site_key(), "")
