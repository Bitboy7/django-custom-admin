"""Descarga Masiva de CFDI del SAT desde la línea de comandos.

Ejemplos:
    python manage.py sat_descarga solicitar --desde 2026-03-01 --hasta 2026-07-31
    python manage.py sat_descarga solicitar --ayer --tipo recibidos
    python manage.py sat_descarga sincronizar
    python manage.py sat_descarga indexar

``sincronizar`` verifica las solicitudes abiertas y descarga los paquetes listos;
los XML se importan después desde el Centro SAT. ``indexar`` reconstruye el índice
de búsqueda de los paquetes ya descargados (útil tras actualizar el sistema).
"""
from datetime import date, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from ventas.models import SolicitudDescargaSAT
from ventas.services import sat_descarga_service as sat


class Command(BaseCommand):
    help = 'Solicita y descarga CFDI vigentes de la Descarga Masiva del SAT.'

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest='accion', required=True)

        solicitar = sub.add_parser('solicitar', help='Envía una solicitud al SAT.')
        solicitar.add_argument('--tipo', choices=[t.value for t in SolicitudDescargaSAT.Tipo],
                               default=SolicitudDescargaSAT.Tipo.EMITIDOS.value)
        solicitar.add_argument('--desde', type=date.fromisoformat)
        solicitar.add_argument('--hasta', type=date.fromisoformat)
        solicitar.add_argument('--ayer', action='store_true', help='Periodo = día anterior.')
        solicitar.add_argument('--rfc', default='', help='Solo CFDI con este RFC de contraparte.')

        sub.add_parser('sincronizar', help='Verifica solicitudes abiertas y descarga paquetes.')
        sub.add_parser('indexar', help='Indexa para el Centro SAT los paquetes ya descargados.')

    def handle(self, *args, **options):
        try:
            if options['accion'] == 'solicitar':
                self._solicitar(options)
            elif options['accion'] == 'indexar':
                self._indexar()
            else:
                self._sincronizar()
        except sat.ConfiguracionSATError as exc:
            raise CommandError(str(exc)) from exc

    def _solicitar(self, options):
        if options['ayer']:
            desde = hasta = timezone.localdate() - timedelta(days=1)
        else:
            desde, hasta = options['desde'], options['hasta']
            if not (desde and hasta):
                raise CommandError('Indica --desde y --hasta, o usa --ayer.')
        try:
            sat.validar_periodo(desde, hasta)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        abierta = sat.solicitud_abierta(options['tipo'], desde, hasta, options['rfc'])
        if abierta:
            self.stdout.write(f'Ya existe la solicitud #{abierta.pk} en curso ({abierta.get_estado_display()}).')
            return
        solicitud = sat.solicitar(SolicitudDescargaSAT(
            tipo=options['tipo'], fecha_inicio=desde, fecha_fin=hasta, rfc_contraparte=options['rfc'],
        ))
        self.stdout.write(f'Solicitud #{solicitud.pk}: {solicitud.get_estado_display()}. {solicitud.mensaje}'.strip())

    def _indexar(self):
        from ventas.models import PaqueteDescargaSAT

        total = 0
        for paquete in PaqueteDescargaSAT.objects.exclude(archivo='').select_related('solicitud'):
            try:
                n = sat.indexar_paquete(paquete)
            except (sat.DescargaSATError, OSError) as exc:
                self.stderr.write(f'Paquete {paquete.id_paquete}: {exc}')
                continue
            total += n
            self.stdout.write(f'Paquete {paquete.id_paquete}: {n} CFDI indexados.')
        self.stdout.write(self.style.SUCCESS(f'Listo: {total} CFDI indexados.'))

    def _sincronizar(self):
        solicitudes = sat.sincronizar_pendientes()
        if not solicitudes:
            self.stdout.write('No hay solicitudes abiertas.')
        for s in solicitudes:
            self.stdout.write(
                f'#{s.pk} {s}: {s.get_estado_display()} · {s.numero_cfdis} CFDI · '
                f'{s.paquetes.count()} paquete(s). {s.mensaje}'.strip()
            )
