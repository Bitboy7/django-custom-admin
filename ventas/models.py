import re
import unicodedata
from datetime import datetime, timedelta
from decimal import Decimal

from django.db import models
from catalogo.models import Sucursal, Pais, Producto
from django.utils.html import format_html
from djmoney.models.fields import MoneyField
from djmoney.money import Money
from django.core.validators import MinValueValidator, MaxValueValidator
from django.core.exceptions import ValidationError
from django.utils import timezone
from app.media_utils import safe_file_url

class TerminoCredito(models.Model):
    """Modelo para manejar diferentes términos de crédito"""
    nombre = models.CharField(max_length=100, help_text="Ej: Net 30, Net 60, etc.")
    dias_credito = models.PositiveIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(365)],
        help_text="Número de días para el crédito (1-365)"
    )
    tasa_interes_mensual = models.DecimalField(
        max_digits=5, decimal_places=4, default=0.0000,
        help_text="Tasa de interés mensual (decimal, ej: 0.0200 = 2%)"
    )
    activo = models.BooleanField(default=True)
    descripcion = models.TextField(blank=True, null=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    
    def __str__(self):
        return f"{self.nombre} ({self.dias_credito} días)"
    
    class Meta:
        verbose_name = 'Término de Crédito'
        verbose_name_plural = 'Términos de Crédito'
        ordering = ['dias_credito']

class MercadoDestino(models.Model):
    """Modelo para categorizar mercados de destino"""
    nombre = models.CharField(max_length=100, help_text="Ej: Nacional, USA, Canadá, Europa")
    paises = models.ManyToManyField(Pais, help_text="Países que pertenecen a este mercado")
    requiere_documentacion_especial = models.BooleanField(default=False)
    moneda_preferida = models.CharField(max_length=3, default='USD', help_text="Código de moneda ISO")
    factor_riesgo = models.DecimalField(
        max_digits=3, decimal_places=2, default=1.00,
        validators=[MinValueValidator(0.1), MaxValueValidator(5.0)],
        help_text="Factor de riesgo (1.0 = normal, >1.0 = mayor riesgo)"
    )
    activo = models.BooleanField(default=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    
    def __str__(self):
        return self.nombre
    
    class Meta:
        verbose_name = 'Mercado de Destino'
        verbose_name_plural = 'Mercados de Destino'
        ordering = ['nombre']

class Cliente(models.Model):
    RFC_GENERICO_NACIONAL = 'XAXX010101000'
    RFC_GENERICO_EXTRANJERO = 'XEXX010101000'

    nombre = models.CharField(max_length=200)
    telefono = models.CharField(max_length=15, blank=True, null=True, default='-')
    correo = models.EmailField(blank=True, null=True, default='-')
    direccion = models.CharField(max_length=250, blank=True, null=True, default='Desconocida')
    pais = models.ForeignKey(Pais, on_delete=models.CASCADE, default=3)
    mercado_destino = models.ForeignKey(MercadoDestino, on_delete=models.SET_NULL, null=True, blank=True)

    # Identificación fiscal del receptor CFDI. Los RFC genéricos no son únicos:
    # XAXX010101000 (público general) y XEXX010101000 (extranjero).
    rfc = models.CharField(
        max_length=13, blank=True, null=True, db_index=True,
        verbose_name='RFC',
        help_text='RFC del cliente. Para extranjeros puede ser XEXX010101000.',
    )
    residencia_fiscal = models.CharField(
        max_length=3, blank=True, null=True, db_index=True,
        verbose_name='Residencia fiscal',
        help_text='Código de país SAT/ISO 3166-1 alfa-3, por ejemplo MEX, USA o CAN.',
    )
    numero_registro_fiscal = models.CharField(
        max_length=40, blank=True, null=True, db_index=True,
        verbose_name='Registro fiscal extranjero',
        help_text='NumRegIdTrib del CFDI; identifica al cliente cuando el RFC es XEXX010101000.',
    )
    codigo_postal_fiscal = models.CharField(
        max_length=12, blank=True, null=True,
        verbose_name='Código postal fiscal',
    )
    regimen_fiscal = models.CharField(
        max_length=3, blank=True, null=True,
        verbose_name='Régimen fiscal SAT',
    )
    
    # Configuración de crédito
    limite_credito = MoneyField(max_digits=12, decimal_places=2, default_currency='MXN', default=0)
    termino_credito_predeterminado = models.ForeignKey(TerminoCredito, on_delete=models.SET_NULL, null=True, blank=True)
    
    class TipoCliente(models.TextChoices):
        CONTADO = 'Contado', 'Solo Contado'
        CREDITO = 'Credito', 'Solo Crédito'
        MIXTO = 'Mixto', 'Contado y Crédito'
    
    tipo_cliente = models.CharField(max_length=10, choices=TipoCliente.choices, default=TipoCliente.CONTADO)
    
    # Campos de riesgo crediticio
    calificacion_credito = models.CharField(
        max_length=2, 
        choices=[('A+', 'Excelente'), ('A', 'Bueno'), ('B', 'Regular'), ('C', 'Riesgoso')],
        default='A',
        help_text="Calificación crediticia del cliente"
    )
    
    fecha_registro = models.DateTimeField(auto_now_add=True, blank=True, null=True)
    imagen = models.ImageField(upload_to='clientes', blank=True, null=True, default='clientes/default.png', editable=True)
    activo = models.BooleanField(default=True)

    def clean(self):
        super().clean()
        self.rfc = re.sub(r'[^A-Z0-9]', '', (self.rfc or '').upper()) or None
        self.residencia_fiscal = re.sub(
            r'[^A-Z0-9]', '', (self.residencia_fiscal or '').upper()
        ) or None
        self.numero_registro_fiscal = re.sub(
            r'[^A-Z0-9]', '', (self.numero_registro_fiscal or '').upper()
        ) or None

        if self.rfc and self.rfc not in {
            self.RFC_GENERICO_NACIONAL,
            self.RFC_GENERICO_EXTRANJERO,
        }:
            duplicado = Cliente.objects.filter(rfc__iexact=self.rfc).exclude(pk=self.pk)
            if duplicado.exists():
                raise ValidationError({'rfc': 'Ya existe un cliente con este RFC.'})

        if self.residencia_fiscal and self.numero_registro_fiscal:
            duplicado = Cliente.objects.filter(
                residencia_fiscal__iexact=self.residencia_fiscal,
                numero_registro_fiscal__iexact=self.numero_registro_fiscal,
            ).exclude(pk=self.pk)
            if duplicado.exists():
                raise ValidationError({
                    'numero_registro_fiscal': (
                        'Ya existe un cliente con este registro y residencia fiscal.'
                    )
                })

    def save(self, *args, **kwargs):
        self.rfc = re.sub(r'[^A-Z0-9]', '', (self.rfc or '').upper()) or None
        self.residencia_fiscal = re.sub(
            r'[^A-Z0-9]', '', (self.residencia_fiscal or '').upper()
        ) or None
        self.numero_registro_fiscal = re.sub(
            r'[^A-Z0-9]', '', (self.numero_registro_fiscal or '').upper()
        ) or None
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.nombre} - {self.pais.nombre}"

    def mostrar_logotipo(self):
        url = safe_file_url(self.imagen)
        if url:
            return format_html('<img src="{}" style="width: 70px; height: 70px;" />', url)
        return "Sin imagen"
    mostrar_logotipo.short_description = "Logotipo"
    
    def credito_disponible(self):
        """Calcula el crédito disponible del cliente"""
        if self.tipo_cliente == self.TipoCliente.CONTADO:
            return 0
        
        credito_usado = sum(
            venta.saldo_pendiente() for venta in self.ventas_set.filter(
                modalidad_pago='Credito', 
                estado_cobranza__in=['Pendiente', 'Parcial']
            )
        )
        return max(0, float(self.limite_credito.amount) - credito_usado)
    
    def puede_otorgar_credito(self, monto):
        """Verifica si se puede otorgar un crédito por el monto especificado"""
        return self.credito_disponible() >= float(monto)
    
    @property
    def es_internacional(self):
        """Determina si el cliente es internacional basado en su mercado"""
        if self.mercado_destino:
            return self.mercado_destino.nombre != 'Nacional'
        return self.pais.nombre != 'México'  # Asumiendo que México es el país base

    @property
    def es_extranjero(self):
        """
        Determina si el cliente es extranjero (origen de venta de exportación).

        Prioridad: residencia fiscal SAT (MEX vs otro), luego el país
        normalizado (sin acentos/mayúsculas) y, por último, el mercado destino.
        """
        if self.residencia_fiscal:
            return self.residencia_fiscal.strip().upper() != 'MEX'

        pais = getattr(self.pais, 'nombre', '') or ''
        normalizado = (
            unicodedata.normalize('NFKD', pais)
            .encode('ascii', 'ignore')
            .decode('ascii')
            .strip()
            .upper()
        )
        if normalizado:
            return normalizado != 'MEXICO'

        if self.mercado_destino_id and self.mercado_destino:
            return (self.mercado_destino.nombre or '').strip().lower() != 'nacional'
        return False

    def saldo_conciliado(self):
        """
        Saldo por cobrar conciliado del cliente, calculado desde su ledger de
        CFDI (DocumentoCFDI) más los anticipos pendientes de aplicar.

        = ventas + notas de cargo - notas de crédito - recibos de pago
          - cobros de contado - anticipos disponibles (saldo a favor).

        Este es el número que usa el cliente para conocer cuánto le deben.

        Delega en ``conciliacion_service.saldo_por_moneda`` (fuente única de la
        fórmula) y devuelve la suma de las monedas. Para clientes multimoneda es
        un total informativo: no convierte tipos de cambio, por lo que conviene
        consultar el desglose por moneda en la vista de conciliación.
        """
        from .services.conciliacion_service import saldo_por_moneda
        return round(sum(saldo_por_moneda(self).values()), 2)

    class Meta:
        verbose_name = 'Cliente'
        verbose_name_plural = 'Clientes'

class Agente(models.Model):
    nombre = models.CharField(max_length=50)
    telefono = models.CharField(max_length=15, blank=True, null=True, default='Sin teléfono')
    correo = models.EmailField(blank=True, null=True)
    pais = models.ForeignKey(Pais, on_delete=models.CASCADE, default=1)
    fecha_registro = models.DateField(auto_now_add=True)
   
    def __str__(self):
        return self.nombre
    
    class Meta:
        verbose_name = 'Agente aduanal'
        verbose_name_plural = 'Agentes aduanales'
        
class Anticipo(models.Model):
    """
    Anticipo de cliente - Pago adelantado que se aplicará a futuras ventas.
    
    Estándares Bancarios Implementados:
    - RF07: No se puede asignar un anticipo a una venta ya completada
    - RF08: Un anticipo solo puede estar en un estado a la vez
    - RF09: Control de disponibilidad del anticipo antes de asignación
    - RF10: Auditoría de cambios de estado
    """
    from gastos.models import Cuenta
    cliente = models.ForeignKey(Cliente, on_delete=models.CASCADE)
    cuenta = models.ForeignKey(Cuenta, on_delete=models.CASCADE)
    monto = MoneyField(
        max_digits=10, 
        decimal_places=2, 
        default_currency='MXN'
    )
    monto_aplicado = MoneyField(
        max_digits=10,
        decimal_places=2,
        default_currency='MXN',
        default=0,
        help_text='Monto acumulado ya aplicado a ventas.'
    )
    fecha = models.DateField()
    descripcion = models.TextField(blank=True, null=True, default='Sin descripción')
    uuid_cfdi = models.CharField(
        max_length=36, null=True, blank=True,
        verbose_name='UUID del CFDI de anticipo',
        help_text="UUID (folio fiscal) del CFDI de anticipo/remanente."
    )
    es_remanente = models.BooleanField(
        default=False,
        verbose_name='Es remanente de anticipo',
        help_text="Marca si este registro corresponde al CFDI de remanente de anticipo "
                  "(saldo a favor del cliente)."
    )
    fecha_registro = models.DateTimeField(auto_now_add=True)
    
    class Estado_anticipo(models.TextChoices):
        Pendiente = 'Pendiente', 'Pendiente de Aplicar'
        Aplicado = 'Aplicado', 'Aplicado a Venta'
        Cancelado = 'Cancelado', 'Cancelado'
    
    estado_anticipo = models.CharField(
        max_length=20, 
        choices=Estado_anticipo.choices, 
        default=Estado_anticipo.Pendiente
    )
    
    def __str__(self):
        return f"Anticipo de {self.cliente.nombre} - {self.monto} ({self.estado_anticipo})"
    
    def clean(self):
        """
        Validaciones de nivel bancario para anticipos.
        """
        from django.core.exceptions import ValidationError
        
        # Validar monto positivo
        if self.monto.amount <= 0:
            raise ValidationError({
                'monto': 'El monto del anticipo debe ser mayor a cero.'
            })

        if self.monto_aplicado.amount < 0:
            raise ValidationError({
                'monto_aplicado': 'El monto aplicado no puede ser negativo.'
            })

        if self.monto_aplicado.amount > self.monto.amount:
            raise ValidationError({
                'monto_aplicado': 'El monto aplicado no puede exceder el monto total del anticipo.'
            })

        # Un CFDI de anticipo solo puede registrarse una vez: un duplicado
        # duplica el saldo a favor del cliente en la conciliación.
        duplicado = Anticipo.duplicado_por_uuid(self.uuid_cfdi, excluir_pk=self.pk)
        if duplicado is not None:
            raise ValidationError({
                'uuid_cfdi': (
                    f'Ya existe el anticipo #{duplicado.pk} con este UUID de CFDI.'
                )
            })
        
        # Validar fecha no futura
        if self.fecha > timezone.now().date():
            raise ValidationError({
                'fecha': 'La fecha del anticipo no puede ser futura.'
            })
        
        # RF09: Consistencia entre estado y saldo disponible
        if self.estado_anticipo == self.Estado_anticipo.Aplicado and self.saldo_disponible() > 0:
            raise ValidationError({
                'estado_anticipo': 'No se puede marcar como Aplicado si aún existe saldo disponible.'
            })
    
    @classmethod
    def duplicado_por_uuid(cls, uuid_cfdi, excluir_pk=None):
        """Anticipo no cancelado con el mismo UUID de CFDI, si existe."""
        uuid_cfdi = (uuid_cfdi or '').strip()
        if not uuid_cfdi:
            return None
        qs = cls.objects.filter(uuid_cfdi__iexact=uuid_cfdi).exclude(
            estado_anticipo=cls.Estado_anticipo.Cancelado
        )
        if excluir_pk:
            qs = qs.exclude(pk=excluir_pk)
        return qs.order_by('pk').first()

    def puede_ser_aplicado(self):
        """Verifica si el anticipo está disponible para ser aplicado"""
        return self.saldo_disponible() > 0

    def saldo_disponible(self):
        """
        Saldo disponible del anticipo.

        Incluye fallback para datos legacy donde el anticipo estaba en estado
        aplicado sin llevar control de monto_aplicado.
        """
        monto_total = float(self.monto.amount)
        monto_aplicado = float(self.monto_aplicado.amount)

        if (
            self.pk
            and monto_aplicado <= 0
            and self.estado_anticipo == self.Estado_anticipo.Aplicado
        ):
            # Registro legacy sin trazabilidad de monto_aplicado:
            # asumir aplicado en su totalidad para no inflar saldo en reportes.
            monto_aplicado = monto_total

        return max(monto_total - monto_aplicado, 0.0)

    def registrar_aplicacion(self, monto):
        """Acumula monto aplicado y normaliza el estado del anticipo."""
        monto_decimal = Decimal(str(monto))
        monto_total = Decimal(str(self.monto.amount))
        aplicado_actual = Decimal(str(self.monto_aplicado.amount))
        nuevo_aplicado = aplicado_actual + monto_decimal
        if nuevo_aplicado > monto_total:
            nuevo_aplicado = monto_total

        self.monto_aplicado = Money(nuevo_aplicado, self.monto.currency)
        if nuevo_aplicado >= monto_total:
            self.estado_anticipo = self.Estado_anticipo.Aplicado
        elif nuevo_aplicado > 0:
            self.estado_anticipo = self.Estado_anticipo.Pendiente
    
    def aplicar_a_venta(self, venta):
        """
        Aplica el anticipo a una venta específica.
        Implementa validaciones bancarias.
        """
        from django.core.exceptions import ValidationError
        from django.db import transaction
        
        with transaction.atomic():
            # Validar que el anticipo esté disponible
            if not self.puede_ser_aplicado():
                raise ValidationError(
                    f'Este anticipo ya fue {self.estado_anticipo.lower()}. '
                    'Solo se pueden aplicar anticipos pendientes.'
                )
            
            # RF07: Validar que la venta NO esté completada
            if venta.estado_cobranza == Ventas.EstadoCobranza.PAGADO:
                raise ValidationError(
                    'No se puede aplicar un anticipo a una venta que ya está completamente pagada.'
                )
            
            # Validar que el anticipo sea del mismo cliente
            if self.cliente_id != venta.cliente_id:
                raise ValidationError(
                    f'El anticipo es del cliente {self.cliente.nombre} pero la venta es de {venta.cliente.nombre}. '
                    'El cliente debe coincidir.'
                )
            
            if venta.modalidad_pago != Ventas.ModalidadPago.CREDITO:
                raise ValidationError(
                    'Solo se pueden aplicar anticipos a ventas a crédito.'
                )

            if str(self.monto.currency) != str(venta.monto.currency):
                raise ValidationError(
                    'El anticipo y la venta están en monedas distintas; '
                    'aplícalo manualmente con el tipo de cambio.'
                )

            # Se aplica solo lo que la venta debe (incluye notas de crédito y
            # cargo) y se registra como pago, para que el saldo de la venta y
            # el saldo disponible del anticipo cuadren entre sí. Antes se
            # marcaba "Aplicado" sin monto: el remanente del anticipo se perdía
            # y la venta seguía mostrando el saldo completo.
            abono = min(
                Decimal(str(self.saldo_disponible())),
                Decimal(str(venta.saldo_por_cobrar())),
            ).quantize(Decimal('0.01'))
            if abono <= 0:
                raise ValidationError('La venta no tiene saldo pendiente.')

            PagoVenta.objects.create(
                venta=venta,
                fecha_pago=timezone.now().date(),
                monto_pago=Money(abono, venta.monto.currency),
                cuenta_destino=self.cuenta,
                metodo_pago=PagoVenta.MetodoPago.TRANSFERENCIA,
                referencia=f'ANTICIPO-{self.pk}',
                notas='Aplicación de anticipo.',
            )
            self.registrar_aplicacion(abono)
            self.save(update_fields=[
                'monto_aplicado', 'monto_aplicado_currency', 'estado_anticipo',
            ])

            # Asignar anticipo a la venta
            venta.refresh_from_db()
            if not venta.anticipo_id:
                venta.anticipo = self
                venta.save(update_fields=['anticipo'])

            # Auditoría
            self._registrar_aplicacion(venta)
    
    def _registrar_aplicacion(self, venta):
        """Registra la aplicación del anticipo en auditoría"""
        try:
            from auditoria.request_context import registrar_evento_modelo
            registrar_evento_modelo(
                tipo_accion='update',
                descripcion=f'Anticipo de ${self.monto.amount:,.2f} aplicado a venta {venta.carga}',
                modelo_afectado='Anticipo',
                objeto_id=str(self.pk),
                campos_modificados={
                    'estado_anticipo': {'de': 'Pendiente', 'a': 'Aplicado'},
                    'venta_aplicada': venta.id,
                },
            )
        except Exception:
            pass

    class Meta:
        verbose_name = 'Anticipo'
        verbose_name_plural = 'Anticipos'
        ordering = ['-fecha_registro']
        indexes = [
            models.Index(fields=['cliente', 'estado_anticipo']),
            models.Index(fields=['estado_anticipo']),
            models.Index(fields=['fecha']),
        ]
        # Constraint de BD: monto positivo
        constraints = [
            models.CheckConstraint(
                condition=models.Q(monto__gt=0),
                name='anticipo_monto_positivo'
            ),
            models.CheckConstraint(
                condition=models.Q(monto_aplicado__gte=0),
                name='anticipo_monto_aplicado_no_negativo'
            ),
        ]
        
class Ventas(models.Model):
    from gastos.models import Cuenta
    from django.utils import timezone
    
    # Campos existentes
    fecha_salida_manifiesto = models.DateField()
    agente_id = models.ForeignKey(
        Agente,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='Agente aduanal'
    )
    fecha_deposito = models.DateField(default=timezone.now)
    pedimento = models.CharField(max_length=50, blank=True, null=True)
    carga = models.CharField(max_length=50, blank=True, null=True)
    PO = models.CharField(max_length=50, blank=True, null=True)
    producto = models.ForeignKey(
        Producto,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text='Requerido para ventas de producto; no aplica a servicios.',
    )
    cantidad = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        validators=[MinValueValidator(Decimal('0.001'))],
        help_text="Cantidad vendida (ej: 1500.000 kg)"
    )
    monto = MoneyField(max_digits=12, decimal_places=2, default_currency='MXN')
    descripcion = models.CharField(max_length=100, blank=True, null=True)  
    cliente = models.ForeignKey(Cliente, on_delete=models.CASCADE)
    fecha_registro = models.DateTimeField(auto_now_add=True)
    sucursal_id = models.ForeignKey(Sucursal, on_delete=models.CASCADE)
    cuenta = models.ForeignKey(Cuenta, on_delete=models.CASCADE, null=True, blank=True)
    anticipo = models.ForeignKey(Anticipo, on_delete=models.SET_NULL, null=True, blank=True)
    
    class TipoVenta(models.TextChoices):
        NACIONAL = 'Nacional'
        EXPORTACION = 'Exportación'
        
    tipo_venta = models.CharField(max_length=50, choices=TipoVenta.choices)
    
    # Nuevos campos para manejo de crédito
    class ModalidadPago(models.TextChoices):
        CONTADO = 'Contado', 'Contado'
        CREDITO = 'Credito', 'Crédito'
        
    modalidad_pago = models.CharField(
        max_length=10, 
        choices=ModalidadPago.choices, 
        default=ModalidadPago.CONTADO
    )
    
    termino_credito = models.ForeignKey(
        TerminoCredito, 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True,
        help_text="Solo requerido para ventas a crédito"
    )
    
    fecha_vencimiento = models.DateField(
        null=True, 
        blank=True,
        help_text="Fecha de vencimiento para ventas a crédito"
    )
    
    class EstadoCobranza(models.TextChoices):
        PAGADO = 'Pagado', 'Pagado'
        PENDIENTE = 'Pendiente', 'Pendiente'
        PARCIAL = 'Parcial', 'Parcialmente Pagado'
        VENCIDO = 'Vencido', 'Vencido'
        INCOBRABLE = 'Incobrable', 'Incobrable'
        
    estado_cobranza = models.CharField(
        max_length=15, 
        choices=EstadoCobranza.choices, 
        default=EstadoCobranza.PAGADO
    )
    
    monto_pagado = MoneyField(
        max_digits=12, 
        decimal_places=2, 
        default_currency='MXN', 
        default=0,
        help_text="Monto total pagado hasta la fecha"
    )
    
    # Campos para análisis de mercado internacional
    mercado_destino = models.ForeignKey(
        MercadoDestino, 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True
    )
    
    incoterm = models.CharField(
        max_length=10, 
        blank=True, 
        null=True,
        help_text="Términos internacionales de comercio (FOB, CIF, etc.)"
    )
    
    moneda_venta = models.CharField(
        max_length=3, 
        default='MXN',
        help_text="Moneda en la que se realizó la venta"
    )
    
    tipo_cambio = models.DecimalField(
        max_digits=10, 
        decimal_places=4, 
        default=1.0000,
        help_text="Tipo de cambio aplicado al momento de la venta"
    )

    class TipoRegistro(models.TextChoices):
        VENTA = 'VENTA', 'Venta'
        MAQUILA = 'MAQUILA', 'Maquila'
        SERVICIO = 'SERVICIO', 'Servicio'

    tipo_registro = models.CharField(
        max_length=10,
        choices=TipoRegistro.choices,
        default=TipoRegistro.VENTA,
        help_text="Tipo de registro: venta, maquila o ingreso por servicio"
    )

    # ── Referencia comprador ──────────────────────────────────────────────
    numero_carga_comprador = models.CharField(
        max_length=50, null=True, blank=True,
        verbose_name='Carga comprador (PANORAMA LOAD)',
    )

    def __str__(self):
        concepto = (
            self.producto.nombre
            if self.producto_id else (self.descripcion or 'Servicio')
        )
        return f"-{self.carga} - {self.fecha_salida_manifiesto} - {self.monto} - {self.cliente.nombre}- {concepto}"

    @property
    def referencia(self):
        """Identificador legible de la venta.

        Usa la carga, el pedimento o el PO cuando existen; si no, un folio
        interno ``V-<pk>`` para no mostrar «None» en etiquetas y búsquedas.
        """
        return self.carga or self.pedimento or self.PO or f'V-{self.pk}'
    
    def clean(self):
        """
        Validaciones de integridad financiera nivel bancario.
        RF07: Previene asignación de anticipos a ventas completadas.
        """
        from django.core.exceptions import ValidationError
        
        # RF07: Validar asignación de anticipo
        if self.anticipo_id:
            # Verificar que el anticipo esté disponible
            if not self.anticipo.puede_ser_aplicado() and not self.pk:
                raise ValidationError({
                    'anticipo': f'Este anticipo ya fue {self.anticipo.estado_anticipo.lower()}. '
                               'Solo se pueden asignar anticipos pendientes.'
                })
            
            # Verificar que el anticipo sea del mismo cliente
            if self.anticipo.cliente_id != self.cliente_id:
                raise ValidationError({
                    'anticipo': f'El anticipo seleccionado es del cliente {self.anticipo.cliente.nombre} '
                               f'pero esta venta es de {self.cliente.nombre}. Deben coincidir.'
                })
            
            # RF07: NO permitir asignar anticipo si la venta ya está pagada
            if self.pk and self.estado_cobranza == self.EstadoCobranza.PAGADO:
                # Verificar si cambió el anticipo
                venta_original = Ventas.objects.get(pk=self.pk)
                if venta_original.anticipo_id != self.anticipo_id:
                    raise ValidationError({
                        'anticipo': 'No se puede asignar o cambiar el anticipo de una venta que ya está completamente pagada.'
                    })
        
        # Validar que montos sean positivos. Si el valor es None, el formulario
        # ya reporta el campo requerido; evita reventar en full_clean().
        if self.monto is not None and self.monto.amount <= 0:
            raise ValidationError({
                'monto': 'El monto de la venta debe ser mayor a cero.'
            })
        
        if self.cantidad is not None and self.cantidad <= 0:
            raise ValidationError({
                'cantidad': 'La cantidad debe ser mayor a cero.'
            })

        if self.tipo_registro == self.TipoRegistro.SERVICIO and self.producto_id:
            raise ValidationError({
                'producto': 'Un ingreso por servicio no debe tener un producto físico.'
            })
        if (
            self.tipo_registro in (self.TipoRegistro.VENTA, self.TipoRegistro.MAQUILA)
            and not self.producto_id
        ):
            raise ValidationError({
                'producto': 'Selecciona un producto para este tipo de registro.'
            })
    
    def save(self, *args, **kwargs):
        """Override save para calcular automáticamente campos derivados"""
        # ── Derivados del cliente: exportación y mercado destino ───────
        if self.cliente_id:
            self.tipo_venta = (
                self.TipoVenta.EXPORTACION
                if self.cliente.es_extranjero
                else self.TipoVenta.NACIONAL
            )
            if not self.mercado_destino_id and self.cliente.mercado_destino_id:
                self.mercado_destino = self.cliente.mercado_destino

        # ── Moneda de venta derivada del Monto y tipo de cambio ────────
        moneda = str(self.monto.currency) if self.monto else 'MXN'
        self.moneda_venta = moneda
        if moneda == 'MXN':
            self.tipo_cambio = Decimal('1.0000')

        # Calcular fecha de vencimiento para créditos (siempre, según el término).
        if self.modalidad_pago == self.ModalidadPago.CREDITO and self.termino_credito:
            self.fecha_vencimiento = (
                self.fecha_deposito
                + timedelta(days=self.termino_credito.dias_credito)
            )
        
        # Establecer estado de cobranza inicial
        if self.modalidad_pago == self.ModalidadPago.CONTADO:
            self.estado_cobranza = self.EstadoCobranza.PAGADO
            self.monto_pagado = self.monto
            self.termino_credito = None
            self.fecha_vencimiento = None
        elif self.modalidad_pago == self.ModalidadPago.CREDITO and not self.pk:
            self.estado_cobranza = self.EstadoCobranza.PENDIENTE

        # Auto-transición a VENCIDO cuando la fecha de vencimiento ya pasó
        # (aplica a ventas existentes que se guardan de nuevo sin pago registrado)
        if (
            self.modalidad_pago == self.ModalidadPago.CREDITO
            and self.fecha_vencimiento
            and self.fecha_vencimiento < timezone.now().date()
            and self.estado_cobranza in [
                self.EstadoCobranza.PENDIENTE,
                self.EstadoCobranza.PARCIAL,
            ]
        ):
            self.estado_cobranza = self.EstadoCobranza.VENCIDO
            
        super().save(*args, **kwargs)
        
        # Invalidar cache del dashboard tras guardar venta
        try:
            from ventas.services.cache_service import CuentasPorCobrarCache
            from django.core.cache import cache
            cache.delete('cxc_dashboard_ventas_principal')
        except Exception:
            pass  # No fallar si el cache no está disponible

    
    def saldo_por_cobrar(self):
        """
        Saldo por cobrar real de la venta.

        = monto original + notas de cargo (DocumentoCFDI vigentes)
          - notas de crédito (DocumentoCFDI vigentes) - pagos recibidos.

        Fuente de verdad única para el saldo. Las notas de cargo suman y las
        notas de crédito restan, conforme a la regla de negocio fiscal. Solo
        cuentan las notas en la moneda de la venta: restar una nota en USD a
        una venta en MXN (o al revés) mezclaría importes sin tipo de cambio.
        """
        moneda_venta = str(self.monto.currency)
        cargos = Decimal('0')
        creditos = Decimal('0')
        for doc in self.documentos_cfdi.all():
            if doc.estado != DocumentoCFDI.EstadoDocumento.VIGENTE:
                continue
            if (doc.moneda or 'MXN') != moneda_venta:
                continue
            if doc.subtipo == DocumentoCFDI.SubtipoDocumento.NOTA_CARGO:
                cargos += doc.monto.amount
            elif doc.subtipo in (
                DocumentoCFDI.SubtipoDocumento.NOTA_CREDITO,
                DocumentoCFDI.SubtipoDocumento.DESCUENTO,
            ):
                creditos += doc.monto.amount

        return (
            float(self.monto.amount)
            + float(cargos)
            - float(creditos)
            - float(self.monto_pagado.amount)
        )

    def saldo_pendiente(self):
        """Alias de saldo_por_cobrar() (compatibilidad retroactiva)."""
        return self.saldo_por_cobrar()
    
    def dias_vencido(self):
        """Calcula los días de vencimiento (negativo si no ha vencido)"""
        if not self.fecha_vencimiento:
            return 0
        delta = timezone.now().date() - self.fecha_vencimiento
        return delta.days
    
    def esta_vencida(self):
        """Determina si la venta está vencida"""
        return self.dias_vencido() > 0 and self.estado_cobranza in [self.EstadoCobranza.PENDIENTE, self.EstadoCobranza.PARCIAL]
    
    def calcular_interes_mora(self):
        """Calcula el interés moratorio acumulado"""
        if not self.esta_vencida() or not self.termino_credito:
            return 0
        
        dias_mora = self.dias_vencido()
        meses_mora = dias_mora / 30.0
        saldo = self.saldo_pendiente()
        interes_total = saldo * float(self.termino_credito.tasa_interes_mensual) * meses_mora
        
        return round(interes_total, 2)
    
    def monto_total_con_interes(self):
        """Calcula el monto total incluyendo intereses moratorios"""
        return self.saldo_pendiente() + self.calcular_interes_mora()
    
    @property
    def es_exportacion(self):
        """Determina si es una venta de exportación"""
        return self.tipo_venta == self.TipoVenta.EXPORTACION
    
    @property
    def requiere_documentacion_especial(self):
        """Determina si requiere documentación especial basado en el mercado"""
        if self.mercado_destino:
            return self.mercado_destino.requiere_documentacion_especial
        return self.es_exportacion
    
    @staticmethod
    def derive_estado_desde_totales(total_ventas, total_pagado, fecha_vencimiento):
        """
        Deriva el estado de cobranza a partir de totales agregados.
        Fuente de verdad única usada por views y management commands.
        """
        from django.utils import timezone as tz
        saldo = total_ventas - total_pagado
        if saldo <= 0:
            return 'Pagado'
        hoy = tz.now().date()
        vencida = bool(fecha_vencimiento and fecha_vencimiento < hoy)
        if total_pagado > 0:
            return 'Vencido' if vencida else 'Parcial'
        return 'Vencido' if vencida else 'Pendiente'

    def _sync_saldo_cxc(self):
        """Mantiene SaldoCliente sincronizado con el estado real de Ventas."""
        try:
            saldo = self.saldo_cxc  # reverse OneToOne accessor
            saldo.saldo_pendiente = Money(
                self.saldo_por_cobrar(), self.monto.currency
            )
            saldo.estado = self.estado_cobranza.upper()
            ultimo_pago = self.pagos.order_by('-fecha_pago').first()
            if ultimo_pago:
                saldo.fecha_ultimo_pago = ultimo_pago.fecha_registro
            saldo.save(update_fields=[
                'saldo_pendiente_amount', 'saldo_pendiente_currency',
                'estado', 'fecha_ultimo_pago',
            ])
        except Exception:
            pass  # SaldoCliente no existe en ventas de contado

    def actualizar_estado_cobranza(self):
        """Actualiza el estado de cobranza basado en los pagos registrados"""
        if self.modalidad_pago == self.ModalidadPago.CONTADO:
            return

        estado_anterior = self.estado_cobranza

        total_pagos = sum(pago.monto_pago.amount for pago in self.pagos.all())
        self.monto_pagado.amount = total_pagos
        
        saldo = self.saldo_pendiente()
        
        if saldo <= 0:
            self.estado_cobranza = self.EstadoCobranza.PAGADO
        elif total_pagos > 0:
            if self.esta_vencida():
                self.estado_cobranza = self.EstadoCobranza.VENCIDO
            else:
                self.estado_cobranza = self.EstadoCobranza.PARCIAL
        else:
            if self.esta_vencida():
                self.estado_cobranza = self.EstadoCobranza.VENCIDO
            else:
                self.estado_cobranza = self.EstadoCobranza.PENDIENTE

        if self.estado_cobranza != estado_anterior:
            try:
                from auditoria.request_context import registrar_evento_modelo
                registrar_evento_modelo(
                    tipo_accion='update',
                    descripcion=f'Estado de cobranza cambió de {estado_anterior} a {self.estado_cobranza}',
                    modelo_afectado='Ventas',
                    objeto_id=str(self.pk),
                    campos_modificados={
                        'estado_cobranza': {'de': estado_anterior, 'a': self.estado_cobranza}
                    },
                )
            except Exception:
                pass

        self._sync_saldo_cxc()
        self.save()
        
    class Meta:
        verbose_name = 'Venta'
        verbose_name_plural = 'Ventas'
        ordering = ['-fecha_registro']
        indexes = [
            models.Index(fields=['modalidad_pago', 'estado_cobranza']),
            models.Index(fields=['fecha_vencimiento']),
            models.Index(fields=['cliente', 'estado_cobranza']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(tipo_registro='SERVICIO', producto__isnull=True)
                    | models.Q(
                        tipo_registro__in=['VENTA', 'MAQUILA'],
                        producto__isnull=False,
                    )
                ),
                name='venta_producto_segun_tipo_registro',
            ),
        ]

