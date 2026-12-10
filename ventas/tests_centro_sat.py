"""Centro SAT: cola en segundo plano, índice de CFDI, explorador, validación y 69-B.

Sin red: el SAT se sustituye por ``SATFalso`` y los servicios públicos por mocks.
"""
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone, translation

from app.tests.otp_helpers import login_verificado
from ventas.models import CFDIDescargadoSAT, PaqueteDescargaSAT, SolicitudDescargaSAT
from ventas.services import sat_descarga_service as sat
from ventas.services import sat_worker
from ventas.tests_cfdi_parser import XML_40_INGRESO
from ventas.tests_sat_descarga import SATFalso, _MediaTemporal, _zip

UUID_VENTA = '11111111-1111-1111-1111-111111111111'
METADATA = (
    'Uuid~RfcEmisor~NombreEmisor~RfcReceptor~NombreReceptor~RfcPac~FechaEmision~FechaCertificacionSat~Monto~EfectoComprobante~Estatus~FechaCancelacion\n'
    '22222222-2222-2222-2222-222222222222~ACS0001019Z1~AGRICOLA~XEXX010101000~PANORAMA PRODUCE~SAT970701NN3~2026-03-02 10:00:00~2026-03-02 10:01:00~1500.50~I~0~2026-03-05 12:00:00\n'
    f'{UUID_VENTA}~ACS0001019Z1~AGRICOLA~XEXX010101000~PANORAMA PRODUCE~SAT970701NN3~2026-03-02 10:00:00~2026-03-02 10:01:00~100~I~0~2026-03-06 12:00:00\n'
)


class _Base(_MediaTemporal):
    def setUp(self):
        super().setUp()
        cache.clear()

    def _paquete_xml(self, **kw):
        s = self._solicitud_aceptada(estado=SolicitudDescargaSAT.Estado.DESCARGADA, **kw)
        p = PaqueteDescargaSAT.objects.create(solicitud=s, id_paquete=f'P{s.pk}')
        sat.descargar_paquete(p, SATFalso(paquetes={p.id_paquete: _zip({'venta.xml': XML_40_INGRESO})}))
        return s, p


class IndiceTests(_Base):
    def test_descargar_paquete_indexa_los_xml(self):
        s, _ = self._paquete_xml()
        cfdi = CFDIDescargadoSAT.objects.get(uuid=UUID_VENTA)
        self.assertEqual(cfdi.tipo_descarga, 'emitidos')
        self.assertTrue(cfdi.archivo)
        self.assertGreater(cfdi.total, 0)
        self.assertTrue(cfdi.conceptos)
        s.refresh_from_db()
        self.assertEqual(s.cfdis_indexados, 1)
        self.assertEqual(sat.xml_de_cfdi(cfdi), XML_40_INGRESO if isinstance(XML_40_INGRESO, bytes) else XML_40_INGRESO.encode())

    def test_metadata_agrega_cancelados_y_actualiza_estatus_sin_reemplazar_xml(self):
        self._paquete_xml()
        meta = self._solicitud_aceptada(id_solicitud='sol-meta', estado=SolicitudDescargaSAT.Estado.DESCARGADA,
                                        tipo_solicitud=SolicitudDescargaSAT.TipoSolicitud.METADATA)
        p = PaqueteDescargaSAT.objects.create(solicitud=meta, id_paquete='M1')
        sat.descargar_paquete(p, SATFalso(paquetes={'M1': _zip({'meta.txt': METADATA})}))

        solo_meta = CFDIDescargadoSAT.objects.get(uuid='22222222-2222-2222-2222-222222222222')
        self.assertEqual(solo_meta.archivo, '')
        self.assertEqual(solo_meta.estatus, 'Cancelado')
        self.assertEqual(solo_meta.total, Decimal('1500.50'))
        con_xml = CFDIDescargadoSAT.objects.get(uuid=UUID_VENTA)
        self.assertTrue(con_xml.archivo)  # el XML se conserva
        self.assertEqual(con_xml.estatus, 'Cancelado')  # pero el estatus viene del SAT


