"""Generación de la orden de reparación en PDF (A4).

La geometría (en puntos) es la misma que la de la hoja impresa:
templates/reparaciones/orden_hoja.html + static/orden.css. Así el PDF que se
envía por correo es igual que el que se imprime desde la ficha.
"""

import io
import json
from datetime import datetime
from pathlib import Path

from flask import current_app
from fpdf import FPDF

from .empresa import empresa_actual, ruta_logo
from .qr_util import qr_png_bytes, url_qr_ficha

A4_W = 595.28
A4_H = 841.89

VERDE = (34, 152, 11)          # #22980b
VERDE_SUAVE = (139, 175, 134)  # #8baf86
TINTA = (17, 24, 39)           # #111827
GRIS = (85, 85, 85)            # #555555
GRIS_LINEA = (203, 213, 225)   # #cbd5e1
ROJO = (220, 38, 38)           # #dc2626

LINEA = 15.36                 # interlineado de la hoja
OFF_CUERPO = 11.351           # línea base - borde superior (texto normal)
OFF_TITULO = 19.825          # línea base - borde superior (títulos)

_FUENTES = Path(__file__).resolve().parent / "static" / "fonts"

# Mismos cortes de línea que la hoja impresa (orden_hoja.html).
CONDICIONES = (
    ("·En signar aquest document, el client autoritza la {marca} a dur a terme tasques de diagnòstic,", False, False),
    ("manteniment i reparació, incloent-hi la col·laboració amb tercers especialitzats. S’emetrà un pressupost", False, False),
    ("amb una validesa d’una setmana; si s’accepta, la reparació es durà a terme en un termini estimat de 24–", False, False),
    ("72 hores. Si no s’accepta o el dispositiu no és reparable, s’aplicarà una taxa de gestió de 14,95 € (IVA inclòs)", False, False),
    (".", False, False),
    ("El client declara que ha fet còpia de seguretat i accepta que les reparacions poden comportar pèrdua de", False, True),
    ("dades. Les reparacions tenen 12 mesos de garantia, excepte bateries i consumibles. Si durant el procés", False, False),
    ("apareixen incidències addicionals que incrementin el cost, s’informarà prèviament al client per a la seva", False, False),
    ("aprovació.Els terminals no recollits en 3 mesos podran ser reciclats o passar a ser propietat de la {marca}.", False, False),
    ("Si el client decideix retirar el dispositiu abans de finalitzar el procés, haurà d’avisar amb 24 hores", False, False),
    ("d’antelació.", False, False),
    ("El tractament de dades personals es realitza segons el RGPD/LOPDGDD.", False, False),
)


def _condiciones(marca: str):
    """Condiciones con el nombre configurable de la empresa."""
    return tuple(
        (texto.replace("{marca}", marca), fin, salto)
        for texto, fin, salto in CONDICIONES
    )


class OrdenPDF(FPDF):
    """PDF A4 en puntos con la tipografía de la hoja impresa."""

    def __init__(self):
        super().__init__(orientation="P", unit="pt", format="A4")
        self.set_auto_page_break(False)
        self.set_margins(0, 0, 0)
        self.add_font("Montserrat", "", str(_FUENTES / "Montserrat-Regular.ttf"))
        self.add_font("Montserrat", "B", str(_FUENTES / "Montserrat-Bold.ttf"))
        # Medium se registra en el hueco de itálica: fpdf2 solo admite B/I.
        self.add_font("Montserrat", "I", str(_FUENTES / "Montserrat-Medium.ttf"))

    def texto(self, x: float, linea_base: float, texto: str, *, derecha: float | None = None):
        """Texto en una línea base; con `derecha` se alinea a ese borde."""
        if derecha is not None:
            x = derecha - self.get_string_width(texto)
        self.text(x, linea_base, texto)


def _money(valor) -> str:
    if valor is None:
        return "Pendent"
    try:
        numero = f"{float(valor):,.2f}"
    except (TypeError, ValueError):
        return "Pendent"
    entero, decimales = numero.split(".")
    return f"{entero.replace(',', '.')},{decimales} €"


def _fecha(valor) -> str:
    if not isinstance(valor, datetime):
        return "-"
    try:
        return valor.strftime("%d/%m/%Y")
    except Exception:  # pragma: no cover
        return "-"


def _danos(disp) -> list[dict]:
    if disp is None or not getattr(disp, "danos", None):
        return []
    try:
        datos = json.loads(disp.danos)
    except (TypeError, ValueError):
        return []
    if not isinstance(datos, list):
        return []
    return [
        d for d in datos
        if isinstance(d, dict) and d.get("lado") in ("front", "back")
        and isinstance(d.get("x"), (int, float)) and isinstance(d.get("y"), (int, float))
    ]