class PagoVenta(models.Model):
    """
    Modelo para rastrear pagos individuales de ventas a crédito.
    
    Estándares Bancarios Implementados:
    - RF01: Un pago solo puede pertenecer a UNA venta (garantizado por ForeignKey)
    - RF02: No se permiten pagos a ventas completadas (validación clean)
    - RF03: No se permiten sobrepagos (validación clean)
    - RF04: Transacciones atómicas con control de concurrencia
    - RF05: Auditoría completa de cada pago
    - RF06: Validación en múltiples niveles (BD + Modelo + Formulario)
    """
    from gastos.models import Cuenta
    
    venta = models.ForeignKey(
        Ventas, 
        on_delete=models.CASCADE, 
        related_name='pagos',
        help_text="Venta a la que pertenece este pago (relación 1:N)"
    )
    fecha_pago = models.DateField()
    monto_pago = MoneyField(
        max_digits=12, 
        decimal_places=2, 
        default_currency='MXN'
    )
    tipo_cambio = models.DecimalField(
        max_digits=10,
        decimal_places=4,
        default=Decimal('1.0000'),
        verbose_name='Tipo de cambio',
        help_text=(
            'MXN por 1 unidad de la moneda del pago. '
            'En pagos en pesos debe ser 1.0000.'
        ),
    )
    cuenta_destino = models.ForeignKey(Cuenta, on_delete=models.CASCADE)
    
    class MetodoPago(models.TextChoices):
        EFECTIVO = 'Efectivo', 'Efectivo'
        TRANSFERENCIA = 'Transferencia', 'Transferencia Bancaria'
        CHEQUE = 'Cheque', 'Cheque'
        TARJETA = 'Tarjeta', 'Tarjeta de Crédito/Débito'
        
    metodo_pago = models.CharField(max_length=15, choices=MetodoPago.choices)
    referencia = models.CharField(
        max_length=100, 
        blank=True, 
        null=True, 
        help_text="Número de referencia, cheque o ID de transacción"
    )
    notas = models.TextField(blank=True, null=True)
    fecha_registro = models.DateTimeField(auto_now_add=True)
    
    # Comprobante de pago (imagen o PDF)
    comprobante_pago = models.FileField(
        upload_to='comprobantes_pagos/%Y/%m/',
        blank=True,
        null=True,
        help_text="Comprobante de pago (imagen o PDF)",
        verbose_name="Comprobante de Pago"
    )

    # ── Recibo Electrónico de Pago (REP / complemento de pago) ────────────
    folio_rep = models.CharField(
        max_length=50, blank=True, null=True,
        verbose_name='Folio REP',
        help_text="Folio del Recibo Electrónico de Pago (complemento de pago)."
    )
    uuid_rep = models.CharField(
        max_length=36, blank=True, null=True,
        verbose_name='UUID REP',
        help_text="UUID (folio fiscal) del Recibo Electrónico de Pago."
    )
    banco_origen = models.ForeignKey(
        'gastos.Banco',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='Banco origen del depósito',
        help_text="Banco del cliente desde el cual se depositó (ej: Bancomer, Santander)."
    )

    def __str__(self):
        return f"Pago {self.monto_pago} - {self.venta.carga} - {self.fecha_pago}"

    @property
    def es_moneda_extranjera(self):
        """True si el pago está en una moneda distinta a MXN."""
        return bool(self.monto_pago) and str(self.monto_pago.currency) != 'MXN'

    @property
    def monto_pago_mxn(self):
        """Equivalente en pesos del pago según su tipo de cambio."""
        if not self.monto_pago:
            return Decimal('0.00')
        if str(self.monto_pago.currency) == 'MXN':
            return self.monto_pago.amount
        return (self.monto_pago.amount * self.tipo_cambio).quantize(Decimal('0.01'))

    def clean(self):
        """
        Validaciones de nivel bancario ANTES de guardar.
        Garantiza integridad financiera absoluta.
        """
        from django.core.exceptions import ValidationError
        
        if not self.venta_id:
            return  # Skip si aún no hay venta asignada (formulario vacío)
        
        # RF02: PROHIBIDO pagar ventas ya completadas
        if self.venta.estado_cobranza == Ventas.EstadoCobranza.PAGADO:
            raise ValidationError({
                'venta': 'Esta venta ya está completamente pagada. No se permiten más pagos.'
            })
        
        # RF03: PROHIBIDO sobrepagar una venta
        saldo_actual = self.venta.saldo_pendiente()
        
        # Si estamos editando, restar el monto original del pago
        if self.pk:
            pago_anterior = PagoVenta.objects.get(pk=self.pk)
            saldo_actual += float(pago_anterior.monto_pago.amount)
        
        if float(self.monto_pago.amount) > saldo_actual:
            raise ValidationError({
                'monto_pago': f'El monto del pago (${self.monto_pago.amount:,.2f}) excede el saldo pendiente (${saldo_actual:,.2f}). '
                              f'No se permiten sobrepagos.'
            })
        
        # Validar que no sea un monto negativo o cero
        if self.monto_pago.amount <= 0:
            raise ValidationError({
                'monto_pago': 'El monto del pago debe ser mayor a cero.'
            })

        # Tipo de cambio obligatorio para pagos en moneda extranjera
        if (
            str(self.monto_pago.currency) != 'MXN'
            and (not self.tipo_cambio or self.tipo_cambio <= 0)
        ):
            raise ValidationError({
                'tipo_cambio': 'Indica el tipo de cambio del pago en moneda extranjera.'
            })

        # Validar fecha de pago no sea futura
        if self.fecha_pago > timezone.now().date():
            raise ValidationError({
                'fecha_pago': 'La fecha del pago no puede ser futura.'
            })
        
        # Validar que la venta sea a crédito
        if self.venta.modalidad_pago != Ventas.ModalidadPago.CREDITO:
            raise ValidationError({
                'venta': 'Solo se pueden registrar pagos para ventas a crédito.'
            })
    
    def save(self, *args, **kwargs):
        """
        Guarda el pago con transacción atómica y control de concurrencia.
        Implementa estándares bancarios de integridad transaccional.
        """
        from django.db import transaction
        from django.core.exceptions import ValidationError

        # Normalizar tipo de cambio: los pagos en pesos siempre van a 1.0.
        if self.monto_pago and str(self.monto_pago.currency) == 'MXN':
            self.tipo_cambio = Decimal('1.0000')

        # RF04: Ejecutar TODA la operación en transacción atómica
        with transaction.atomic():
            # Control de concurrencia: bloquear la venta para evitar race conditions
            venta_bloqueada = Ventas.objects.select_for_update().get(pk=self.venta_id)
            
            # Validar nuevamente dentro de la transacción
            if venta_bloqueada.estado_cobranza == Ventas.EstadoCobranza.PAGADO and not self.pk:
                raise ValidationError('La venta ya está completamente pagada.')
            
            # Guardar el pago
            es_nuevo = self.pk is None
            super().save(*args, **kwargs)
            
            # Actualizar el estado de la venta
            venta_bloqueada.actualizar_estado_cobranza()
            
            # RF05: Auditoría completa
            self._registrar_auditoria(es_nuevo, venta_bloqueada)
        
        # Invalidar cache del dashboard tras registrar pago
        try:
            from django.core.cache import cache
            cache.delete('cxc_dashboard_ventas_principal')
        except Exception:
            pass  # No fallar si el cache no está disponible
    
    def _registrar_auditoria(self, es_nuevo, venta):
        """Registra el pago en auditoría para trazabilidad completa"""
        try:
            from auditoria.request_context import registrar_evento_modelo
            registrar_evento_modelo(
                tipo_accion='create' if es_nuevo else 'update',
                descripcion=f'Pago de ${self.monto_pago.amount:,.2f} registrado para venta {venta.carga}. '
                           f'Saldo restante: ${venta.saldo_pendiente():,.2f}',
                modelo_afectado='PagoVenta',
                objeto_id=str(self.pk),
                campos_modificados={
                    'monto_pago': float(self.monto_pago.amount),
                    'metodo_pago': self.metodo_pago,
                    'venta_id': venta.id,
                    'saldo_pendiente_venta': venta.saldo_pendiente(),
                },
            )
        except Exception:
            pass  # No fallar la transacción por errores de auditoría
        
    class Meta:
        verbose_name = 'Pago de Venta'
        verbose_name_plural = 'Pagos de Ventas'
        ordering = ['-fecha_pago', '-fecha_registro']
        indexes = [
            models.Index(fields=['venta', 'fecha_pago']),
            models.Index(fields=['fecha_pago']),
        ]
        # Constraint de BD: asegurar que monto_pago sea siempre positivo
        constraints = [
            models.CheckConstraint(
                condition=models.Q(monto_pago__gt=0),
                name='pago_venta_monto_positivo'
            ),
        ]


