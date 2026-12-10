"""Descarga Masiva del SAT: solicitud, verificación, descarga e importación.

No hay red: el cliente del SAT se sustituye por ``SATFalso``.
"""
import base64
import io
import shutil
import tempfile
import zipfile
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from app.tests.otp_helpers import login_verificado
from ventas.models import PaqueteDescargaSAT, SolicitudDescargaSAT
from ventas.services import sat_descarga_service as sat
from ventas.tests_cfdi_parser import XML_40_INGRESO

RFC = 'ACS0001019Z1'


def _zip(archivos):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        for nombre, contenido in archivos.items():
            zf.writestr(nombre, contenido)
    return buf.getvalue()


class SATFalso:
    def __init__(self, solicitud=None, estado=None, paquetes=None, error=None):
        self.signer = SimpleNamespace(rfc=RFC)
        self.solicitud = solicitud or {'IdSolicitud': 'sol-1', 'CodEstatus': '5000', 'Mensaje': 'Solicitud Aceptada'}
        self.estado = estado
        self.paquetes = paquetes or {}
        self.error = error
        self.llamadas = []

    def recover_comprobante_emitted_request(self, **kw):
        self.llamadas.append(('emitidos', kw))
        if self.error:
            raise self.error
        return self.solicitud

    def recover_comprobante_received_request(self, **kw):
        self.llamadas.append(('recibidos', kw))
        return self.solicitud

    def recover_comprobante_status(self, id_solicitud):
        self.llamadas.append(('estado', id_solicitud))
        return self.estado

    def recover_comprobante_download(self, id_paquete):
        self.llamadas.append(('descarga', id_paquete))
        datos = self.paquetes[id_paquete]
        return {'CodEstatus': '5000', 'Mensaje': 'OK'}, base64.b64encode(datos).decode()


