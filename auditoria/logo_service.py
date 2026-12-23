"""Prepara el logo de la empresa para la placa redonda de la barra lateral.

Pasos (solo Pillow, sin servicios externos):
1. Quita el fondo liso: rellena desde las esquinas los píxeles parecidos al
   color de la esquina y los vuelve transparentes. Solo actúa si la esquina
   es opaca (un PNG ya transparente se deja como está).
2. Recorta el margen vacío alrededor del dibujo.
3. Centra el resultado en un lienzo cuadrado transparente, con el dibujo
   dentro del círculo inscrito, para que la placa redonda no lo corte.
"""
from io import BytesIO

from PIL import Image, ImageChops, ImageDraw, ImageOps

TAMANO_SALIDA = 256          # px del PNG cuadrado resultante
OCUPACION_CIRCULO = 0.92     # lado mayor del dibujo / diámetro de la placa
TOLERANCIA_FONDO = 48        # distancia de color aceptada como "fondo"
ALFA_VISIBLE = 12            # alfa mínimo que cuenta como dibujo al recortar
_RELLENO = (255, 0, 254)     # color marcador del relleno (improbable en un logo)


def _quitar_fondo(img: Image.Image) -> Image.Image:
    rgb = img.convert('RGB')
    marcado = rgb.copy()
    ancho, alto = rgb.size
    esquinas = [(0, 0), (ancho - 1, 0), (0, alto - 1), (ancho - 1, alto - 1)]
    alfa = img.getchannel('A')
    rellenado = False
    for xy in esquinas:
        if alfa.getpixel(xy) < 250:
            continue  # esquina ya transparente: no hay fondo que quitar ahí
        if marcado.getpixel(xy) == _RELLENO:
            continue  # ya cubierta por el relleno de otra esquina
        ImageDraw.floodfill(marcado, xy, _RELLENO, thresh=TOLERANCIA_FONDO)
        rellenado = True
    if not rellenado:
        return img

    # Píxeles que cambiaron al color marcador = fondo.
    diferencia = ImageChops.difference(marcado, rgb).convert('L')
    es_fondo = diferencia.point(lambda v: 255 if v else 0)
    es_marcador = Image.new('RGB', rgb.size, _RELLENO)
    exacto = ImageChops.difference(marcado, es_marcador).convert('L').point(
        lambda v: 255 if v == 0 else 0
    )
    fondo = ImageChops.multiply(es_fondo, exacto)
    nuevo_alfa = ImageChops.subtract(alfa, fondo)
    resultado = img.copy()
    resultado.putalpha(nuevo_alfa)
    return resultado


def preparar_logo_redondo(origen, quitar_fondo: bool = True) -> bytes:
    """Devuelve el PNG cuadrado listo para la placa redonda.

    ``origen`` es cualquier objeto que Pillow pueda abrir (archivo o ruta).
    Lanza ``PIL.UnidentifiedImageError`` si no es una imagen.
    """
    with Image.open(origen) as abierta:
        img = ImageOps.exif_transpose(abierta).convert('RGBA')

    if quitar_fondo:
        img = _quitar_fondo(img)

    caja = img.getchannel('A').point(lambda v: 255 if v >= ALFA_VISIBLE else 0).getbbox()
    if caja:
        img = img.crop(caja)

    lado_dibujo = round(TAMANO_SALIDA * OCUPACION_CIRCULO)
    escala = lado_dibujo / max(img.size)  # también agranda logos pequeños
    img = img.resize(
        (max(1, round(img.width * escala)), max(1, round(img.height * escala))),
        Image.LANCZOS,
    )
    lienzo = Image.new('RGBA', (TAMANO_SALIDA, TAMANO_SALIDA), (0, 0, 0, 0))
    lienzo.paste(img, ((TAMANO_SALIDA - img.width) // 2, (TAMANO_SALIDA - img.height) // 2), img)

    salida = BytesIO()
    lienzo.save(salida, format='PNG', optimize=True)
    return salida.getvalue()
