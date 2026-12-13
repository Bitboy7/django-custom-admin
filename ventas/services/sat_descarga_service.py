"""Descarga Masiva de CFDI desde el SAT con la e.firma de la empresa.

Flujo del servicio web del SAT (asíncrono):

1. ``solicitar``: se pide un periodo y el SAT devuelve un ``IdSolicitud``.
2. ``verificar``: se consulta el estado; al terminar entrega ids de paquetes.
3. ``descargar_paquete``: cada paquete es un ZIP (base64) con los XML.

Los XML descargados no se importan solos: pasan por la misma pantalla de
revisión que la importación masiva manual (cliente, producto, sucursal,
cuenta), así que esta capa solo trae y guarda los paquetes.

Las descargas de XML piden solo CFDI **vigentes** (nota del cliente: los
cancelados no se suben). Los metadatos (sin XML) sí pueden traer cancelados,
para cuadrar contra el sistema. La e.firma se lee del entorno; nunca se
registra en logs.

Cada paquete descargado se indexa en ``CFDIDescargadoSAT`` para que el
Centro SAT pueda filtrar por cliente, producto o tipo sin abrir los ZIP.
"""
from __future__ import annotations

import base64
import binascii
import csv
import io
import json
import logging
import os
import re
import zipfile
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from ..cfdi_parser import MAX_XML_BYTES, classify_subtipo, parse_cfdi
from ..models import CFDIDescargadoSAT, DocumentoCFDI, PaqueteDescargaSAT, SolicitudDescargaSAT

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


def crear_cliente(con_firma=True):
    """Cliente del SAT con timeout en cada petición HTTP.

    ``con_firma=False`` sirve para servicios públicos (consulta de estado).
    """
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

    return _SATConTimeout(signer=cargar_firma() if con_firma else None)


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

def solicitud_abierta(tipo: str, fecha_inicio: date, fecha_fin: date, rfc_contraparte: str = '',
                      **filtros):
    """Solicitud aún en curso con los mismos parámetros (el SAT rechaza duplicados).

    ``filtros`` acepta tipo_solicitud, tipo_comprobante, estado_comprobante,
    complemento y uuid_buscado; los que no se pasan no se comparan.
    """
    qs = SolicitudDescargaSAT.objects.filter(
        tipo=tipo, fecha_inicio=fecha_inicio, fecha_fin=fecha_fin,
        rfc_contraparte=(rfc_contraparte or '').strip().upper(),
        estado__in=SolicitudDescargaSAT.ESTADOS_EN_CURSO,
    )
    for campo, valor in filtros.items():
        qs = qs.filter(**{campo: valor or ''}) if campo != 'tipo_solicitud' else qs.filter(tipo_solicitud=valor)
    return qs.first()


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
    if not solicitud.uuid_buscado:
        validar_periodo(solicitud.fecha_inicio, solicitud.fecha_fin)
    cliente = cliente or crear_cliente()
    rfc = cliente.signer.rfc
    solicitud.rfc_solicitante = rfc
    contraparte = (solicitud.rfc_contraparte or '').strip().upper()
    solicitud.rfc_contraparte = contraparte

    es_metadata = solicitud.tipo_solicitud == SolicitudDescargaSAT.TipoSolicitud.METADATA
    argumentos = {
        'fecha_inicial': datetime.combine(solicitud.fecha_inicio, time.min),
        'fecha_final': datetime.combine(solicitud.fecha_fin, time(23, 59, 59)),
        'tipo_solicitud': solicitud.tipo_solicitud or TIPO_SOLICITUD,
        # Los XML solo se piden vigentes; los metadatos pueden traer cancelados.
        'estado_comprobante': (solicitud.estado_comprobante or ESTADO_COMPROBANTE) if es_metadata else ESTADO_COMPROBANTE,
    }
    if solicitud.tipo_comprobante:
        argumentos['tipo_comprobante'] = solicitud.tipo_comprobante
    if solicitud.complemento:
        argumentos['complemento'] = solicitud.complemento
    try:
        if solicitud.uuid_buscado:
            respuesta = _llamar(
                'solicitud por UUID', cliente.recover_comprobante_uuid_request,
                folio=solicitud.uuid_buscado.strip(),
            )
        elif solicitud.tipo == SolicitudDescargaSAT.Tipo.RECIBIDOS:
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

    if paquete.solicitud.es_metadata:
        registros = extraer_metadata(datos)
        total = len(registros)
    else:
        registros = extraer_xml(datos)
        total = len(registros)
    paquete.archivo.save(f'{paquete.id_paquete}.zip', ContentFile(datos), save=False)
    paquete.numero_xml = total
    paquete.descargado_en = timezone.now()
    paquete.save()
    logger.info('Paquete SAT %s descargado: %s registros', paquete.id_paquete, paquete.numero_xml)
    try:
        indexar_paquete(paquete, datos=datos)
    except Exception:  # el índice es una ayuda de búsqueda: nunca bloquea la descarga
        logger.exception('No se pudo indexar el paquete SAT %s', paquete.id_paquete)
    else:
        _completar_sistema(paquete)
    return paquete