class _MediaTemporal(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.override = override_settings(
            MEDIA_ROOT=self.media,
            STORAGES={
                'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
            },
        )
        self.override.enable()

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def _solicitud_aceptada(self, **kw):
        datos = dict(tipo='emitidos', fecha_inicio=date(2026, 3, 1), fecha_fin=date(2026, 7, 31),
                     id_solicitud='sol-1', estado=SolicitudDescargaSAT.Estado.ACEPTADA)
        datos.update(kw)
        return SolicitudDescargaSAT.objects.create(**datos)


class SolicitarTests(_MediaTemporal):
    def test_emitidos_pide_solo_vigentes_del_dia_completo(self):
        cliente = SATFalso()
        s = sat.solicitar(SolicitudDescargaSAT(tipo='emitidos', fecha_inicio=date(2026, 3, 1),
                                               fecha_fin=date(2026, 7, 31)), cliente)
        tipo, kw = cliente.llamadas[0]
        self.assertEqual(tipo, 'emitidos')
        self.assertEqual(kw['rfc_emisor'], RFC)
        self.assertEqual(kw['estado_comprobante'], 'Vigente')
        self.assertEqual(kw['tipo_solicitud'], 'CFDI')
        self.assertEqual(kw['fecha_inicial'], datetime(2026, 3, 1, 0, 0))
        self.assertEqual(kw['fecha_final'], datetime.combine(date(2026, 7, 31), time(23, 59, 59)))
        self.assertEqual(s.estado, SolicitudDescargaSAT.Estado.ACEPTADA)
        self.assertEqual(s.id_solicitud, 'sol-1')
        self.assertEqual(s.rfc_solicitante, RFC)

    def test_emitidos_filtrados_por_cliente(self):
        cliente = SATFalso()
        s = sat.solicitar(SolicitudDescargaSAT(tipo='emitidos', fecha_inicio=date(2026, 3, 1),
                                               fecha_fin=date(2026, 7, 31), rfc_contraparte=' xexx010101000'), cliente)
        _, kw = cliente.llamadas[0]
        self.assertEqual(kw['rfc_receptor'], 'XEXX010101000')
        self.assertEqual(s.rfc_contraparte, 'XEXX010101000')

    def test_recibidos_usa_rfc_receptor(self):
        cliente = SATFalso()
        sat.solicitar(SolicitudDescargaSAT(tipo='recibidos', fecha_inicio=date(2026, 1, 1),
                                           fecha_fin=date(2026, 1, 31)), cliente)
        tipo, kw = cliente.llamadas[0]
        self.assertEqual(tipo, 'recibidos')
        self.assertEqual(kw['rfc_receptor'], RFC)

    def test_rechazo_del_sat_queda_registrado(self):
        cliente = SATFalso(solicitud={'CodEstatus': '5005', 'Mensaje': 'Solicitud duplicada'})
        s = sat.solicitar(SolicitudDescargaSAT(tipo='emitidos', fecha_inicio=date(2026, 1, 1),
                                               fecha_fin=date(2026, 1, 2)), cliente)
        self.assertEqual(s.estado, SolicitudDescargaSAT.Estado.RECHAZADA)
        self.assertIsNone(s.id_solicitud)
        self.assertEqual(s.mensaje, 'Solicitud duplicada')

    def test_falla_de_red_queda_como_error(self):
        cliente = SATFalso(error=ConnectionError('timeout'))
        s = sat.solicitar(SolicitudDescargaSAT(tipo='emitidos', fecha_inicio=date(2026, 1, 1),
                                               fecha_fin=date(2026, 1, 2)), cliente)
        self.assertEqual(s.estado, SolicitudDescargaSAT.Estado.ERROR)
        self.assertIn('El SAT no respondió', s.mensaje)

    def test_periodo_invalido(self):
        manana = timezone.localdate() + timedelta(days=1)
        with self.assertRaises(ValueError):
            sat.validar_periodo(date(2026, 2, 1), date(2026, 1, 1))
        with self.assertRaises(ValueError):
            sat.validar_periodo(date(2026, 1, 1), manana)


class VerificarTests(_MediaTemporal):
    def test_terminada_descarga_paquetes(self):
        s = self._solicitud_aceptada()
        cliente = SATFalso(
            estado={'EstadoSolicitud': 3, 'CodigoEstadoSolicitud': '5000', 'NumeroCFDIs': 3,
                    'IdsPaquetes': ['P1', 'P2'], 'Mensaje': 'Solicitud Aceptada'},
            paquetes={
                'P1': _zip({'a.xml': '<x/>', 'b.xml': '<x/>', 'leeme.txt': 'no'}),
                'P2': _zip({'c.xml': '<x/>'}),
            },
        )
        sat.verificar(s, cliente)
        s.refresh_from_db()
        self.assertEqual(s.estado, SolicitudDescargaSAT.Estado.DESCARGADA)
        self.assertEqual(s.numero_cfdis, 3)
        p1, p2 = s.paquetes.order_by('id_paquete')
        self.assertEqual((p1.numero_xml, p2.numero_xml), (2, 1))
        self.assertTrue(p1.descargado and p2.descargado)
        self.assertEqual([n for n, _, _ in sat.archivos_de_paquete(p1.pk)], ['a.xml', 'b.xml'])

    def test_en_proceso_no_descarga(self):
        s = self._solicitud_aceptada()
        cliente = SATFalso(estado={'EstadoSolicitud': 2, 'CodigoEstadoSolicitud': '5000', 'NumeroCFDIs': 0})
        sat.verificar(s, cliente)
        self.assertEqual(s.estado, SolicitudDescargaSAT.Estado.EN_PROCESO)
        self.assertFalse(any(t == 'descarga' for t, _ in cliente.llamadas))

    def test_sin_informacion(self):
        s = self._solicitud_aceptada()
        cliente = SATFalso(estado={'EstadoSolicitud': 3, 'CodigoEstadoSolicitud': '5004', 'NumeroCFDIs': 0})
        sat.verificar(s, cliente)
        self.assertEqual(s.estado, SolicitudDescargaSAT.Estado.SIN_DATOS)

    def test_sincronizar_solo_revisa_abiertas(self):
        self._solicitud_aceptada()
        self._solicitud_aceptada(id_solicitud='sol-2', estado=SolicitudDescargaSAT.Estado.DESCARGADA)
        cliente = SATFalso(estado={'EstadoSolicitud': 2, 'NumeroCFDIs': 0})
        sat.sincronizar_pendientes(cliente)
        self.assertEqual([c for c in cliente.llamadas if c[0] == 'estado'], [('estado', 'sol-1')])


class ExtraerXmlTests(SimpleTestCase):
    def test_zip_invalido(self):
        with self.assertRaises(sat.DescargaSATError):
            sat.extraer_xml(b'no es zip')

    def test_xml_demasiado_grande(self):
        grande = _zip({'a.xml': 'x' * (sat.MAX_XML_BYTES + 1)})
        with self.assertRaises(sat.DescargaSATError):
            sat.extraer_xml(grande)


class ConfiguracionTests(SimpleTestCase):
    @override_settings(SAT_EFIRMA_CER_B64='', SAT_EFIRMA_CER_PATH='', SAT_EFIRMA_KEY_B64='',
                       SAT_EFIRMA_KEY_PATH='', SAT_EFIRMA_PASSWORD='')
    def test_sin_firma(self):
        self.assertFalse(sat.esta_configurado())
        with self.assertRaisesMessage(sat.ConfiguracionSATError, 'certificado'):
            sat.cargar_firma()

    @override_settings(SAT_EFIRMA_CER_B64='@@@', SAT_EFIRMA_KEY_B64='QQ==', SAT_EFIRMA_PASSWORD='x')
    def test_base64_invalido(self):
        with self.assertRaisesMessage(sat.ConfiguracionSATError, 'base64'):
            sat.cargar_firma()

    @override_settings(SAT_EFIRMA_CER_B64='QQ==', SAT_EFIRMA_KEY_B64='QQ==', SAT_EFIRMA_PASSWORD='secreta')
    def test_firma_invalida_no_expone_contrasena(self):
        with self.assertRaises(sat.ConfiguracionSATError) as ctx:
            sat.cargar_firma()
        self.assertNotIn('secreta', str(ctx.exception))


class ImportacionDesdePaqueteTests(_MediaTemporal):
    def setUp(self):
        super().setUp()
        translation.activate('es')  # las rutas usan i18n_patterns (/es/admin/...)
        self.addCleanup(translation.deactivate)
        self.user = get_user_model().objects.create_superuser('sat', 'sat@example.com', 'x')
        login_verificado(self.client, self.user)

    def test_paquete_abre_la_revision_de_importacion(self):
        s = self._solicitud_aceptada(estado=SolicitudDescargaSAT.Estado.DESCARGADA)
        paquete = PaqueteDescargaSAT.objects.create(solicitud=s, id_paquete='P1')
        sat.descargar_paquete(paquete, SATFalso(paquetes={'P1': _zip({'venta.xml': XML_40_INGRESO})}))

        url = reverse('admin:ventas_importar_cfdi_masivo')
        resp = self.client.get(url, {'paquete_sat': paquete.pk})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['step'], 'confirm')
        self.assertEqual(resp.context['total_archivos'], 1)
        self.assertEqual(resp.context['previews'][0]['parsed']['uuid'], '11111111-1111-1111-1111-111111111111')

    def test_paquete_inexistente_muestra_error(self):
        url = reverse('admin:ventas_importar_cfdi_masivo')
        resp = self.client.get(url, {'paquete_sat': 999})
        self.assertEqual(resp.context['step'], 'upload')
        self.assertIn('no existe', resp.context['errores_upload'][0])

    def test_admin_lista_y_formulario(self):
        self._solicitud_aceptada()
        self.assertEqual(self.client.get(reverse('admin:ventas_solicituddescargasat_changelist')).status_code, 302)
        self.assertEqual(self.client.get(reverse('admin:ventas_solicituddescargasat_add')).status_code, 200)


class ComandoTests(_MediaTemporal):
    def test_solicitar_ayer(self):
        cliente = SATFalso()
        with mock.patch.object(sat, 'crear_cliente', return_value=cliente):
            call_command('sat_descarga', 'solicitar', '--ayer', stdout=io.StringIO())
        s = SolicitudDescargaSAT.objects.get()
        ayer = timezone.localdate() - timedelta(days=1)
        self.assertEqual((s.fecha_inicio, s.fecha_fin), (ayer, ayer))
        self.assertEqual(s.estado, SolicitudDescargaSAT.Estado.ACEPTADA)