# =============================================================================
# MODELOS DE CUENTAS POR COBRAR - EXTENSION DEL SISTEMA
# =============================================================================

class SaldoCliente(models.Model):
    """
    RF1: Tabla central para el control de saldos por cliente.
    Se crea automáticamente cuando hay una venta a crédito.
    RF2: Actualiza saldo instantáneamente con cada abono registrado.
    """
    from django.contrib.auth.models import User
    
    # Relaciones principales
    cliente = models.ForeignKey(
        Cliente, 
        on_delete=models.PROTECT,
        related_name='saldos_cxc',
        help_text="Cliente asociado al saldo"
    )
    venta = models.OneToOneField(
        Ventas,
        on_delete=models.CASCADE,
        related_name='saldo_cxc',
        unique=True,
        help_text="Venta que origina este saldo"
    )
    
    # Montos y fechas
    monto_original = MoneyField(
        max_digits=12, 
        decimal_places=2,
        default_currency='MXN',
        help_text="Monto original de la venta a crédito"
    )
    saldo_pendiente = MoneyField(
        max_digits=12, 
        decimal_places=2,
        default_currency='MXN',
        help_text="Saldo actual después de abonos"
    )
    fecha_creacion = models.DateTimeField(
        auto_now_add=True,
        help_text="Momento en que se registró la deuda"
    )
    fecha_vencimiento = models.DateField(
        help_text="Fecha límite para pago sin intereses"
    )
    fecha_ultimo_pago = models.DateTimeField(
        null=True, 
        blank=True,
        help_text="Fecha del último pago registrado"
    )
    
    # Control de estado
    class EstadosSaldo(models.TextChoices):
        PENDIENTE = 'PENDIENTE', 'Pendiente'
        PARCIAL = 'PARCIAL', 'Parcial'
        PAGADO = 'PAGADO', 'Pagado'
        VENCIDO = 'VENCIDO', 'Vencido'
        INCOBRABLE = 'INCOBRABLE', 'Incobrable'
    
    estado = models.CharField(
        max_length=20, 
        choices=EstadosSaldo.choices, 
        default=EstadosSaldo.PENDIENTE,
        help_text="Estado actual del saldo"
    )
    
    # Metadatos
    moneda = models.CharField(
        max_length=3, 
        default='MXN',
        help_text="Moneda del saldo (MXN, USD, etc.)"
    )
    notas = models.TextField(
        blank=True,
        help_text="Notas adicionales sobre el saldo o gestiones de cobranza"
    )
    
    def __str__(self):
        return f"{self.cliente.nombre} - {self.monto_original} ({self.estado})"
    
    class Meta:
        db_table = 'ventas_saldo_cliente'
        verbose_name = 'Saldo por Cobrar'
        verbose_name_plural = 'Saldos por Cobrar'
        indexes = [
            models.Index(fields=['cliente', 'estado']),
            models.Index(fields=['fecha_vencimiento']),
            models.Index(fields=['estado', 'fecha_vencimiento']),
            models.Index(fields=['cliente', 'fecha_creacion']),
        ]
        ordering = ['-fecha_creacion']
    
    def dias_vencido(self):
        """RF3: Calcula días transcurridos desde vencimiento"""
        if self.fecha_vencimiento <= timezone.now().date():
            return (timezone.now().date() - self.fecha_vencimiento).days
        return 0
    
    def categoria_antiguedad(self):
        """RF3: Determina categoría de antigüedad del saldo según días vencidos"""
        dias = self.dias_vencido()
        if dias <= 0:
            return 'CORRIENTE'
        elif dias <= 30:
            return 'CORRIENTE'
        elif dias <= 60:
            return 'VENCIDO_1'  # 31-60 días
        elif dias <= 90:
            return 'VENCIDO_2'  # 61-90 días
        else:
            return 'VENCIDO_3'  # +90 días
    
    def porcentaje_pagado(self):
        """Calcula porcentaje pagado del total"""
        if self.monto_original.amount > 0:
            pagado = self.monto_original.amount - self.saldo_pendiente.amount
            return round((pagado / self.monto_original.amount) * 100, 2)
        return 0
    
    def interes_moratorio_acumulado(self):
        """Calcula interés moratorio acumulado si aplica"""
        if (self.dias_vencido() > 0 and 
            self.venta.termino_credito and 
            self.saldo_pendiente.amount > 0):
            
            dias_mora = self.dias_vencido()
            meses_mora = dias_mora / 30.0
            tasa_mensual = float(self.venta.termino_credito.tasa_interes_mensual)
            interes = float(self.saldo_pendiente.amount) * tasa_mensual * meses_mora
            return round(interes, 2)
        return 0
    
    def monto_total_con_intereses(self):
        """Calcula monto total incluyendo intereses moratorios"""
        return float(self.saldo_pendiente.amount) + self.interes_moratorio_acumulado()


