"""Descarga Masiva de CFDI desde el SAT con la e.firma de la empresa.

Flujo del servicio web del SAT (asíncrono):

1. ``solicitar``: se pide un periodo y el SAT devuelve un ``IdSolicitud``.
2. ``verificar``: se consulta el estado; al terminar entrega ids de paquetes.
3. ``descargar_paquete``: cada paquete es un ZIP (base64) con los XML.

Los XML descargados no se importan solos: pasan por la misma pantalla de
revisión que la importación masiva manual (cliente, producto, sucursal,
cuenta), así que esta capa solo trae y guarda los paquetes.

Solo se piden CFDI **vigentes** (nota del cliente: los cancelados no se suben).
La e.firma se lee del entorno; nunca se registra en logs.
"""
from __future__ import annotations

import base64
import binascii
import io
import logging
import zipfile
from datetime import date, datetime, time

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from ..cfdi_parser import MAX_XML_BYTES
from ..models import PaqueteDescargaSAT, SolicitudDescargaSAT

logger = logging.getLogger(__name__)

COD_EXITO = '5000'
COD_SIN_INFORMACION = '5004'
ESTADO_COMPROBANTE = 'Vigente'
TIPO_SOLICITUD = 'CFDI'

# Límites al abrir un paquete (protección contra ZIP bombs).
MAX_ARCHIVOS_POR_PAQUETE = 20_000
MAX_BYTES_DESCOMPRIMIDOS = 300 * 1024 * 1024  # 300 MB

# EstadoSolicitud del SAT → estado local.
_ESTADOS_SAT = {
    1: SolicitudDescargaSAT.Estado.ACEPTADA,
    2: SolicitudDescargaSAT.Estado.EN_PROCESO,
    3: SolicitudDescargaSAT.Estado.TERMINADA,
    4: SolicitudDescargaSAT.Estado.ERROR,
    5: SolicitudDescargaSAT.Estado.RECHAZADA,
    6: SolicitudDescargaSAT.Estado.VENCIDA,
}


class DescargaSATError(Exception):
    """Fallo al hablar con el SAT o al procesar un paquete."""


class ConfiguracionSATError(DescargaSATError):
    """Falta la e.firma o no se puede abrir (archivo, llave o contraseña)."""


# ── e.firma ──────────────────────────────────────────────────────────────────

def _leer_bytes(b64: str, ruta: str, nombre: str) -> bytes:
    if b64:
        try:
            return base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ConfiguracionSATError(f'{nombre} en base64 no es válido.') from exc
    if ruta:
        try:
            with open(ruta, 'rb') as fh:
                return fh.read()
        except OSError as exc:
            raise ConfiguracionSATError(f'No se pudo leer el archivo de {nombre}.') from exc
    raise ConfiguracionSATError(f'Falta configurar {nombre} de la e.firma.')


def esta_configurado() -> bool:
    """True si existen certificado, llave y contraseña (sin validarlos)."""
    return bool(
        (settings.SAT_EFIRMA_CER_B64 or settings.SAT_EFIRMA_CER_PATH)
        and (settings.SAT_EFIRMA_KEY_B64 or settings.SAT_EFIRMA_KEY_PATH)
        and settings.SAT_EFIRMA_PASSWORD
    )


def cargar_firma():
    """Abre la e.firma configurada y devuelve un ``satcfdi`` Signer."""
    cer = _leer_bytes(settings.SAT_EFIRMA_CER_B64, settings.SAT_EFIRMA_CER_PATH, 'el certificado (.cer)')
    key = _leer_bytes(settings.SAT_EFIRMA_KEY_B64, settings.SAT_EFIRMA_KEY_PATH, 'la llave privada (.key)')
    if not settings.SAT_EFIRMA_PASSWORD:
        raise ConfiguracionSATError('Falta la contraseña de la e.firma (SAT_EFIRMA_PASSWORD).')
    try:
        from satcfdi.models import Signer
    except ImportError as exc:  # pragma: no cover - dependencia instalada en requirements
        raise ConfiguracionSATError('Falta instalar satcfdi.') from exc
    try:
        return Signer.load(certificate=cer, key=key, password=settings.SAT_EFIRMA_PASSWORD)
    except Exception as exc:
        # El mensaje original puede variar; nunca incluye la contraseña.
        raise ConfiguracionSATError(
            'No se pudo abrir la e.firma: revisa que el .cer y la .key sean de la misma '
            'firma y que la contraseña sea correcta.'
        ) from exc


