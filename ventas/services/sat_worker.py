"""Hilo en segundo plano que mueve las solicitudes del SAT sin que nadie espere.

El Centro SAT encola la solicitud (estado ``enviando``) y despierta este hilo;
el hilo la envía, la verifica cada ``SAT_VERIFICACION_SEGUNDOS`` y descarga e
indexa los paquetes en cuanto el SAT los entrega. Se apaga solo cuando ya no
hay nada en curso.

Un candado en la caché evita que dos procesos (varios workers de gunicorn)
hablen con el SAT a la vez. Si el servidor se reinicia, la siguiente visita al
Centro SAT lo vuelve a despertar, y en producción el cron
``sat_descarga sincronizar`` queda como respaldo.
"""
from __future__ import annotations

import logging
import os
import threading
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import close_old_connections
from django.utils import timezone

from ..models import SolicitudDescargaSAT
from . import sat_descarga_service as sat

logger = logging.getLogger(__name__)

CANDADO = 'sat:worker:candado'
DURACION_CANDADO = 120  # segundos; se renueva en cada vuelta
PAUSA = 8  # segundos entre vueltas

_hilo: threading.Thread | None = None
_despierta = threading.Event()
_mutex = threading.Lock()
_aviso_sin_cache = False


def hay_trabajo() -> bool:
    return SolicitudDescargaSAT.objects.filter(estado__in=SolicitudDescargaSAT.ESTADOS_EN_CURSO).exists()


def procesar_una_vuelta(cliente=None) -> int:
    """Envía lo encolado y verifica lo que ya toca; devuelve cuántas solicitudes tocó."""
    intervalo = timedelta(seconds=settings.SAT_VERIFICACION_SEGUNDOS)
    limite = timezone.now() - intervalo
    por_enviar = list(SolicitudDescargaSAT.objects.filter(estado=SolicitudDescargaSAT.Estado.ENVIANDO))
    por_verificar = [
        s for s in SolicitudDescargaSAT.objects.filter(
            estado__in=SolicitudDescargaSAT.ESTADOS_ABIERTOS, id_solicitud__isnull=False,
        )
        # Una solicitud recién aceptada o con paquetes listos se atiende de inmediato.
        if s.estado == SolicitudDescargaSAT.Estado.TERMINADA
        or s.ultima_verificacion is None or s.ultima_verificacion <= limite
    ]
    if not (por_enviar or por_verificar):
        return 0
    try:
        cliente = cliente or sat.crear_cliente()
    except sat.ConfiguracionSATError as exc:
        for solicitud in por_enviar:
            sat.marcar_error(solicitud, str(exc))
        return len(por_enviar)
    for solicitud in por_enviar:
        sat.enviar(solicitud, cliente)
    for solicitud in por_verificar:
        sat.verificar(solicitud, cliente)
    return len(por_enviar) + len(por_verificar)


def _tomar_candado(token: str) -> bool:
    tomado = cache.add(CANDADO, token, DURACION_CANDADO)
    if tomado is None:
        # Redis con IGNORE_EXCEPTIONS devuelve None cuando no responde. Sin
        # caché no hay candado entre procesos; basta el de este proceso
        # (``_mutex`` ya garantiza un solo hilo) para no detener las descargas.
        global _aviso_sin_cache
        if not _aviso_sin_cache:
            logger.warning('Caché no disponible: el hilo del SAT trabaja sin candado compartido.')
            _aviso_sin_cache = True
        return True
    if tomado:
        return True
    if cache.get(CANDADO) == token:
        cache.set(CANDADO, token, DURACION_CANDADO)
        return True
    return False


def _soltar_candado(token: str) -> None:
    if cache.get(CANDADO) == token:
        cache.delete(CANDADO)


def _ciclo() -> None:
    token = f'{os.getpid()}:{uuid.uuid4().hex}'
    try:
        while True:
            close_old_connections()
            if not _tomar_candado(token):
                return  # otro proceso ya está trabajando
            try:
                if not hay_trabajo():
                    return
                procesar_una_vuelta()
            except Exception:
                logger.exception('El hilo del SAT falló en una vuelta; se reintenta.')
            _despierta.wait(PAUSA)
            _despierta.clear()
    finally:
        _soltar_candado(token)
        close_old_connections()


def despertar() -> bool:
    """Arranca el hilo si hace falta (o lo apura si ya corre). Devuelve si está activo."""
    global _hilo
    if not settings.SAT_WORKER_AUTOSTART:
        return False
    with _mutex:
        if _hilo is not None and _hilo.is_alive():
            _despierta.set()
            return True
        if not hay_trabajo():
            return False
        _hilo = threading.Thread(target=_ciclo, name='sat-descarga', daemon=True)
        _hilo.start()
        return True


def activo() -> bool:
    return _hilo is not None and _hilo.is_alive()
