from django.test import SimpleTestCase

from app.admin_estado import dinero, insignia, punto, texto


class AdminEstadoTests(SimpleTestCase):
    def test_texto_e_insignia_usan_clases_no_estilos(self):
        self.assertEqual(str(texto('$1.00', 'ok')), '<span class="erp-tono erp-tono--ok">$1.00</span>')
        html = str(insignia('Pagado', 'ok', icono='check'))
        self.assertIn('erp-insignia--ok', html)
        self.assertIn('fas fa-check', html)
        self.assertNotIn('style=', html)

    def test_escapa_el_valor(self):
        self.assertIn('&lt;b&gt;', str(insignia('<b>', 'aviso')))
        self.assertIn('aria-label="&lt;x&gt;"', str(punto('info', '<x>')))

    def test_tono_desconocido_falla(self):
        with self.assertRaises(ValueError):
            texto('x', 'green')

    def test_dinero(self):
        self.assertEqual(dinero(1234.5), '$1,234.50')