def _completar_sistema(paquete: PaqueteDescargaSAT) -> None:
    """Con el XML recién llegado, completa documentos que ya están en el sistema.

    Solo toca CFDI cuyo UUID ya existe en ``DocumentoCFDI``: adjunta el XML si
    falta y completa el detalle por factura de los REP. Nunca crea documentos.
    """
    from .cuadre_sat_service import completar_desde_sat

    uuids = list(
        DocumentoCFDI.objects.filter(uuid__in=paquete.cfdis.values('uuid')).values_list('uuid', flat=True)
    )
    if not uuids:
        return
    try:
        conteo = completar_desde_sat(uuids=uuids)
        logger.info('Paquete SAT %s: %s XML adjuntados a documentos del sistema',
                    paquete.id_paquete, conteo['adjuntados'])
    except Exception:  # completar es una mejora: nunca bloquea la descarga
        logger.exception('No se pudo completar el sistema con el paquete SAT %s', paquete.id_paquete)


def sincronizar_pendientes(cliente=None) -> list[SolicitudDescargaSAT]:
    """Envía las solicitudes en cola y verifica las abiertas. Pensado para cron o worker."""
    por_enviar = list(SolicitudDescargaSAT.objects.filter(estado=SolicitudDescargaSAT.Estado.ENVIANDO))
    abiertas = list(SolicitudDescargaSAT.objects.filter(
        estado__in=SolicitudDescargaSAT.ESTADOS_ABIERTOS, id_solicitud__isnull=False,
    ))
    if not (por_enviar or abiertas):
        return []
    try:
        cliente = cliente or crear_cliente()
    except ConfiguracionSATError as exc:
        for solicitud in por_enviar:
            marcar_error(solicitud, str(exc))
        raise
    resultado = [enviar(solicitud, cliente) for solicitud in por_enviar]
    return resultado + [verificar(solicitud, cliente) for solicitud in abiertas]


def marcar_error(solicitud: SolicitudDescargaSAT, mensaje: str) -> None:
    solicitud.estado = SolicitudDescargaSAT.Estado.ERROR
    solicitud.mensaje = mensaje
    solicitud.save(update_fields=['estado', 'mensaje', 'actualizado_en'])


def enviar(solicitud: SolicitudDescargaSAT, cliente=None) -> SolicitudDescargaSAT:
    """Envía al SAT una solicitud que quedó en cola (estado ``enviando``)."""
    try:
        return solicitar(solicitud, cliente)
    except (ValueError, ConfiguracionSATError) as exc:
        marcar_error(solicitud, str(exc))
        return solicitud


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