class AntigüedadSaldo(models.Model):
    """
    RF3: Snapshot de antigüedad de saldos por cliente en una fecha específica.
    Se calcula periódicamente (diario/semanal) para análisis histórico y trending.
    """
    
    # Identificación y fecha de cálculo
    cliente = models.ForeignKey(
        Cliente, 
        on_delete=models.CASCADE,
        related_name='historico_aging',
        help_text="Cliente analizado"
    )
    fecha_calculo = models.DateField(
        default=timezone.now,
        help_text="Fecha en que se calculó este aging"
    )
    
    # Distribución por buckets de aging (RF3)
    corriente = MoneyField(
        max_digits=12, 
        decimal_places=2, 
        default_currency='MXN',
        default=0,
        help_text="Saldos 0-30 días desde vencimiento"
    )
    vencido_1 = MoneyField(
        max_digits=12, 
        decimal_places=2, 
        default_currency='MXN',
        default=0,
        help_text="Saldos 31-60 días vencidos"
    )
    vencido_2 = MoneyField(
        max_digits=12, 
        decimal_places=2, 
        default_currency='MXN',
        default=0,
        help_text="Saldos 61-90 días vencidos"
    )
    vencido_3 = MoneyField(
        max_digits=12, 
        decimal_places=2, 
        default_currency='MXN',
        default=0,
        help_text="Saldos +90 días vencidos (morosos críticos)"
    )
    
    # Totales y métricas derivadas
    total_saldo = MoneyField(
        max_digits=12, 
        decimal_places=2, 
        default_currency='MXN',
        default=0,
        help_text="Total de saldos pendientes"
    )
    numero_facturas = models.PositiveIntegerField(
        default=0,
        help_text="Cantidad de facturas pendientes"
    )
    promedio_dias_pago = models.FloatField(
        null=True, 
        blank=True,
        help_text="Promedio histórico de días para pago completo"
    )
    
    # Metadatos
    moneda = models.CharField(
        max_length=3, 
        default='MXN',
        help_text="Moneda base para los cálculos"
    )
    calculado_por = models.CharField(
        max_length=100,
        default='Sistema',
        help_text="Sistema o usuario que ejecutó el cálculo"
    )
    
    def __str__(self):
        return f"{self.cliente.nombre} - Aging {self.fecha_calculo} - Total: {self.total_saldo}"
    
    class Meta:
        db_table = 'ventas_antiguedad_saldo'
        verbose_name = 'Análisis de Antigüedad'
        verbose_name_plural = 'Análisis de Antigüedad de Saldos'
        unique_together = [('cliente', 'fecha_calculo')]
        indexes = [
            models.Index(fields=['fecha_calculo']),
            models.Index(fields=['cliente', 'fecha_calculo']),
            models.Index(fields=['fecha_calculo', 'total_saldo']),
        ]
        ordering = ['-fecha_calculo', '-total_saldo']
    
    @property
    def porcentaje_corriente(self):
        """% del total que está corriente (no vencido)"""
        if self.total_saldo.amount > 0:
            return round((self.corriente.amount / self.total_saldo.amount) * 100, 2)
        return 0
    
    @property
    def porcentaje_vencido_critico(self):
        """% del total en categorías críticas (61+ días)"""
        if self.total_saldo.amount > 0:
            critico = self.vencido_2.amount + self.vencido_3.amount
            return round((critico / self.total_saldo.amount) * 100, 2)
        return 0
    
    @property 
    def clasificacion_riesgo(self):
        """Califica el riesgo del cliente basado en distribución de aging"""
        if self.total_saldo.amount == 0:
            return 'SIN_SALDO'
        
        pct_vencido_critico = self.porcentaje_vencido_critico
        
        if pct_vencido_critico >= 50:
            return 'ALTO'
        elif pct_vencido_critico >= 25:
            return 'MEDIO'
        elif pct_vencido_critico > 0:
            return 'BAJO'
        else:
            return 'EXCELENTE'
    
    def distribucion_porcentual(self):
        """Retorna dict con distribución porcentual por categoría"""
        if self.total_saldo.amount > 0:
            total = float(self.total_saldo.amount)
            return {
                'corriente': round((float(self.corriente.amount) / total) * 100, 2),
                'vencido_1': round((float(self.vencido_1.amount) / total) * 100, 2),
                'vencido_2': round((float(self.vencido_2.amount) / total) * 100, 2),
                'vencido_3': round((float(self.vencido_3.amount) / total) * 100, 2),
            }
        return {'corriente': 0, 'vencido_1': 0, 'vencido_2': 0, 'vencido_3': 0}


