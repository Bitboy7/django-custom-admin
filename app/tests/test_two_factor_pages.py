"""Las páginas de verificación en dos pasos se renderizan sin barra lateral."""
from django.contrib.auth.models import User
from django.test import TestCase

from app.tests.otp_helpers import login_verificado


class TwoFactorPagesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.nuevo = User.objects.create_user('nuevo_2fa', password='Pass12345!', is_staff=True)
        cls.verificado = User.objects.create_user('ok_2fa', password='Pass12345!', is_staff=True)

    def _sin_barra_lateral(self, response):
        html = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn('tf-page', html)
        self.assertNotIn('id="jazzy-sidebar"', html)
        self.assertNotIn('Provide a template named', html)
        return html

    def test_setup_bienvenida_y_vinculacion(self):
        self.client.force_login(self.nuevo)
        html = self._sin_barra_lateral(self.client.get('/account/two_factor/setup/'))
        self.assertIn('Antes de empezar', html)
        self.assertIn('Cerrar sesión', html)
        response = self.client.post('/account/two_factor/setup/', {
            'setup_view-current_step': 'welcome',
        })
        html = self._sin_barra_lateral(response)
        self.assertIn('tf-qr', html)
        self.assertIn('autocomplete="one-time-code"', html)
        response = self.client.post('/account/two_factor/setup/', {
            'setup_view-current_step': 'generator', 'generator-token': '000000',
        })
        html = self._sin_barra_lateral(response)
        self.assertIn('El código no coincide', html)

    def test_paginas_de_cuenta_verificada(self):
        login_verificado(self.client, self.verificado)
        for url, texto in (
            ('/account/two_factor/', 'Seguridad de la cuenta'),
            ('/account/two_factor/backup/tokens/', 'Códigos de respaldo'),
            ('/account/two_factor/disable/', 'Desactivar la verificación'),
            ('/account/two_factor/setup/complete/', 'activada'),
        ):
            with self.subTest(url=url):
                html = self._sin_barra_lateral(self.client.get(url))
                self.assertIn(texto, html)

    def test_generar_codigos_de_respaldo(self):
        login_verificado(self.client, self.verificado)
        response = self.client.post('/account/two_factor/backup/tokens/', follow=True)
        html = self._sin_barra_lateral(response)
        self.assertEqual(html.count('<li>', html.index('id="tf-codes"')), 10)


class AccesoPagesTests(TestCase):
    """Login (los tres pasos) y sesión cerrada comparten el mismo diseño."""

    @classmethod
    def setUpTestData(cls):
        from django_otp.plugins.otp_static.models import StaticDevice
        from django_otp.plugins.otp_totp.models import TOTPDevice
        cls.user = User.objects.create_user('acceso', password='Pass12345!', is_staff=True)
        TOTPDevice.objects.create(user=cls.user, name='default', confirmed=True)
        backup = StaticDevice.objects.create(user=cls.user, name='backup')
        backup.token_set.create(token='abcd1234')

    def _acceso(self, response):
        html = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn('class="auth-page"', html)
        self.assertIn('auth-card', html)
        return html

    def _credenciales(self):
        return self.client.post('/account/login/', {
            'login_view-current_step': 'auth',
            'auth-username': 'acceso', 'auth-password': 'Pass12345!',
        })

    def test_login_inicial(self):
        html = self._acceso(self.client.get('/account/login/'))
        self.assertIn('Inicia sesión', html)
        self.assertIn('autocomplete="username"', html)
        self.assertIn('autocomplete="current-password"', html)
        self.assertNotIn('MX / ERP', html)
        self.assertNotIn('name="remember"', html)

    def test_login_con_credenciales_incorrectas(self):
        html = self._acceso(self.client.post('/account/login/', {
            'login_view-current_step': 'auth',
            'auth-username': 'acceso', 'auth-password': 'mala',
        }))
        self.assertIn('El usuario o la contraseña no son correctos.', html)
        self.assertIn('aria-invalid="true"', html)

    def test_paso_del_codigo_y_respaldo(self):
        html = self._acceso(self._credenciales())
        self.assertIn('Verificación en dos pasos', html)
        self.assertIn('autocomplete="one-time-code"', html)
        self.assertIn('name="token-remember"', html)
        self.assertIn('Usa un código de respaldo', html)
        html = self._acceso(self.client.post('/account/login/', {
            'login_view-current_step': 'token', 'wizard_goto_step': 'backup',
        }))
        self.assertIn('Código de respaldo', html)

    def test_sesion_cerrada(self):
        login_verificado(self.client, self.user)
        html = self._acceso(self.client.post('/es/admin/logout/'))
        self.assertIn('Cerraste sesión', html)
        self.assertIn('/account/login/', html)
