---
version: 1
slug: "templates-admin-ventas-centro-sat-html"
primary_target: "templates/admin/ventas/centro_sat.html"
related_targets: []
---

# Centro SAT — superficie Operate

Alcance: página única del admin (Ventas › Centro SAT) que reemplaza la lista vacía de "Descargas SAT".
Usuarios: contadores y administración. Tarea: pedir CFDI al SAT (emitidos/recibidos, CFDI o metadatos, por periodo, contraparte, tipo, complemento o UUID), seguir el avance sin quedarse esperando, explorar lo descargado con filtros locales (cliente/proveedor, producto, falta en sistema, tipo, monto, moneda), validar el estado de un CFDI y revisar RFC en la Lista 69-B.
Restricciones: solo vigentes entran al sistema; los cancelados solo se ven en metadatos. El SAT filtra por RFC, no por nombre: los clientes extranjeros comparten XEXX010101000, así que cliente y producto se filtran localmente. Trabajo en segundo plano con hilo del servidor; indicador global en todo el admin.

## Direction contract

THESIS: Una mesa de servicios del SAT en pestañas donde cada solicitud es una línea con estaciones que avanza sola mientras el contador hace otra cosa; rechaza el formulario de admin con una lista vacía debajo.
OWN-WORLD: Paleta de la casa (charcoal-blue #2f4550 en encabezados y acciones, blue-slate para lo secundario, light-blue para estaciones cumplidas y foco, ghost-white de fondo, terracota para rechazos, ocre para avisos), Inter con cifras tabulares, JetBrains Mono para UUID y RFC, tarjetas con la franja superior de 3px de conciliación, tablas con encabezado charcoal.
STORY: El contador ve de un vistazo que la e.firma está lista y qué hay en curso, arma la búsqueda con atajos de periodo y cliente, la envía y sigue trabajando; un aviso global le dice cuándo terminó. Luego filtra lo descargado por cliente o producto, ve qué falta en el sistema y lo manda a importar.
FIRST VIEWPORT: Encabezado de página con título, estado de e.firma (RFC) y contador de solicitudes en curso; debajo pestañas Descargar · Explorar CFDI · Validar estado · Lista 69-B con conteos; en Descargar, columna izquierda (5/12) con el formulario: segmentos Emitidos/Recibidos y CFDI/Metadatos, atajos de periodo (este mes, mes anterior, trimestre, año), fechas, contraparte con buscador de clientes, tipo de comprobante, complemento, UUID opcional y botón primario Solicitar al SAT; columna derecha (7/12) con la cola en vivo: cada solicitud una fila con su línea de estaciones, tiempo transcurrido y acción.
FORM: Mesa de servicios en pestañas, posición 3 de 7 en la lista ordenada, seed d45d1085. Movimiento distintivo: la línea de estaciones (Enviada, En el SAT, Lista, Descargada, Indexada) con la estación actual pulsando; los estados finales se sellan sobre la fila.
FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

## Guía y retoques (2026-12-11)

- Guía con driver.js (`static/js/centro-sat-tour.js`): 13 pasos por las cuatro pestañas; cada paso abre su pestaña al resaltarse y al cerrar se vuelve a la original. Botón «Ver la guía» en el encabezado (mismo chip que «descargas en curso»).
- Popover `csat-tour-popover` con la paleta de la casa en claro y oscuro (franja superior charcoal / light-blue, botones del sistema).
- Sistema homogéneo: un solo anillo de foco (`--csat-focus`: blue-slate en claro, light-blue en oscuro; el light-blue sobre blanco no llegaba a 3:1), una sola pulsación (translateY 1px), radios de la escala de tokens (sm/md/lg), acciones de la boleta con la forma del botón pequeño.
- Pantallas táctiles (`pointer: coarse`): controles de 44px. `.csat [hidden]` siempre oculta, aunque la clase declare display.