class EstadoCuentaCliente(models.Model):
    """
    RF4: Registra la generación de estados de cuenta para auditoría
    y facilita regeneración o consulta de reportes históricos.
    """
    from django.contrib.auth.models import User
    
    # Identificación del estado de cuenta
    cliente = models.ForeignKey(
        Cliente, 
        on_delete=models.CASCADE,
        related_name='estados_cuenta',
        help_text="Cliente del estado de cuenta"
    )
    fecha_generacion = models.DateTimeField(
        auto_now_add=True,
        help_text="Momento en que se generó el reporte"
    )
    
    # Período del reporte
    periodo_inicio = models.DateField(
        help_text="Fecha de inicio del período analizado"
    )
    periodo_fin = models.DateField(
        help_text="Fecha de fin del período analizado"
    )
    
    # Resumen financiero del estado de cuenta (RF4: Venta Original - Suma de Abonos = Saldo Pendiente)
    saldo_inicial = MoneyField(
        max_digits=12,
        decimal_places=2,
        default_currency='MXN',
        default=0,
        help_text="Saldo acumulado de ventas anteriores al inicio del período"
    )
    total_ventas = MoneyField(
        max_digits=12, 
        decimal_places=2, 
        default_currency='MXN',
        default=0,
        help_text="Total de ventas a crédito en el período"
    )
    total_abonos = MoneyField(
        max_digits=12, 
        decimal_places=2, 
        default_currency='MXN',
        default=0,
        help_text="Total de abonos/pagos recibidos en el período"
    )
    saldo_final = MoneyField(
        max_digits=12, 
        decimal_places=2, 
        default_currency='MXN',
        default=0,
        help_text="Saldo pendiente al final del período (Ventas - Abonos)"
    )
    numero_facturas = models.PositiveIntegerField(
        default=0,
        help_text="Cantidad de facturas incluidas en el período"
    )
    
    # Control de generación y formato
    class FormatoEstado(models.TextChoices):
        WEB = 'WEB', 'Vista Web'
        PDF = 'PDF', 'Documento PDF'
        EXCEL = 'EXCEL', 'Hoja de Excel'
    
    formato_generado = models.CharField(
        max_length=10,
        choices=FormatoEstado.choices,
        default=FormatoEstado.WEB,
        help_text="Formato en que se generó el estado de cuenta"
    )
    
    archivo_generado = models.FileField(
        upload_to='estados_cuenta/%Y/%m/', 
        null=True, 
        blank=True,
        help_text="Archivo generado (PDF o Excel) si aplica"
    )
    
    # Metadatos de auditoría
    generado_por = models.CharField(
        max_length=150,
        help_text="Usuario que generó el estado de cuenta"
    )
    notas = models.TextField(
        blank=True,
        help_text="Notas adicionales sobre el estado de cuenta"
    )
    
    def __str__(self):
        return f"Estado {self.cliente.nombre} - {self.periodo_inicio} a {self.periodo_fin}"
    
    class Meta:
        db_table = 'ventas_estado_cuenta_cliente'
        verbose_name = 'Estado de Cuenta'
        verbose_name_plural = 'Estados de Cuenta de Clientes'
        indexes = [
            models.Index(fields=['cliente', 'fecha_generacion']),
            models.Index(fields=['periodo_inicio', 'periodo_fin']),
            models.Index(fields=['fecha_generacion']),
        ]
        ordering = ['-fecha_generacion']
    
    @property
    def duracion_periodo(self):
        """Calcula la duración del período en días"""
        return (self.periodo_fin - self.periodo_inicio).days
    
    @property
    def porcentaje_recuperacion(self):
        """Calcula el % de recuperación (abonos vs ventas)"""
        if self.total_ventas.amount > 0:
            return round((self.total_abonos.amount / self.total_ventas.amount) * 100, 2)
        return 0
    
    @property
    def promedio_por_factura(self):
        """Calcula el monto promedio por factura"""
        if self.numero_facturas > 0:
            return round(self.total_ventas.amount / self.numero_facturas, 2)
        return 0
    
    def nombre_archivo_sugerido(self):
        """Genera nombre sugerido para archivo de descarga"""
        fecha_inicio = self.periodo_inicio.strftime('%Y%m%d')
        fecha_fin = self.periodo_fin.strftime('%Y%m%d')
        cliente_limpio = ''.join(c for c in self.cliente.nombre if c.isalnum() or c in ' -_')[:20]
        return f"EstadoCuenta_{cliente_limpio}_{fecha_inicio}_{fecha_fin}"


