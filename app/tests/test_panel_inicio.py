"""
Panel de inicio del admin (templates/admin/index.html + panel_datos).

La página se pinta con skeletons y pide sus cifras a ``panel_datos``;
aquí se cubren el acceso, los accesos directos y el fragmento.
"""
import json
import re

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import translation

from app.tests.otp_helpers import login_verificado
from app.views import _variacion


class PanelInicioTests(TestCase):
    def setUp(self):
        translation.activate('es')
        self.admin = User.objects.create_superuser('panel_admin', 'p@example.com', 'x')

    def tearDown(self):
        translation.deactivate()

    def test_indice_trae_skeletons_y_accesos_nuevos(self):
        login_verificado(self.client, self.admin)
        resp = self.client.get(reverse('admin:index'))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn('panel-esqueleto', html)
        self.assertIn(reverse('panel_datos'), html)
        # Sólo la barra de accesos (la barra lateral también enlaza estas páginas).
        accesos = re.search(r'<nav class="panel-accesos".*?</nav>', html, re.S).group(0)
        self.assertIn(reverse('admin:ventas_solicituddescargasat_centro'), accesos)
        self.assertIn(reverse('admin:ventas_cliente_conciliacion'), accesos)
        self.assertNotIn(reverse('admin:app_list', args=['catalogo']), accesos)
        self.assertNotIn(reverse('admin:app_list', args=['auditoria']), accesos)

    def test_fragmento_con_cifras_y_series(self):
        login_verificado(self.client, self.admin)
        resp = self.client.get(reverse('panel_datos'))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn('Cartera por cobrar', html)
        series = json.loads(re.search(r'id="panelSeries">(.*?)</script>', html, re.S).group(1))
        self.assertEqual(len(series['meses']), 6)
        self.assertEqual(len(series['compras']), 6)

    def test_fragmento_exige_staff(self):
        resp = self.client.get(reverse('panel_datos'))
        self.assertEqual(resp.status_code, 302)
        normal = User.objects.create_user('panel_normal', password='x')
        login_verificado(self.client, normal)
        resp = self.client.get(reverse('panel_datos'))
        self.assertEqual(resp.status_code, 302)

    def test_variacion_sin_base_no_inventa_menos_cien(self):
        self.assertIsNone(_variacion(0, 1000))
        self.assertIsNone(_variacion(500, 0))
        self.assertAlmostEqual(_variacion(150, 100), 50.0)