def validar_configuracion() -> str:
    """Abre la e.firma y devuelve el RFC. Lanza ConfiguracionSATError."""
    return cargar_firma().rfc


def crear_cliente():
    """Cliente del SAT con timeout en cada petición HTTP."""
    import requests
    from lxml import etree
    from satcfdi.exceptions import ResponseError
    from satcfdi.pacs.sat import SAT
    from satcfdi.utils import parser

    timeout = settings.SAT_HTTP_TIMEOUT

    class _SATConTimeout(SAT):
        # satcfdi no pone timeout; una petición colgada bloquearía al worker.
        def _request(self, soap_url, data, soap_action, needs_token_fn, verify=True):
            response = requests.post(
                url=soap_url,
                data=data,
                headers=self._get_headers(soap_action, needs_token_fn=needs_token_fn),
                verify=verify,
                timeout=timeout,
            )
            if not response.ok:
                raise ResponseError(response)
            return etree.fromstring(response.content, parser=parser)

    return _SATConTimeout(signer=cargar_firma())


def _llamar(nombre: str, fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ConfiguracionSATError:
        raise
    except Exception as exc:
        logger.warning('SAT %s falló: %s', nombre, type(exc).__name__)
        raise DescargaSATError(
            'El SAT no respondió correctamente. Intenta de nuevo en unos minutos.'
        ) from exc


# ── Solicitud ────────────────────────────────────────────────────────────────

def solicitud_abierta(tipo: str, fecha_inicio: date, fecha_fin: date, rfc_contraparte: str = ''):
    """Solicitud aún en curso con los mismos parámetros (el SAT rechaza duplicados)."""
    return SolicitudDescargaSAT.objects.filter(
        tipo=tipo, fecha_inicio=fecha_inicio, fecha_fin=fecha_fin,
        rfc_contraparte=(rfc_contraparte or '').strip().upper(),
        estado__in=SolicitudDescargaSAT.ESTADOS_ABIERTOS,
    ).first()


def validar_periodo(fecha_inicio: date, fecha_fin: date) -> None:
    if fecha_inicio > fecha_fin:
        raise ValueError('La fecha inicial no puede ser posterior a la final.')
    if fecha_fin > timezone.localdate():
        raise ValueError('La fecha final no puede estar en el futuro.')


def solicitar(solicitud: SolicitudDescargaSAT, cliente=None) -> SolicitudDescargaSAT:
    """Envía la solicitud al SAT y guarda el resultado (aceptada, rechazada o error).

    ``solicitud`` llega sin guardar con tipo y periodo. Los fallos del SAT no se
    lanzan: quedan registrados en el estado y el mensaje para que se vean en el admin.
    """
    validar_periodo(solicitud.fecha_inicio, solicitud.fecha_fin)
    cliente = cliente or crear_cliente()
    rfc = cliente.signer.rfc
    solicitud.rfc_solicitante = rfc
    contraparte = (solicitud.rfc_contraparte or '').strip().upper()
    solicitud.rfc_contraparte = contraparte

    argumentos = {
        'fecha_inicial': datetime.combine(solicitud.fecha_inicio, time.min),
        'fecha_final': datetime.combine(solicitud.fecha_fin, time(23, 59, 59)),
        'tipo_solicitud': TIPO_SOLICITUD,
        'estado_comprobante': ESTADO_COMPROBANTE,
    }
    try:
        if solicitud.tipo == SolicitudDescargaSAT.Tipo.RECIBIDOS:
            if contraparte:
                argumentos['rfc_emisor'] = contraparte
            respuesta = _llamar(
                'solicitud recibidos', cliente.recover_comprobante_received_request,
                rfc_receptor=rfc, **argumentos,
            )
        else:
            if contraparte:
                argumentos['rfc_receptor'] = contraparte
            respuesta = _llamar(
                'solicitud emitidos', cliente.recover_comprobante_emitted_request,
                rfc_emisor=rfc, **argumentos,
            )
    except DescargaSATError as exc:
        solicitud.estado = SolicitudDescargaSAT.Estado.ERROR
        solicitud.mensaje = str(exc)
        solicitud.save()
        return solicitud

    codigo = str(respuesta.get('CodEstatus') or '')
    solicitud.codigo_estatus = codigo
    solicitud.mensaje = respuesta.get('Mensaje') or ''
    id_solicitud = respuesta.get('IdSolicitud') or None
    if codigo == COD_EXITO and id_solicitud:
        solicitud.id_solicitud = id_solicitud
        solicitud.estado = SolicitudDescargaSAT.Estado.ACEPTADA
    else:
        solicitud.estado = SolicitudDescargaSAT.Estado.RECHAZADA
    solicitud.save()
    logger.info(
        'Solicitud SAT %s %s->%s: %s (%s)', solicitud.tipo, solicitud.fecha_inicio,
        solicitud.fecha_fin, solicitud.estado, codigo,
    )
    return solicitud


# ── Verificación y descarga ──────────────────────────────────────────────────

def verificar(solicitud: SolicitudDescargaSAT, cliente=None) -> SolicitudDescargaSAT:
    """Consulta el estado en el SAT y, si terminó, descarga los paquetes pendientes."""
    if not solicitud.id_solicitud or solicitud.estado not in SolicitudDescargaSAT.ESTADOS_ABIERTOS:
        return solicitud
    cliente = cliente or crear_cliente()

    if solicitud.estado != SolicitudDescargaSAT.Estado.TERMINADA:
        try:
            resultado = _llamar('verificación', cliente.recover_comprobante_status, solicitud.id_solicitud)
        except DescargaSATError as exc:
            solicitud.mensaje = str(exc)
            solicitud.ultima_verificacion = timezone.now()
            solicitud.save(update_fields=['mensaje', 'ultima_verificacion', 'actualizado_en'])
            return solicitud
        _aplicar_resultado(solicitud, resultado)

    if solicitud.estado == SolicitudDescargaSAT.Estado.TERMINADA:
        _descargar_pendientes(solicitud, cliente)
    return solicitud


def _aplicar_resultado(solicitud: SolicitudDescargaSAT, resultado: dict) -> None:
    codigo_solicitud = str(resultado.get('CodigoEstadoSolicitud') or '')
    estado = _ESTADOS_SAT.get(resultado.get('EstadoSolicitud'), SolicitudDescargaSAT.Estado.ERROR)
    if codigo_solicitud == COD_SIN_INFORMACION:
        estado = SolicitudDescargaSAT.Estado.SIN_DATOS

    with transaction.atomic():
        solicitud.estado = estado
        solicitud.codigo_estatus = codigo_solicitud or str(resultado.get('CodEstatus') or '')
        solicitud.mensaje = resultado.get('Mensaje') or ''
        solicitud.numero_cfdis = int(resultado.get('NumeroCFDIs') or 0)
        solicitud.ultima_verificacion = timezone.now()
        solicitud.save()
        for id_paquete in resultado.get('IdsPaquetes') or []:
            PaqueteDescargaSAT.objects.get_or_create(solicitud=solicitud, id_paquete=id_paquete)


def _descargar_pendientes(solicitud: SolicitudDescargaSAT, cliente) -> None:
    pendientes = [p for p in solicitud.paquetes.all() if not p.descargado]
    for paquete in pendientes:
        try:
            descargar_paquete(paquete, cliente)
        except DescargaSATError as exc:
            solicitud.mensaje = f'Paquete {paquete.id_paquete}: {exc}'
            solicitud.save(update_fields=['mensaje', 'actualizado_en'])
            return
    if solicitud.paquetes.exists():
        solicitud.estado = SolicitudDescargaSAT.Estado.DESCARGADA
        solicitud.save(update_fields=['estado', 'actualizado_en'])


def descargar_paquete(paquete: PaqueteDescargaSAT, cliente) -> PaqueteDescargaSAT:
    respuesta, contenido_b64 = _llamar(
        'descarga', cliente.recover_comprobante_download, paquete.id_paquete,
    )
    codigo = str((respuesta or {}).get('CodEstatus') or '')
    if codigo != COD_EXITO or not contenido_b64:
        mensaje = (respuesta or {}).get('Mensaje') or 'sin contenido'
        raise DescargaSATError(f'El SAT no entregó el paquete ({codigo}: {mensaje}).')
    try:
        datos = base64.b64decode(contenido_b64)
    except (binascii.Error, ValueError) as exc:
        raise DescargaSATError('El paquete del SAT no es base64 válido.') from exc

    xmls = extraer_xml(datos)
    paquete.archivo.save(f'{paquete.id_paquete}.zip', ContentFile(datos), save=False)
    paquete.numero_xml = len(xmls)
    paquete.descargado_en = timezone.now()
    paquete.save()
    logger.info('Paquete SAT %s descargado: %s XML', paquete.id_paquete, paquete.numero_xml)
    return paquete


def sincronizar_pendientes(cliente=None) -> list[SolicitudDescargaSAT]:
    """Verifica todas las solicitudes abiertas. Pensado para cron o worker."""
    abiertas = list(SolicitudDescargaSAT.objects.filter(
        estado__in=SolicitudDescargaSAT.ESTADOS_ABIERTOS, id_solicitud__isnull=False,
    ))
    if not abiertas:
        return []
    cliente = cliente or crear_cliente()
    return [verificar(solicitud, cliente) for solicitud in abiertas]


# ── Paquetes ─────────────────────────────────────────────────────────────────

def extraer_xml(datos: bytes) -> list[tuple[str, bytes, str]]:
    """Devuelve ``(nombre, bytes, 'xml')`` de cada XML del ZIP, con límites de tamaño."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(datos))
    except zipfile.BadZipFile as exc:
        raise DescargaSATError('El paquete del SAT no es un ZIP válido.') from exc

    with zf:
        entradas = [i for i in zf.infolist() if not i.is_dir() and i.filename.lower().endswith('.xml')]
        if len(entradas) > MAX_ARCHIVOS_POR_PAQUETE:
            raise DescargaSATError('El paquete tiene demasiados archivos.')
        if sum(i.file_size for i in entradas) > MAX_BYTES_DESCOMPRIMIDOS:
            raise DescargaSATError('El paquete descomprimido es demasiado grande.')
        resultado = []
        for info in entradas:
            if info.file_size > MAX_XML_BYTES:
                raise DescargaSATError(f'{info.filename} excede el tamaño máximo de un CFDI.')
            nombre = info.filename.rsplit('/', 1)[-1]
            resultado.append((nombre, zf.read(info), 'xml'))
        return resultado


def archivos_de_paquete(paquete_id: int) -> list[tuple[str, bytes, str]]:
    """XML de un paquete descargado, listos para la importación masiva."""
    paquete = PaqueteDescargaSAT.objects.filter(pk=paquete_id).first()
    if paquete is None or not paquete.descargado:
        raise DescargaSATError('El paquete no existe o aún no se descarga.')
    with paquete.archivo.open('rb') as fh:
        return extraer_xml(fh.read())