class ConfiguracionCuentasPorCobrar(models.Model):
    """
    Configuraciones globales del módulo de cuentas por cobrar.
    Permite ajustar comportamiento sin cambios de código.
    Solo debe existir UN registro de configuración en el sistema.
    """
    
    # Parámetros de aging (RF3)
    dias_corriente = models.PositiveIntegerField(
        default=30,
        help_text="Días máximos para considerar saldo como 'Corriente'"
    )
    dias_vencido_1 = models.PositiveIntegerField(
        default=60,
        help_text="Días máximos para 'Vencido 1' (31-60 días)"
    )
    dias_vencido_2 = models.PositiveIntegerField(
        default=90,
        help_text="Días máximos para 'Vencido 2' (61-90 días)"
    )
    # Nota: Todo lo que exceda dias_vencido_2 se considera 'Vencido 3' (+90 días)
    
    # Automatización de procesos
    calculo_automatico_aging = models.BooleanField(
        default=True,
        help_text="Activar cálculo automático diario de aging"
    )
    hora_calculo_aging = models.TimeField(
        default='02:00:00',
        help_text="Hora del día para ejecutar cálculo automático"
    )
    
    class FrecuenciaCalculo(models.TextChoices):
        DIARIO = 'DIARIO', 'Diario'
        SEMANAL = 'SEMANAL', 'Semanal'
    
    frecuencia_calculo = models.CharField(
        max_length=10,
        choices=FrecuenciaCalculo.choices,
        default=FrecuenciaCalculo.DIARIO,
        help_text="Frecuencia para cálculo automático de aging"
    )
    
    # Alertas y notificaciones
    enviar_alertas_vencimiento = models.BooleanField(
        default=True,
        help_text="Enviar alertas automáticas por vencimientos próximos"
    )
    dias_previos_alerta = models.PositiveIntegerField(
        default=5,
        help_text="Días antes del vencimiento para enviar alerta"
    )
    email_responsable_cobranza = models.EmailField(
        blank=True,
        help_text="Email del responsable de cobranza para recibir alertas"
    )
    
    # Límites y validaciones
    permitir_sobregiro_credito = models.BooleanField(
        default=False,
        help_text="Permitir ventas que excedan límite de crédito (con autorización)"
    )
    porcentaje_sobregiro_permitido = models.FloatField(
        default=10.0,
        validators=[MinValueValidator(0.0), MaxValueValidator(100.0)],
        help_text="Porcentaje máximo de sobregiro permitido sobre límite de crédito"
    )

    # Tipo de cambio de referencia
    tipo_cambio_usd = models.DecimalField(
        max_digits=10,
        decimal_places=4,
        default=17.0000,
        validators=[MinValueValidator(0.0001)],
        help_text="Tipo de cambio USD→MXN vigente (actualizar manualmente cada día)"
    )
    
    # Metadatos
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_modificacion = models.DateTimeField(auto_now=True)
    
    def __str__(self):
        return f"Configuración CxC - Aging cada {self.frecuencia_calculo.lower()}"
    
    class Meta:
        db_table = 'ventas_configuracion_cxc'
        verbose_name = 'Configuración de Cuentas por Cobrar'
        verbose_name_plural = 'Configuraciones de Cuentas por Cobrar'
    
    def save(self, *args, **kwargs):
        """Asegurar que solo existe una configuración"""
        if not self.pk and ConfiguracionCuentasPorCobrar.objects.exists():
            raise ValueError("Solo se permite una configuración de Cuentas por Cobrar")
        super().save(*args, **kwargs)
    
    @classmethod
    def obtener_configuracion(cls):
        """Obtiene o crea la configuración única del sistema"""
        config, created = cls.objects.get_or_create(
            pk=1,
            defaults={
                'dias_corriente': 30,
                'dias_vencido_1': 60,
                'dias_vencido_2': 90,
                'calculo_automatico_aging': True,
                'enviar_alertas_vencimiento': True,
                'dias_previos_alerta': 5,
                'permitir_sobregiro_credito': False,
                'porcentaje_sobregiro_permitido': 10.0,
                'tipo_cambio_usd': 17.0000,
            }
        )
        return config