class WorkerTests(_Base):
    def test_vuelta_envia_las_solicitudes_encoladas(self):
        s = SolicitudDescargaSAT.objects.create(
            tipo='emitidos', fecha_inicio=date(2026, 3, 1), fecha_fin=date(2026, 3, 31),
            estado=SolicitudDescargaSAT.Estado.ENVIANDO, rfc_contraparte='XEXX010101000',
            tipo_comprobante='I',
        )
        falso = SATFalso()
        self.assertEqual(sat_worker.procesar_una_vuelta(falso), 1)
        s.refresh_from_db()
        self.assertEqual(s.estado, SolicitudDescargaSAT.Estado.ACEPTADA)
        self.assertEqual(s.id_solicitud, 'sol-1')
        _, kw = falso.llamadas[0]
        self.assertEqual(kw.get('rfc_receptor'), 'XEXX010101000')
        self.assertEqual(kw.get('tipo_comprobante'), 'I')

    def test_sin_firma_marca_error(self):
        s = SolicitudDescargaSAT.objects.create(
            tipo='emitidos', fecha_inicio=date(2026, 3, 1), fecha_fin=date(2026, 3, 31),
            estado=SolicitudDescargaSAT.Estado.ENVIANDO,
        )
        with mock.patch.object(sat, 'crear_cliente', side_effect=sat.ConfiguracionSATError('Falta e.firma')):
            sat_worker.procesar_una_vuelta()
        s.refresh_from_db()
        self.assertEqual(s.estado, SolicitudDescargaSAT.Estado.ERROR)

    def test_no_verifica_antes_del_intervalo(self):
        self._solicitud_aceptada(ultima_verificacion=timezone.now())
        self.assertEqual(sat_worker.procesar_una_vuelta(SATFalso()), 0)

    @override_settings(SAT_WORKER_AUTOSTART=False)
    def test_despertar_respeta_el_interruptor(self):
        self.assertFalse(sat_worker.despertar())


class _AdminBase(_Base):
    def setUp(self):
        super().setUp()
        translation.activate('es')
        self.addCleanup(translation.deactivate)
        self.user = get_user_model().objects.create_superuser('sat', 'sat@example.com', 'x')
        login_verificado(self.client, self.user)
        despertar = mock.patch.object(sat_worker, 'despertar', return_value=True)
        self.despertar = despertar.start()
        self.addCleanup(despertar.stop)

    def url(self, nombre, *args):
        return reverse(f'admin:ventas_solicituddescargasat_{nombre}', args=args)


