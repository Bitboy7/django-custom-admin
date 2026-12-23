"""Ajustes del sitio: logo redondo (recorte + fondo) y página del admin."""
import shutil
import tempfile
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import translation
from PIL import Image

from auditoria.logo_service import TAMANO_SALIDA, preparar_logo_redondo
from auditoria.models import SiteConfiguration


def _logo_con_fondo(color_fondo=(255, 255, 255), formato='PNG'):
    """Logo de prueba: círculo rojo sobre un fondo liso, con mucho margen."""
    img = Image.new('RGB', (400, 300), color_fondo)
    for x in range(150, 250):
        for y in range(100, 200):
            if (x - 200) ** 2 + (y - 150) ** 2 <= 50 ** 2:
                img.putpixel((x, y), (200, 30, 30))
    buf = BytesIO()
    img.save(buf, format=formato)
    buf.seek(0)
    return buf


class LogoRedondoServiceTests(TestCase):

    def test_quita_fondo_liso_y_recorta(self):
        salida = Image.open(BytesIO(preparar_logo_redondo(_logo_con_fondo())))
        self.assertEqual(salida.size, (TAMANO_SALIDA, TAMANO_SALIDA))
        self.assertEqual(salida.mode, 'RGBA')
        self.assertEqual(salida.getpixel((0, 0))[3], 0)            # esquina transparente
        centro = salida.getpixel((TAMANO_SALIDA // 2, TAMANO_SALIDA // 2))
        self.assertGreater(centro[3], 200)                           # dibujo opaco
        self.assertGreater(centro[0], 150)                           # sigue siendo rojo
        # Recortado: el dibujo ocupa casi todo el lienzo, no 1/4 como en el original.
        caja = salida.getchannel('A').getbbox()
        self.assertGreater(caja[2] - caja[0], TAMANO_SALIDA * 0.8)

    def test_fondo_de_color_tambien_se_quita(self):
        salida = Image.open(BytesIO(preparar_logo_redondo(_logo_con_fondo((40, 90, 160), 'JPEG'))))
        self.assertEqual(salida.getpixel((2, 2))[3], 0)

    def test_sin_quitar_fondo_conserva_el_fondo(self):
        salida = Image.open(BytesIO(preparar_logo_redondo(_logo_con_fondo(), quitar_fondo=False)))
        caja = salida.getchannel('A').getbbox()
        # El fondo opaco cuenta como dibujo: no hay recorte hasta el círculo.
        self.assertEqual(salida.getpixel((TAMANO_SALIDA // 2, caja[1] + 1))[3], 255)


class SiteConfigurationAdminTests(TestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media = tempfile.mkdtemp()
        cls._override = override_settings(
            MEDIA_ROOT=cls._media,
            STORAGES={
                'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage',
                            'OPTIONS': {'location': cls._media, 'base_url': '/media/'}},
                'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
            },
        )
        cls._override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._override.disable()
        shutil.rmtree(cls._media, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        from django_otp.plugins.otp_totp.models import TOTPDevice

        translation.activate('es')
        self.user = get_user_model().objects.create_superuser('raiz', 'raiz@example.com', 'x')
        device = TOTPDevice.objects.create(user=self.user, name='t', confirmed=True)
        self.client.force_login(self.user)
        session = self.client.session
        session['otp_device_id'] = device.persistent_id
        session.save()
        self.url = reverse('admin:auditoria_siteconfiguration_change', args=[1])
        SiteConfiguration.load()

    def tearDown(self):
        translation.deactivate()

    def _datos(self, **extra):
        datos = {
            'site_title': 'Agrícola', 'site_header': 'Agrícola', 'site_brand': 'Agrícola',
            'login_background_url': '', 'logo_quitar_fondo': 'on',
        }
        datos.update(extra)
        return datos

    def test_pagina_renderiza_secciones_y_vistas_previas(self):
        r = self.client.get(self.url, HTTP_HOST='localhost')
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        for texto in ('Ajustes del sitio', 'Fondo del inicio de sesión', 'ajs-mini-sidebar',
                      'name="company_logo"', 'name="logo_quitar_fondo"', 'site-config.js'):
            self.assertIn(texto, html)

    def test_subir_logo_genera_version_redonda(self):
        logo = SimpleUploadedFile('logo.png', _logo_con_fondo().read(), content_type='image/png')
        r = self.client.post(self.url, self._datos(company_logo=logo), HTTP_HOST='localhost')
        self.assertEqual(r.status_code, 302)
        cfg = SiteConfiguration.load()
        self.assertTrue(cfg.company_logo_redondo.name.startswith('site/logo-redondo'))
        self.assertIn('logo-redondo', cfg.company_logo_url)
        with cfg.company_logo_redondo.open('rb') as f:
            self.assertEqual(Image.open(f).getpixel((0, 0))[3], 0)

    def test_quitar_logo_borra_la_version_redonda(self):
        logo = SimpleUploadedFile('logo.png', _logo_con_fondo().read(), content_type='image/png')
        self.client.post(self.url, self._datos(company_logo=logo), HTTP_HOST='localhost')
        self.client.post(self.url, self._datos(**{'company_logo-clear': 'on'}), HTTP_HOST='localhost')
        cfg = SiteConfiguration.load()
        self.assertFalse(cfg.company_logo)
        self.assertFalse(cfg.company_logo_redondo)
        self.assertEqual(cfg.company_logo_url, '')

    def test_url_http_muestra_error_en_la_pagina(self):
        r = self.client.post(self.url, self._datos(login_background_url='http://x.test/a.jpg'),
                             HTTP_HOST='localhost')
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'La URL debe empezar con https://.')