def extraer_metadata(datos: bytes) -> list[dict]:
    """Registros del TXT de metadatos (campos separados por ``~``)."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(datos))
    except zipfile.BadZipFile as exc:
        raise DescargaSATError('El paquete del SAT no es un ZIP válido.') from exc
    registros = []
    with zf:
        for info in zf.infolist():
            if info.is_dir() or not info.filename.lower().endswith('.txt'):
                continue
            if info.file_size > MAX_BYTES_DESCOMPRIMIDOS:
                raise DescargaSATError('El paquete descomprimido es demasiado grande.')
            texto = zf.read(info).decode('utf-8-sig', errors='replace')
            lineas = [linea for linea in texto.splitlines() if linea.strip()]
            if not lineas:
                continue
            columnas = [c.strip() for c in lineas[0].split('~')]
            for linea in lineas[1:]:
                valores = linea.split('~')
                registros.append({c: (valores[i].strip() if i < len(valores) else '') for i, c in enumerate(columnas)})
    return registros


# ── Índice de CFDI descargados ───────────────────────────────────────────────

def _texto(elemento, atributo):
    return (elemento.get(atributo) or '').strip() if elemento is not None else ''


def _decimal(valor):
    try:
        return Decimal(str(valor or '0').strip() or '0').quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        return Decimal('0')


def _fecha(valor):
    if not valor:
        return None
    fecha = parse_datetime(valor.strip().replace(' ', 'T'))
    if fecha is not None and timezone.is_naive(fecha):
        fecha = timezone.make_aware(fecha, timezone.get_default_timezone())
    return fecha


def datos_indice_xml(nombre: str, contenido: bytes, tipo_descarga: str) -> dict | None:
    """Campos de búsqueda de un XML (cabecera, emisor, receptor y conceptos)."""
    from lxml import etree

    try:
        raiz = etree.fromstring(contenido, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError:
        return None
    hijo = lambda nombre_local: next((e for e in raiz if etree.QName(e).localname == nombre_local), None)
    emisor, receptor = hijo('Emisor'), hijo('Receptor')
    timbre = next((e for e in raiz.iter() if isinstance(e.tag, str) and etree.QName(e).localname == 'TimbreFiscalDigital'), None)
    uuid = _texto(timbre, 'UUID').upper()
    if not uuid:
        return None
    conceptos = [e for e in raiz.iter() if isinstance(e.tag, str) and etree.QName(e).localname == 'Concepto']
    relacionados = hijo('CfdiRelacionados')
    subtipo, detalle = '', {}
    # Solo ingresos, egresos y pagos son documentos de venta; la nómina y los
    # traslados se muestran por su tipo del SAT.
    if _texto(raiz, 'TipoDeComprobante')[:1] in ('I', 'E', 'P'):
        try:
            parsed = parse_cfdi(contenido)
            subtipo = classify_subtipo(parsed) or ''
            detalle = _detalle_indice(parsed)
        except Exception:  # CFDI que el parser de ventas no cubre
            subtipo, detalle = '', {}
    descripciones = ' | '.join(' '.join(_texto(c, 'Descripcion').split()) for c in conceptos)
    claves = sorted({_texto(c, 'ClaveProdServ') for c in conceptos if _texto(c, 'ClaveProdServ')})
    return {
        'uuid': uuid,
        'archivo': nombre[:120],
        'tipo_descarga': tipo_descarga,
        'tipo_comprobante': _texto(raiz, 'TipoDeComprobante')[:1],
        'subtipo': subtipo[:24],
        'fecha_emision': _fecha(_texto(raiz, 'Fecha')),
        'serie': _texto(raiz, 'Serie')[:25],
        'folio': _texto(raiz, 'Folio')[:40],
        'emisor_rfc': _texto(emisor, 'Rfc')[:13],
        'emisor_nombre': _texto(emisor, 'Nombre')[:254],
        'receptor_rfc': _texto(receptor, 'Rfc')[:13],
        'receptor_nombre': _texto(receptor, 'Nombre')[:254],
        # Normalizado como Cliente.numero_registro_fiscal (solo A-Z y 0-9).
        'receptor_id_trib': re.sub(r'[^A-Z0-9]', '', _texto(receptor, 'NumRegIdTrib').upper())[:40],
        'total': _decimal(_texto(raiz, 'Total')),
        'moneda': _texto(raiz, 'Moneda')[:3],
        'metodo_pago': _texto(raiz, 'MetodoPago')[:3],
        'tipo_relacion': _texto(relacionados, 'TipoRelacion')[:2],
        'conceptos': descripciones[:5000],
        'claves_prodserv': ' '.join(claves)[:500],
        'estatus': 'Vigente',
        'detalle': detalle,
    }


def _detalle_indice(parsed: dict) -> dict:
    """Relacionados y pagos REP con el mismo formato que ``detalle_complemento``.

    El total de un REP es 0: lo cobrado vive en el complemento de pagos, por
    factura (DoctoRelacionado). Guardarlo permite cuadrar REP contra el SAT
    sin volver a abrir los ZIP.
    """
    from .cfdi_import_service import _serializar_detalle_complemento

    completo = _serializar_detalle_complemento(parsed)
    detalle = {
        'relacionados': completo.get('relacionados') or [],
        'tipo_relacion': completo.get('tipo_relacion') or '',
    }
    if completo.get('pagos'):
        detalle['pagos'] = completo['pagos']
    return detalle


def datos_indice_metadata(registro: dict, tipo_descarga: str) -> dict | None:
    uuid = (registro.get('Uuid') or '').strip().upper()
    if not uuid:
        return None
    vigente = (registro.get('Estatus') or '1').strip() == '1'
    return {
        'uuid': uuid,
        'archivo': '',
        'tipo_descarga': tipo_descarga,
        'tipo_comprobante': (registro.get('EfectoComprobante') or '')[:1],
        'fecha_emision': _fecha(registro.get('FechaEmision')),
        'emisor_rfc': (registro.get('RfcEmisor') or '')[:13],
        'emisor_nombre': (registro.get('NombreEmisor') or '')[:254],
        'receptor_rfc': (registro.get('RfcReceptor') or '')[:13],
        'receptor_nombre': (registro.get('NombreReceptor') or '')[:254],
        'total': _decimal(registro.get('Monto')),
        'estatus': 'Vigente' if vigente else 'Cancelado',
        'fecha_cancelacion': _fecha(registro.get('FechaCancelacion')),
    }


def indexar_paquete(paquete: PaqueteDescargaSAT, datos: bytes | None = None) -> int:
    """Crea o actualiza las filas de búsqueda de un paquete; devuelve cuántas indexó."""
    if datos is None:
        with paquete.archivo.open('rb') as fh:
            datos = fh.read()
    tipo = paquete.solicitud.tipo
    if paquete.solicitud.es_metadata:
        filas = [datos_indice_metadata(r, tipo) for r in extraer_metadata(datos)]
    else:
        filas = [datos_indice_xml(n, b, tipo) for n, b, _ in extraer_xml(datos)]
    filas = [f for f in filas if f]
    existentes = {
        c.uuid: c for c in CFDIDescargadoSAT.objects.filter(uuid__in=[f['uuid'] for f in filas])
    }
    nuevos, actualizados = [], []
    for fila in filas:
        actual = existentes.get(fila['uuid'])
        if actual is None:
            nuevos.append(CFDIDescargadoSAT(paquete=paquete, **fila))
            continue
        # Un XML nunca se reemplaza por metadatos (que sí actualizan el estatus), y
        # un XML repetido en otra solicitud conserva el paquete donde llegó primero.
        # (reindexar el mismo paquete sí refresca sus datos).
        otro_paquete = actual.paquete_id != paquete.pk
        if actual.archivo and (paquete.solicitud.es_metadata or (fila.get('archivo') and otro_paquete)):
            if paquete.solicitud.es_metadata:
                actual.estatus = fila['estatus']
                actual.fecha_cancelacion = fila.get('fecha_cancelacion')
        else:
            actual.paquete = paquete
            for campo, valor in fila.items():
                setattr(actual, campo, valor)
        actualizados.append(actual)
    with transaction.atomic():
        CFDIDescargadoSAT.objects.bulk_create(nuevos, batch_size=500)
        if actualizados:
            campos = [f.name for f in CFDIDescargadoSAT._meta.concrete_fields if f.name not in ('id', 'uuid')]
            CFDIDescargadoSAT.objects.bulk_update(actualizados, campos, batch_size=500)
        solicitud = paquete.solicitud
        solicitud.cfdis_indexados = sum(
            p.numero_xml for p in solicitud.paquetes.all() if p.descargado
        )
        solicitud.save(update_fields=['cfdis_indexados', 'actualizado_en'])
    return len(filas)


def xml_de_cfdi(cfdi: CFDIDescargadoSAT) -> bytes | None:
    """XML original de un CFDI indexado (None si es de metadatos)."""
    if not cfdi.archivo or not cfdi.paquete.descargado:
        return None
    with cfdi.paquete.archivo.open('rb') as fh, zipfile.ZipFile(io.BytesIO(fh.read())) as zf:
        for info in zf.infolist():
            if info.filename.rsplit('/', 1)[-1] == cfdi.archivo and info.file_size <= MAX_XML_BYTES:
                return zf.read(info)
    return None


def archivos_de_cfdis(ids) -> list[tuple[str, bytes, str]]:
    """XML de una selección de CFDI indexados, agrupando la lectura por paquete."""
    seleccion = (
        CFDIDescargadoSAT.objects.filter(pk__in=list(ids)).exclude(archivo='')
        .select_related('paquete').order_by('paquete_id')
    )
    por_paquete = {}
    for cfdi in seleccion:
        por_paquete.setdefault(cfdi.paquete, set()).add(cfdi.archivo)
    resultado = []
    for paquete, nombres in por_paquete.items():
        if not paquete.descargado:
            continue
        with paquete.archivo.open('rb') as fh, zipfile.ZipFile(io.BytesIO(fh.read())) as zf:
            for info in zf.infolist():
                nombre = info.filename.rsplit('/', 1)[-1]
                if nombre in nombres and info.file_size <= MAX_XML_BYTES:
                    resultado.append((nombre, zf.read(info), 'xml'))
    return resultado


# ── Otros servicios del SAT ──────────────────────────────────────────────────

def consultar_estado(rfc_emisor: str, rfc_receptor: str, total, uuid: str, cliente=None) -> dict:
    """Estado de un CFDI en el servicio público del SAT (no usa la e.firma).

    Devuelve las claves del SAT: Estado, EsCancelable, EstatusCancelacion,
    CodigoEstatus y ValidacionEFOS.
    """
    total = _decimal(total)
    documento = {
        'Emisor': {'Rfc': (rfc_emisor or '').strip().upper()},
        'Receptor': {'Rfc': (rfc_receptor or '').strip().upper()},
        'Total': f'{total:.2f}',
        'Complemento': {'TimbreFiscalDigital': {'UUID': (uuid or '').strip().upper()}},
    }
    cliente = cliente or crear_cliente(con_firma=False)
    return _llamar('consulta de estado', cliente.status, documento)


URL_LISTA_69B = 'http://omawww.sat.gob.mx/cifras_sat/Documents/Listado_Completo_69-B.csv'
CACHE_69B = 'sat:lista69b:v1'
VIGENCIA_69B = 24 * 3600


def _ruta_69b():
    return os.path.join(settings.MEDIA_ROOT, 'sat', 'lista_69b.json')


def lista_69b(forzar=False) -> dict:
    """Lista 69-B completa: ``{'actualizada': iso, 'rfcs': {rfc: [nombre, situacion]}}``.

    Se guarda en caché y en disco un día; si el SAT no responde se usa la copia
    anterior.
    """
    if not forzar:
        datos = cache.get(CACHE_69B)
        if datos:
            return datos
        try:
            if os.path.getmtime(_ruta_69b()) > timezone.now().timestamp() - VIGENCIA_69B:
                with open(_ruta_69b(), encoding='utf-8') as fh:
                    datos = json.load(fh)
                cache.set(CACHE_69B, datos, VIGENCIA_69B)
                return datos
        except (OSError, ValueError):
            pass
    import requests

    try:
        respuesta = requests.get(URL_LISTA_69B, timeout=settings.SAT_HTTP_TIMEOUT)
        respuesta.raise_for_status()
    except requests.RequestException as exc:
        try:
            with open(_ruta_69b(), encoding='utf-8') as fh:
                return json.load(fh)
        except (OSError, ValueError):
            raise DescargaSATError('No se pudo descargar la Lista 69-B del SAT. Intenta más tarde.') from exc
    texto = respuesta.content.decode('windows-1250', errors='replace')
    rfcs = {}
    for fila in csv.reader(texto.splitlines()[3:], delimiter=',', quotechar='"'):
        if len(fila) > 3 and fila[1].strip():
            rfcs[fila[1].strip().upper()] = [fila[2].strip(), fila[3].strip()]
    datos = {'actualizada': timezone.now().isoformat(), 'rfcs': rfcs}
    os.makedirs(os.path.dirname(_ruta_69b()), exist_ok=True)
    with open(_ruta_69b(), 'w', encoding='utf-8') as fh:
        json.dump(datos, fh, ensure_ascii=False, separators=(',', ':'))
    cache.set(CACHE_69B, datos, VIGENCIA_69B)
    return datos


def revisar_69b(rfcs) -> dict:
    """``{'actualizada': iso, 'resultados': [{rfc, nombre, situacion}]}`` para cada RFC."""
    datos = lista_69b()
    resultados = []
    for rfc in dict.fromkeys(r.strip().upper() for r in rfcs if r and r.strip()):
        nombre, situacion = (datos['rfcs'].get(rfc) or ['', ''])
        resultados.append({'rfc': rfc, 'nombre': nombre, 'situacion': situacion})
    return {'actualizada': datos.get('actualizada'), 'resultados': resultados}


def archivos_de_paquete(paquete_id: int) -> list[tuple[str, bytes, str]]:
    """XML de un paquete descargado, listos para la importación masiva."""
    paquete = PaqueteDescargaSAT.objects.filter(pk=paquete_id).first()
    if paquete is None or not paquete.descargado:
        raise DescargaSATError('El paquete no existe o aún no se descarga.')
    with paquete.archivo.open('rb') as fh:
        return extraer_xml(fh.read())