class CentroPaginaTests(_AdminBase):
    def test_lista_redirige_al_centro_y_la_pagina_carga(self):
        resp = self.client.get(reverse('admin:ventas_solicituddescargasat_changelist'))
        self.assertRedirects(resp, self.url('centro'), fetch_redirect_response=False)
        with mock.patch.object(sat, 'esta_configurado', return_value=False):
            resp = self.client.get(self.url('centro'), {'tab': 'explorar'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['tab'], 'explorar')
        self.assertFalse(resp.context['firma']['ok'])
        self.assertContains(resp, 'Nueva solicitud')

    def test_estado_serializa_la_linea_de_estaciones(self):
        self._solicitud_aceptada()
        SolicitudDescargaSAT.objects.create(tipo='recibidos', fecha_inicio=date(2026, 1, 1), fecha_fin=date(2026, 1, 31),
                                            estado=SolicitudDescargaSAT.Estado.RECHAZADA, id_solicitud='x', mensaje='No')
        datos = self.client.get(self.url('centro_estado'), {'limite': 'abc'}).json()
        self.assertEqual(datos['en_curso'], 1)
        por_estado = {s['estado']: s for s in datos['solicitudes']}
        self.assertEqual(por_estado['aceptada']['alcanzada'], 1)
        self.assertTrue(por_estado['aceptada']['activa'])
        self.assertEqual(por_estado['rechazada']['sello'], 'Rechazada')
        self.assertFalse(por_estado['rechazada']['activa'])


class SolicitarTests(_AdminBase):
    def _post(self, **datos):
        base = {'tipo': 'emitidos', 'tipo_solicitud': 'CFDI', 'fecha_inicio': '2026-03-01', 'fecha_fin': '2026-03-31'}
        base.update(datos)
        with mock.patch.object(sat, 'esta_configurado', return_value=True):
            return self.client.post(self.url('centro_solicitar'), base)

    def test_encola_y_despierta_al_hilo(self):
        resp = self._post(rfc_contraparte='xexx010101000', tipo_comprobante='E')
        self.assertEqual(resp.status_code, 201, resp.content)
        s = SolicitudDescargaSAT.objects.get()
        self.assertEqual(s.estado, SolicitudDescargaSAT.Estado.ENVIANDO)
        self.assertEqual(s.rfc_contraparte, 'XEXX010101000')
        self.assertEqual(s.tipo_comprobante, 'E')
        self.assertEqual(s.creado_por, self.user)
        self.despertar.assert_called()

    def test_errores_por_campo(self):
        resp = self._post(fecha_inicio='', rfc_contraparte='NOESRFC')
        self.assertEqual(resp.status_code, 422)
        self.assertIn('fecha_inicio', resp.json()['errores'])
        self.assertIn('rfc_contraparte', resp.json()['errores'])

    def test_por_uuid_no_exige_periodo(self):
        resp = self._post(fecha_inicio='', fecha_fin='', uuid_buscado=UUID_VENTA.lower())
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(SolicitudDescargaSAT.objects.get().uuid_buscado, UUID_VENTA)

    def test_xml_siempre_pide_vigentes(self):
        self._post(estado_comprobante='Cancelado')
        self.assertEqual(SolicitudDescargaSAT.objects.get().estado_comprobante, 'Vigente')

    def test_repetida_en_curso(self):
        self._post()
        resp = self._post()
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(SolicitudDescargaSAT.objects.count(), 1)

    def test_sin_permiso_de_alta(self):
        usuario = get_user_model().objects.create_user('lector', 'l@example.com', 'x', is_staff=True)
        from django.contrib.auth.models import Permission
        usuario.user_permissions.add(Permission.objects.get(codename='view_solicituddescargasat'))
        login_verificado(self.client, usuario)
        self.assertEqual(self._post().status_code, 403)


class ExplorarTests(_AdminBase):
    def setUp(self):
        super().setUp()
        self.solicitud, self.paquete = self._paquete_xml()
        self.cfdi = CFDIDescargadoSAT.objects.get(uuid=UUID_VENTA)

    def _explorar(self, **params):
        return self.client.get(self.url('centro_explorar'), params).json()

    def test_filtros_basicos(self):
        self.assertEqual(self._explorar()['total'], 1)
        self.assertEqual(self._explorar(sistema='faltan')['total'], 1)
        self.assertEqual(self._explorar(sistema='cargados')['total'], 0)
        self.assertEqual(self._explorar(q=self.cfdi.receptor_rfc)['total'], 1)
        self.assertEqual(self._explorar(q='NADIE')['total'], 0)
        termino = self.cfdi.conceptos.split()[0]
        self.assertEqual(self._explorar(producto=termino)['total'], 1)
        self.assertEqual(self._explorar(producto='zzzz')['total'], 0)
        self.assertEqual(self._explorar(monto_min=str(self.cfdi.total + 1))['total'], 0)
        self.assertEqual(self._explorar(subtipo=self.cfdi.subtipo)['total'], 1)
        self.assertEqual(self._explorar(estatus='Cancelado')['total'], 0)
        self.assertEqual(self._explorar(monto_min='abc')['total'], 1)  # valores inválidos se ignoran

    def test_exportar_csv_y_zip(self):
        resp = self.client.get(self.url('centro_exportar'), {'formato': 'csv'})
        self.assertIn(UUID_VENTA, resp.content.decode('utf-8-sig'))
        resp = self.client.get(self.url('centro_exportar'), {'formato': 'zip'})
        self.assertEqual(resp['Content-Type'], 'application/zip')
        resp = self.client.get(self.url('centro_xml', self.cfdi.pk))
        self.assertEqual(resp.status_code, 200)

    def test_seleccion_abre_la_revision_de_importacion(self):
        resp = self.client.post(self.url('centro_importar'), {'id': [self.cfdi.pk]})
        url = resp.json()['url']
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['step'], 'confirm', resp.context.get('errores_upload'))
        self.assertEqual(resp.context['previews'][0]['parsed']['uuid'], UUID_VENTA)

    def test_seleccion_de_otro_usuario_no_sirve(self):
        url = self.client.post(self.url('centro_importar'), {'id': [self.cfdi.pk]}).json()['url']
        otro = get_user_model().objects.create_superuser('otro', 'o@example.com', 'x')
        login_verificado(self.client, otro)
        resp = self.client.get(url)
        self.assertEqual(resp.context['step'], 'upload')
        self.assertIn('expiró', resp.context['errores_upload'][0])