# =============================================================================
# OBLIGACIONES FISCALES
# =============================================================================

class ObligacionFiscal(models.Model):
    """
    Registro manual de obligaciones fiscales por período semestral.
    Se captura desde el admin para incluirlo en el reporte global de cobranza.
    """
    periodo = models.CharField(
        max_length=100,
        help_text="Ej: Semestre Julio-Diciembre 2025"
    )
    isr_ingresos_propios = MoneyField(
        max_digits=14, decimal_places=2, default_currency='MXN', default=0,
        help_text="ISR Ingresos Propios"
    )
    isr_resico = MoneyField(
        max_digits=14, decimal_places=2, default_currency='MXN', default=0,
        help_text="ISR RESICO Servicios Profesionales"
    )
    isr_retenciones_salarios = MoneyField(
        max_digits=14, decimal_places=2, default_currency='MXN', default=0,
        help_text="ISR Retenciones por Salarios"
    )
    iva_retenciones_profesionales = MoneyField(
        max_digits=14, decimal_places=2, default_currency='MXN', default=0,
        help_text="IVA Retenciones Servicios Profesionales"
    )
    fecha_registro = models.DateTimeField(auto_now_add=True)

    def total_impuestos(self):
        return (
            self.isr_ingresos_propios.amount
            + self.isr_resico.amount
            + self.isr_retenciones_salarios.amount
            + self.iva_retenciones_profesionales.amount
        )

    def __str__(self):
        return f"Impuestos {self.periodo}"

    class Meta:
        verbose_name = 'Obligación Fiscal'
        verbose_name_plural = 'Obligaciones Fiscales'
        ordering = ['-fecha_registro']

    def rangos_aging_configurados(self):
        """Retorna dict con los rangos de aging configurados"""
        return {
            'corriente': f"0-{self.dias_corriente} días",
            'vencido_1': f"{self.dias_corriente + 1}-{self.dias_vencido_1} días",
            'vencido_2': f"{self.dias_vencido_1 + 1}-{self.dias_vencido_2} días",
            'vencido_3': f"{self.dias_vencido_2 + 1}+ días (moroso crítico)"
        }


# =============================================================================
# DOCUMENTOS CFDI (fuente de verdad fiscal unificada)
# =============================================================================

class DocumentoCFDI(models.Model):
    """
    Registro unificado de CFDI (facturas, notas de cargo/crédito, recibos
    electrónicos de pago y remanentes de anticipo).

    Reemplaza los campos fiscales sueltos que vivían en Ventas y Anticipo.
    Cada documento puede vincularse a una venta, un anticipo y/o un pago,
    y las notas de cargo/crédito alimentan el saldo por cobrar.
    """

    class TipoDocumento(models.TextChoices):
        INGRESO = 'I', 'Ingreso'
        EGRESO = 'E', 'Egreso'
        PAGO = 'P', 'Pago (Recibo Electrónico)'

    class SubtipoDocumento(models.TextChoices):
        VENTA_NACIONAL = 'venta_nacional', 'Venta Nacional'
        VENTA_EXPORTACION = 'venta_exportacion', 'Venta Exportación'
        INGRESO_SERVICIO = 'ingreso_servicio', 'Ingreso por Servicio'
        OTROS_INGRESOS = 'otros_ingresos', 'Otros Ingresos (sin CFDI)'
        INGRESO_MIXTO = 'ingreso_mixto', 'Ingreso Mixto (revisión)'
        NOTA_CARGO = 'nota_cargo', 'Nota de Cargo'
        REMANENTE_ANTICIPO = 'remanente_anticipo', 'Remanente de Anticipo'
        NOTA_CREDITO = 'nota_credito', 'Nota de Crédito'
        DESCUENTO = 'descuento', 'Descuento'
        RECIBO_PAGO = 'recibo_pago', 'Recibo Electrónico de Pago'

    class EstadoDocumento(models.TextChoices):
        VIGENTE = 'VIGENTE', 'Vigente'
        CANCELADO = 'CANCELADO', 'Cancelado'

    cliente = models.ForeignKey(
        Cliente, on_delete=models.PROTECT, related_name='documentos_cfdi'
    )
    tipo = models.CharField(max_length=1, choices=TipoDocumento.choices)
    subtipo = models.CharField(max_length=20, choices=SubtipoDocumento.choices)

    # Identificación SAT
    serie = models.CharField(max_length=25, blank=True, null=True)
    folio = models.CharField(max_length=50, blank=True, null=True)
    uuid = models.CharField(
        max_length=36, blank=True, null=True, unique=True, db_index=True,
        verbose_name='UUID (folio fiscal)',
    )

    fecha_emision = models.DateField(null=True, blank=True)
    fecha_timbrado = models.DateTimeField(null=True, blank=True)

    # Montos
    monto = MoneyField(max_digits=14, decimal_places=2, default_currency='MXN')
    moneda = models.CharField(max_length=3, default='MXN')
    tipo_cambio = models.DecimalField(max_digits=10, decimal_places=4, default=1.0000)

    # Estado fiscal
    estado = models.CharField(
        max_length=10, choices=EstadoDocumento.choices, default=EstadoDocumento.VIGENTE
    )

    # Relación con documento padre (TipoRelacion SAT)
    cfdi_relacionado = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='documentos_relacionados',
    )
    tipo_relacion = models.CharField(
        max_length=2, blank=True, null=True,
        help_text="Código SAT TipoRelacion (01 NC, 02 ND, 03 devolución, 07 anticipo...)"
    )

    # Vínculos con entidades de negocio
    venta = models.ForeignKey(
        Ventas, on_delete=models.CASCADE, null=True, blank=True,
        related_name='documentos_cfdi',
    )
    anticipo = models.ForeignKey(
        Anticipo, on_delete=models.CASCADE, null=True, blank=True,
        related_name='documentos_cfdi',
    )
    pago_venta = models.OneToOneField(
        PagoVenta, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='documento_cfdi',
    )

    # Archivos
    archivo_xml = models.FileField(upload_to='cfdi/xml/%Y/%m/', blank=True, null=True)
    archivo_pdf = models.FileField(upload_to='cfdi/pdf/%Y/%m/', blank=True, null=True)

    descripcion = models.TextField(
        blank=True, default='',
        verbose_name='Descripción',
        help_text='Descripción libre del documento (por ejemplo, motivo de un descuento).',
    )

    # Conceptos del CFDI (bienes o servicios, cantidades y claves SAT)
    conceptos = models.JSONField(
        default=list, blank=True,
        verbose_name='Conceptos',
        help_text='Lista de conceptos extraídos del XML (clave, descripción, cantidad, unidad...).',
    )

    detalle_complemento = models.JSONField(
        default=dict,
        blank=True,
        verbose_name='Detalle del complemento',
        help_text=(
            'Detalle de pagos REP y documentos relacionados extraído del XML, '
            'con montos decimales serializados como texto.'
        ),
    )

    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.get_subtipo_display()} {self.folio or self.uuid or self.pk}"

    def es_nota_que_afecta_saldo(self):
        """True si el documento es una nota de cargo o crédito vigente."""
        return (
            self.estado == self.EstadoDocumento.VIGENTE
            and self.subtipo in (
                self.SubtipoDocumento.NOTA_CARGO,
                self.SubtipoDocumento.NOTA_CREDITO,
                self.SubtipoDocumento.DESCUENTO,
            )
        )

    class Meta:
        verbose_name = 'Documento CFDI'
        verbose_name_plural = 'Documentos CFDI'
        ordering = ['-fecha_emision', '-creado_en']
        indexes = [
            models.Index(fields=['cliente', 'fecha_emision']),
            models.Index(fields=['subtipo', 'estado']),
            models.Index(fields=['venta', 'subtipo', 'estado']),
        ]