def _envolver(pdf: FPDF, texto: str, ancho: float, max_lineas: int) -> list[str]:
    """Parte el texto en líneas que caben en `ancho` (como máximo `max_lineas`)."""
    lineas: list[str] = []
    for parrafo in (texto or "").splitlines() or [""]:
        palabras = parrafo.split()
        actual = ""
        for palabra in palabras:
            prueba = f"{actual} {palabra}".strip()
            if pdf.get_string_width(prueba) <= ancho or not actual:
                actual = prueba
            else:
                lineas.append(actual)
                actual = palabra
            if len(lineas) >= max_lineas:
                return lineas[:max_lineas]
        lineas.append(actual)
        if len(lineas) >= max_lineas:
            return lineas[:max_lineas]
    return lineas[:max_lineas]


def _movil(pdf: FPDF, x: float, y: float, lado: str) -> None:
    """Contorno del móvil (54 x 70 pt) para marcar daños."""
    pdf.set_draw_color(*TINTA)
    pdf.set_line_width(0.8)
    try:
        pdf.rect(x, y, 54, 70, style="D", round_corners=True, corner_radius=7)
    except TypeError:  # fpdf2 antiguo sin esquinas redondeadas
        pdf.rect(x, y, 54, 70, style="D")
    pdf.set_draw_color(*GRIS_LINEA)
    pdf.set_line_width(0.5)
    pdf.rect(x + 4.5, y + 7, 45, 56, style="D")
    pdf.set_draw_color(*TINTA)
    pdf.set_line_width(0.9)
    pdf.line(x + 22, y + 4, x + 32, y + 4)
    if lado == "back":
        pdf.set_line_width(0.6)
        pdf.circle(x + 14, y + 14, 5.5, style="D")
        pdf.circle(x + 14, y + 14, 1.8, style="D")
        pdf.circle(x + 24.5, y + 14, 1.1, style="D")
    pdf.set_font("Montserrat", "", 6)
    pdf.set_text_color(*VERDE_SUAVE)
    etiqueta = lado
    pdf.texto(x + (54 - pdf.get_string_width(etiqueta)) / 2, y + 70 - 7 + 4.5, etiqueta)


def _marcas(pdf: FPDF, disp, origen_x: float, origen_y: float) -> None:
    """X rojas en los daños marcados (coordenadas normalizadas 0..1)."""
    pdf.set_draw_color(*ROJO)
    pdf.set_line_width(1.1)
    for d in _danos(disp):
        x = origen_x + (54 + 22 if d["lado"] == "back" else 0) + float(d["x"]) * 54
        y = origen_y + float(d["y"]) * 70
        pdf.line(x - 3.5, y - 3.5, x + 3.5, y + 3.5)
        pdf.line(x - 3.5, y + 3.5, x + 3.5, y - 3.5)