class ValidarYListaTests(_AdminBase):
    def test_validar_completa_datos_desde_el_indice(self):
        self._paquete_xml()
        CFDIDescargadoSAT.objects.filter(uuid=UUID_VENTA).update(emisor_rfc='ACS0001019Z1')
        cfdi = CFDIDescargadoSAT.objects.get(uuid=UUID_VENTA)
        respuesta = {'Estado': 'Cancelado', 'CodigoEstatus': 'S - Comprobante obtenido satisfactoriamente.',
                     'EsCancelable': 'No cancelable', 'EstatusCancelacion': '', 'ValidacionEFOS': '200'}
        with mock.patch.object(sat, 'consultar_estado', return_value=respuesta) as consulta:
            datos = self.client.post(self.url('centro_validar'), {'uuid': UUID_VENTA.lower()}).json()
        self.assertTrue(datos['ok'])
        self.assertEqual(datos['origen'], 'descargados')
        consulta.assert_called_once_with(cfdi.emisor_rfc, cfdi.receptor_rfc, cfdi.total, UUID_VENTA)
        cfdi.refresh_from_db()
        self.assertEqual(cfdi.estatus, 'Cancelado')

    def test_validar_pide_datos_si_no_conoce_el_uuid(self):
        resp = self.client.post(self.url('centro_validar'), {'uuid': '33333333-3333-3333-3333-333333333333'})
        self.assertEqual(resp.status_code, 422)
        self.assertIn('rfc_emisor', resp.json()['errores'])

    def test_lista_69b(self):
        lista = {'actualizada': timezone.now().isoformat(),
                 'rfcs': {'AAA010101AAA': ['EMPRESA FANTASMA', 'Definitivo']}}
        with mock.patch.object(sat, 'lista_69b', return_value=lista):
            datos = self.client.post(self.url('centro_69b'), {'rfcs': 'aaa010101aaa, BBB010101BBB'}).json()
        self.assertEqual(datos['en_lista'], 1)
        self.assertEqual(datos['resultados'][0]['situacion'], 'Definitivo')
        resp = self.client.post(self.url('centro_69b'), {'rfcs': 'malo'})
        self.assertEqual(resp.status_code, 422)

    def test_lista_69b_de_mis_contrapartes(self):
        self._paquete_xml(tipo='recibidos')
        CFDIDescargadoSAT.objects.update(emisor_rfc='AAA010101AAA', emisor_nombre='PROVEEDOR')
        lista = {'actualizada': timezone.now().isoformat(), 'rfcs': {}}
        with mock.patch.object(sat, 'lista_69b', return_value=lista):
            resp = self.client.post(self.url('centro_69b'), {'alcance': 'contrapartes', 'rfcs': ''})
        self.assertEqual(resp['Content-Type'], 'application/json', resp.content[:300])
        self.assertEqual(resp.json()['revisados'], 1)

    def test_lista_69b_parsea_el_csv_del_sat(self):
        csv_sat = ('linea1\nlinea2\nlinea3\n'
                   '1,"AAA010101AAA","EMPRESA FANTASMA","Definitivo"\n'
                   '2,"CCC010101CCC","OTRA","Desvirtuado"\n').encode('windows-1250')
        respuesta = mock.Mock(content=csv_sat, raise_for_status=lambda: None)
        with mock.patch('requests.get', return_value=respuesta):
            datos = sat.lista_69b(forzar=True)
        self.assertEqual(datos['rfcs']['CCC010101CCC'], ['OTRA', 'Desvirtuado'])
        # La segunda consulta no va a la red.
        with mock.patch('requests.get', side_effect=AssertionError('no debe pedir')):
            self.assertIn('AAA010101AAA', sat.lista_69b()['rfcs'])


class CandadoSinCacheTests(_Base):
    def test_sin_cache_el_hilo_igual_trabaja(self):
        with mock.patch.object(sat_worker.cache, 'add', return_value=None):
            self.assertTrue(sat_worker._tomar_candado('t'))

    def test_otro_proceso_con_candado_bloquea(self):
        with mock.patch.object(sat_worker.cache, 'add', return_value=False), \
             mock.patch.object(sat_worker.cache, 'get', return_value='otro'):
            self.assertFalse(sat_worker._tomar_candado('t'))