class SolicitudDescargaSAT(models.Model):
    """Solicitud al servicio de Descarga Masiva del SAT (CFDI 4.0, XML).

    El SAT responde de forma asíncrona: primero acepta la solicitud, después
    la procesa y al terminar entrega uno o varios paquetes ZIP. Solo se piden
    CFDI vigentes: los cancelados no deben entrar al sistema.
    """

    class Tipo(models.TextChoices):
        EMITIDOS = 'emitidos', 'Emitidos (ventas, notas, anticipos, REP)'
        RECIBIDOS = 'recibidos', 'Recibidos (compras y gastos)'

    class TipoSolicitud(models.TextChoices):
        CFDI = 'CFDI', 'CFDI (XML)'
        METADATA = 'Metadata', 'Metadatos (sin XML, incluye cancelados)'

    class TipoComprobante(models.TextChoices):
        INGRESO = 'I', 'Ingreso (facturas)'
        EGRESO = 'E', 'Egreso (notas de crédito)'
        PAGO = 'P', 'Pago (REP)'
        NOMINA = 'N', 'Nómina'
        TRASLADO = 'T', 'Traslado'

    class EstadoComprobante(models.TextChoices):
        VIGENTE = 'Vigente', 'Solo vigentes'
        CANCELADO = 'Cancelado', 'Solo cancelados'
        TODOS = 'Todos', 'Vigentes y cancelados'

    class Estado(models.TextChoices):
        ENVIANDO = 'enviando', 'Enviando al SAT'
        ACEPTADA = 'aceptada', 'Aceptada por el SAT'
        EN_PROCESO = 'en_proceso', 'En proceso'
        TERMINADA = 'terminada', 'Terminada'
        DESCARGADA = 'descargada', 'Paquetes descargados'
        SIN_DATOS = 'sin_datos', 'Sin CFDI en el periodo'
        RECHAZADA = 'rechazada', 'Rechazada'
        ERROR = 'error', 'Error'
        VENCIDA = 'vencida', 'Vencida'

    ESTADOS_ABIERTOS = (Estado.ACEPTADA, Estado.EN_PROCESO, Estado.TERMINADA)
    ESTADOS_EN_CURSO = (Estado.ENVIANDO,) + ESTADOS_ABIERTOS

    tipo = models.CharField(max_length=10, choices=Tipo.choices, default=Tipo.EMITIDOS)
    fecha_inicio = models.DateField()
    fecha_fin = models.DateField()
    rfc_solicitante = models.CharField(max_length=13, blank=True)
    rfc_contraparte = models.CharField(
        max_length=13, blank=True,
        help_text='Opcional: solo CFDI con este RFC (receptor en emitidos, emisor en recibidos).',
    )
    tipo_solicitud = models.CharField(
        max_length=10, choices=TipoSolicitud.choices, default=TipoSolicitud.CFDI,
    )
    tipo_comprobante = models.CharField(
        max_length=1, choices=TipoComprobante.choices, blank=True,
        help_text='Opcional: solo este tipo de comprobante.',
    )
    estado_comprobante = models.CharField(
        max_length=10, choices=EstadoComprobante.choices, default=EstadoComprobante.VIGENTE,
    )
    complemento = models.CharField(
        max_length=40, blank=True, help_text='Opcional: solo CFDI con este complemento (p. ej. pagos20).',
    )
    uuid_buscado = models.CharField(
        max_length=36, blank=True, help_text='Descarga de un solo CFDI por su folio fiscal.',
    )
    id_solicitud = models.CharField(max_length=64, unique=True, null=True, blank=True)
    estado = models.CharField(max_length=12, choices=Estado.choices, default=Estado.ACEPTADA)
    cfdis_indexados = models.PositiveIntegerField(default=0)
    codigo_estatus = models.CharField(max_length=10, blank=True)
    mensaje = models.TextField(blank=True)
    numero_cfdis = models.PositiveIntegerField(default=0)
    ultima_verificacion = models.DateTimeField(null=True, blank=True)
    creado_por = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='solicitudes_descarga_sat',
    )
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    def __str__(self):
        if self.uuid_buscado:
            return f'UUID {self.uuid_buscado[:8]}…'
        return (
            f'{self.get_tipo_display().split(" (")[0]} '
            f'{self.fecha_inicio:%d/%m/%Y}–{self.fecha_fin:%d/%m/%Y}'
        )

    @property
    def abierta(self):
        return self.estado in self.ESTADOS_ABIERTOS

    @property
    def en_curso(self):
        return self.estado in self.ESTADOS_EN_CURSO

    @property
    def es_metadata(self):
        return self.tipo_solicitud == self.TipoSolicitud.METADATA

    class Meta:
        verbose_name = 'Descarga SAT'
        verbose_name_plural = 'Centro SAT'
        ordering = ['-creado_en']
        indexes = [models.Index(fields=['estado', 'tipo'])]


class PaqueteDescargaSAT(models.Model):
    """Paquete ZIP con XML entregado por el SAT para una solicitud."""

    solicitud = models.ForeignKey(
        SolicitudDescargaSAT, on_delete=models.CASCADE, related_name='paquetes',
    )
    id_paquete = models.CharField(max_length=80, unique=True)
    archivo = models.FileField(upload_to='sat/paquetes/%Y/%m/', blank=True)
    numero_xml = models.PositiveIntegerField(default=0)
    descargado_en = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.id_paquete

    @property
    def descargado(self):
        return bool(self.archivo)

    class Meta:
        verbose_name = 'Paquete SAT'
        verbose_name_plural = 'Paquetes SAT'
        ordering = ['id']


class CFDIDescargadoSAT(models.Model):
    """Índice de los CFDI que trajo la Descarga Masiva, para buscarlos sin abrir los ZIP.

    Un mismo UUID puede llegar en varias solicitudes; se conserva una sola fila
    apuntando al paquete más reciente. Los de metadatos no tienen XML.
    """

    paquete = models.ForeignKey(PaqueteDescargaSAT, on_delete=models.CASCADE, related_name='cfdis')
    uuid = models.CharField(max_length=36, unique=True)
    archivo = models.CharField(max_length=120, blank=True, help_text='Nombre del XML dentro del ZIP.')
    tipo_descarga = models.CharField(max_length=10, choices=SolicitudDescargaSAT.Tipo.choices)
    tipo_comprobante = models.CharField(max_length=1, blank=True)
    subtipo = models.CharField(max_length=24, blank=True)
    fecha_emision = models.DateTimeField(null=True, blank=True)
    serie = models.CharField(max_length=25, blank=True)
    folio = models.CharField(max_length=40, blank=True)
    emisor_rfc = models.CharField(max_length=13, blank=True)
    emisor_nombre = models.CharField(max_length=254, blank=True)
    receptor_rfc = models.CharField(max_length=13, blank=True)
    receptor_nombre = models.CharField(max_length=254, blank=True)
    receptor_id_trib = models.CharField(
        max_length=40, blank=True,
        help_text='NumRegIdTrib del receptor: identifica al cliente extranjero (RFC XEXX010101000).',
    )
    total = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    moneda = models.CharField(max_length=3, blank=True)
    metodo_pago = models.CharField(max_length=3, blank=True)
    tipo_relacion = models.CharField(max_length=2, blank=True)
    conceptos = models.TextField(blank=True, help_text='Descripciones de los conceptos.')
    claves_prodserv = models.CharField(max_length=500, blank=True)
    estatus = models.CharField(max_length=10, default='Vigente')
    fecha_cancelacion = models.DateTimeField(null=True, blank=True)
    detalle = models.JSONField(
        default=dict, blank=True,
        help_text=(
            'CFDI relacionados y, en los REP, lo pagado por factura (ImpPagado, '
            'saldo insoluto, moneda y FechaPago), con el formato de '
            'DocumentoCFDI.detalle_complemento.'
        ),
    )

    class Meta:
        verbose_name = 'CFDI descargado del SAT'
        verbose_name_plural = 'CFDI descargados del SAT'
        ordering = ['-fecha_emision']
        indexes = [
            models.Index(fields=['tipo_descarga', 'fecha_emision']),
            models.Index(fields=['receptor_rfc']),
            models.Index(fields=['emisor_rfc']),
        ]

    def __str__(self):
        return f'{self.serie}{self.folio or self.uuid[:8]}'

    @property
    def contraparte_nombre(self):
        return self.receptor_nombre if self.tipo_descarga == SolicitudDescargaSAT.Tipo.EMITIDOS else self.emisor_nombre

    @property
    def contraparte_rfc(self):
        return self.receptor_rfc if self.tipo_descarga == SolicitudDescargaSAT.Tipo.EMITIDOS else self.emisor_rfc


class EjecucionCuadreSAT(models.Model):
    """Una corrida del cuadre automático de la conciliación contra el SAT.

    Primero se **simula** (todo dentro de una transacción que se revierte) y,
    si el resultado convence, se **aplica** con los mismos parámetros. Queda
    como bitácora: qué se importó, qué quedó en revisión y por qué.
    """

    class Modo(models.TextChoices):
        SIMULAR = 'simular', 'Simulación'
        APLICAR = 'aplicar', 'Aplicación'

    class Estado(models.TextChoices):
        PENDIENTE = 'pendiente', 'En cola'
        EN_PROCESO = 'en_proceso', 'En proceso'
        TERMINADA = 'terminada', 'Terminada'
        ERROR = 'error', 'Error'

    modo = models.CharField(max_length=8, choices=Modo.choices, default=Modo.SIMULAR)
    estado = models.CharField(max_length=10, choices=Estado.choices, default=Estado.PENDIENTE)
    fecha_inicio = models.DateField(null=True, blank=True)
    fecha_fin = models.DateField(null=True, blank=True)
    parametros = models.JSONField(
        default=dict, blank=True,
        help_text='Clientes, valores por cliente (sucursal, cuentas, producto) y ajustes por UUID.',
    )
    resultado = models.JSONField(default=dict, blank=True)
    total = models.PositiveIntegerField(default=0)
    procesados = models.PositiveIntegerField(default=0)
    mensaje = models.TextField(blank=True)
    origen = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True, related_name='aplicaciones',
        help_text='Simulación de la que salió esta aplicación.',
    )
    creado_por = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='cuadres_sat',
    )
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)
    terminado_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Cuadre contra el SAT'
        verbose_name_plural = 'Cuadres contra el SAT'
        ordering = ['-creado_en']

    def __str__(self):
        return f'{self.get_modo_display()} #{self.pk}'

    @property
    def en_curso(self):
        return self.estado in (self.Estado.PENDIENTE, self.Estado.EN_PROCESO)