def generar_orden_pdf(rep) -> bytes:
    """Devuelve el PDF (A4) de la orden, igual que la hoja impresa."""
    pdf = OrdenPDF()
    pdf.add_page()

    disp = rep.dispositivo
    cliente = rep.cliente
    modelo = ""
    if disp:
        modelo = f"{disp.marca} {disp.nombre}".strip() if disp.marca else (disp.nombre or "")
    modelo = modelo or "-"

    # ------------------------------------------------------------- cabecera
    emp = empresa_actual()
    logo = ruta_logo()
    if logo:
        pdf.image(str(logo), x=26.24, y=25.79, w=61.44, h=61.44)

    # QR de la ficha, justo al lado del logo y del mismo tamaño
    # (solo si ORDEN_QR_ACTIVO=true en .env).
    if current_app.config.get("ORDEN_QR_ACTIVO", False):
        pdf.image(
            io.BytesIO(qr_png_bytes(url_qr_ficha(rep))),
            x=97.68, y=25.79, w=61.44, h=61.44,
        )

    empresa_lineas = (
        emp["nombre"],
        emp["direccion"],
        emp["ciudad"],
        emp["provincia"],
        f"NIF: {emp['nif']}",
    )
    marca_lineas = (f"{emp['marca']}.", emp["lema"])
    pdf.set_text_color(*TINTA)
    y = 36.67
    for indice, linea in enumerate(empresa_lineas):
        pdf.set_font("Montserrat", "B" if indice == 0 else "", 10.24)
        pdf.texto(0, y, linea, derecha=A4_W - 27.15)
        y += LINEA

    pdf.set_text_color(*VERDE)
    pdf.set_font("Montserrat", "B", 10.24)
    y = 103.23
    for linea in marca_lineas:
        pdf.texto(26.24, y, linea)
        y += LINEA

    # --------------------------------------------------------------- título
    pdf.set_text_color(*VERDE)
    pdf.set_font("Montserrat", "I", 20.48)
    pdf.texto(26.24, 166.40, f"Orden -   Ordre de reparació -N{rep.id:05d}")

    # ---------------------------------------------------------------- datos
    def bloque_datos(lineas, x):
        yy = 190.08
        for etiqueta, valor in lineas:
            pdf.set_font("Montserrat", "B", 10.24)
            pdf.set_text_color(*VERDE_SUAVE)
            pdf.texto(x, yy, etiqueta)
            ancho = pdf.get_string_width(etiqueta) + 3
            pdf.set_font("Montserrat", "", 10.24)
            pdf.set_text_color(*TINTA)
            pdf.texto(x + ancho, yy, valor or "-")
            yy += LINEA

    izq = [
        ("Model:", modelo),
        ("Imei:", (disp.imei if disp else "") or ""),
        ("Color:", (disp.color if disp else "") or ""),
        ("Estado:", (disp.estado_estetico if disp else "") or ""),
        ("Falla:", (disp.falla if disp else "") or ""),
        ("Preu:", _money(rep.precio)),
    ]
    if rep.ajuste:
        izq.append(("Ajust:", _money(rep.ajuste)))
        izq.append(("Total:", _money(rep.importe_total)))
    der = [
        ("Nom del client:", (cliente.nombre if cliente else "") or ""),
        ("DNI / NIF:", (cliente.dni if cliente else "") or ""),
        ("Contacte:", (cliente.telefono if cliente else "") or ""),
        ("Correu:", (cliente.correo if cliente else "") or ""),
    ]
    bloque_datos(izq, 26.24)
    bloque_datos(der, 297.60)

    # CODI / PIN + patrón 3x3
    pdf.set_font("Montserrat", "B", 10.24)
    pdf.set_text_color(*TINTA)
    pdf.texto(297.60, 277.12, "CODI / PIN:")
    pdf.set_fill_color(0, 0, 0)
    pdf.rect(297.50, 296.78, 89.73, 0.8, style="F")

    gx, gy, gw, gh = 432.81, 266.50, 46.55, 70.0
    cw, ch = gw / 3, gh / 3
    for fila in range(3):
        for col in range(3):
            if fila != 1:
                pdf.set_fill_color(243, 247, 243)
                pdf.rect(gx + col * cw, gy + fila * ch, cw, ch, style="F")
            cx = gx + col * cw + cw / 2
            cy = gy + fila * ch + ch / 2
            pdf.set_fill_color(*TINTA)
            pdf.circle(cx, cy, 0.96, style="F")
    pdf.set_draw_color(217, 229, 217)
    pdf.set_line_width(0.5)
    for col in (1, 2):
        pdf.line(gx + col * cw, gy, gx + col * cw, gy + gh)
    pdf.line(gx, gy + ch, gx + gw, gy + ch)
    pdf.set_draw_color(*VERDE_SUAVE)
    pdf.set_line_width(1)
    pdf.line(gx, 266.26, gx + gw, 266.26)
    pdf.line(gx, 336.26, gx + gw, 336.26)

    # ------------------------------------------------------------- móviles
    _movil(pdf, 26.24, 274, "front")
    _movil(pdf, 102.24, 274, "back")
    _marcas(pdf, disp, 26.24, 274)

    # ------------------------------------------------------------ síntomas
    pdf.set_text_color(*VERDE)
    pdf.set_font("Montserrat", "I", 20.48)
    pdf.texto(26.24, 366.08, "Simptomes")

    pdf.set_fill_color(*TINTA)
    pdf.rect(26.39, 370.92, 541.74, 1.29, style="F")

    pdf.set_text_color(*TINTA)
    pdf.set_font("Montserrat", "", 10.24)
    y = 393.60
    for linea in _envolver(pdf, rep.descripcion or "", 541.74, 3):
        pdf.texto(26.24, y, linea)
        y += LINEA

    pdf.set_fill_color(*TINTA)
    pdf.rect(26.39, 432.33, 541.74, 1.29, style="F")

    # --------------------------------------------------------- condiciones
    pdf.set_text_color(*GRIS)
    pdf.set_font("Montserrat", "", 10.24)
    y = 455.04
    for texto, _fin, salto in _condiciones(emp["marca"]):
        if salto:
            y += 9.6
        pdf.texto(26.24, y, texto)
        y += LINEA

    # Agente que atendió al cliente, justo debajo de las condiciones y con
    # la misma letra (igual que en orden_hoja.html).
    if getattr(rep, "agente_nombre", None):
        pdf.texto(26.24, y, f"Has sigut ates per {rep.agente_nombre}")
        y += LINEA

    # -------------------------------------------------------------- firmas
    pdf.set_draw_color(0, 0, 0)
    pdf.set_line_width(0.8)
    pdf.line(26.39, 684.97, 26.39 + 243.28, 684.97)
    pdf.line(297.50, 684.97, 297.50 + 243.28, 684.97)
    pdf.set_text_color(*GRIS)
    pdf.set_font("Montserrat", "I", 10.24)
    pdf.texto(26.24, 705.28, f"Firma entrada ({_fecha(rep.created_at)})")
    pdf.texto(297.60, 705.28, "Firma salida")

    return bytes(pdf.output())
