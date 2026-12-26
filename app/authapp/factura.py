"""Generación de la factura en PDF (A4).

Se usa para imprimir la factura sin los encabezados y pies que el navegador
añade (número de página, URL, fecha...) y para adjuntarla al correo.
"""

from fpdf import FPDF

from .empresa import empresa_actual, ruta_logo


def _logo() -> str | None:
    candidato = ruta_logo()
    return str(candidato) if candidato else None


def _eur(valor) -> str:
    """Formato español: 1.234,56 EUR (el € no cabe en los tipos de letra base)."""
    try:
        numero = f"{float(valor):,.2f}"
    except (TypeError, ValueError):
        return "0,00 EUR"
    entero, decimales = numero.split(".")
    entero = entero.replace(",", ".")
    return f"{entero},{decimales} EUR"


def _split_lines(pdf, w, line_h, text):
    """Divide texto en líneas que caben en el ancho dado (fpdf2)."""
    try:
        return pdf.multi_cell(w, line_h, text, split_only=True) or [""]
    except TypeError:
        try:
            return pdf.multi_cell(w, line_h, text, dry_run=True, output="LINES") or [""]
        except TypeError:
            # Fallback aproximado si la versión no soporta split.
            if pdf.get_string_width(text) <= w:
                return [text]
            palabras = text.split(" ")
            lineas, actual = [], ""
            for palabra in palabras:
                prueba = (actual + " " + palabra).strip()
                if actual and pdf.get_string_width(prueba) > w:
                    lineas.append(actual)
                    actual = palabra
                else:
                    actual = prueba
            lineas.append(actual)
            return lineas or [text]


def _draw_linea_row(pdf, anchos, desc, valores, line_h=5.0, min_h=6.0):
    """Dibuja una fila de la tabla de líneas con salto de línea en la descripción.

    La altura de la fila se adapta al texto de la descripción para que, si hay
    varios productos, las filas no se solapen entre sí.
    """
    x0 = pdf.l_margin
    y0 = pdf.get_y()
    lineas = _split_lines(pdf, anchos[0], line_h, desc)
    row_h = max(min_h, len(lineas) * line_h)

    # Salto de página si la fila no cabe: añade página y repite cabecera.
    if y0 + row_h > pdf.page_break_trigger:
        pdf.add_page()
        _draw_lineas_header(pdf, anchos)
        y0 = pdf.get_y()

    # Descripción (puede ocupar varias líneas)
    pdf.set_xy(x0, y0)
    pdf.multi_cell(anchos[0], line_h, desc, border=0)

    # Resto de columnas, con la misma altura de fila (alineadas arriba)
    x = x0 + anchos[0]
    for valor, ancho in zip(valores, anchos[1:]):
        pdf.set_xy(x, y0)
        pdf.cell(ancho, row_h, valor, border=0, align="R")
        x += ancho

    # Separador inferior de la fila
    pdf.set_draw_color(226, 232, 240)
    pdf.set_line_width(0.2)
    pdf.line(x0, y0 + row_h, x0 + sum(anchos), y0 + row_h)
    pdf.set_xy(x0, y0 + row_h)


def _draw_lineas_header(pdf, anchos):
    """Cabecera de la tabla de líneas (se repite si hay salto de página)."""
    pdf.set_fill_color(241, 245, 249)
    pdf.set_draw_color(226, 232, 240)
    pdf.set_line_width(0.2)
    pdf.set_font("Helvetica", "B", 8)
    pdf.set_text_color(71, 85, 105)
    cabeceras = ["Descripcion", "Cantidad", "Precio unit.", "IVA", "Importe"]
    for ancho, texto in zip(anchos, cabeceras):
        pdf.cell(ancho, 7, texto, border=1, fill=True,
                 align="L" if texto == "Descripcion" else "R")
    pdf.ln()
    pdf.set_font("Helvetica", "", 8.5)
    pdf.set_text_color(15, 23, 42)


def generar_pdf(
    ticket,
    numero: str,
    base,
    es_rectificativa: bool = False,
    ticket_rectificado=None,
    numero_rectificada: str = "",
) -> bytes:
    """Devuelve el PDF de la factura en memoria."""
    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_margins(15, 15, 15)
    pdf.add_page()

    # ---------------------------------------------------------- cabecera
    emp = empresa_actual()
    logo = _logo()
    if logo:
        pdf.image(logo, x=15, y=14, w=26, h=26)
    pdf.set_xy(48, 14)
    pdf.set_font("Helvetica", "B", 13)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(0, 6, emp["marca"], new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(48)  # margen respecto al logo (que ocupa hasta x=41)
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(71, 85, 105)
    pdf.cell(0, 5, emp["lema"], new_x="LMARGIN", new_y="NEXT")

    pdf.set_xy(120, 14)
    pdf.set_font("Helvetica", "B", 8.5)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(75, 5, emp["nombre"], align="R")
    y_empresa = 19.5
    pdf.set_font("Helvetica", "", 8)
    pdf.set_text_color(51, 65, 85)
    for linea in (
        f"NIF: {emp['nif']}",
        emp["direccion"],
        emp["ciudad"],
        emp["provincia"],
    ):
        pdf.set_xy(120, y_empresa)
        pdf.cell(75, 4.5, linea, align="R")
        y_empresa += 4.5

    pdf.set_draw_color(15, 23, 42)
    pdf.set_line_width(0.5)
    pdf.line(15, 44, 195, 44)

    # ------------------------------------------------------------ título
    titulo = "FACTURA RECTIFICATIVA" if es_rectificativa else "FACTURA"
    pdf.set_xy(15, 50)
    pdf.set_font("Helvetica", "B", 16)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(0, 8, titulo, new_x="LMARGIN", new_y="NEXT")
    pdf.set_xy(130, 50)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(65, 8, numero, align="R")

    # ------------------------------------------------------ cliente/meta
    pdf.set_xy(15, 66)
    pdf.set_font("Helvetica", "B", 8)
    pdf.set_text_color(100, 116, 139)
    pdf.cell(0, 5, "FACTURA A", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "B", 11)
    pdf.set_text_color(15, 23, 42)
    cliente = ticket.cliente
    pdf.cell(0, 6, cliente.nombre if cliente else "Sin cliente",
             new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(51, 65, 85)
    if cliente and cliente.dni:
        pdf.cell(0, 5, f"NIF/DNI: {cliente.dni}", new_x="LMARGIN", new_y="NEXT")
    if cliente and cliente.direccion:
        pdf.cell(0, 5, cliente.direccion, new_x="LMARGIN", new_y="NEXT")

    meta = [
        ("Fecha de factura", _fecha(ticket.cobrado_at or ticket.created_at)),
        ("Fecha de vencimiento", _fecha(ticket.cobrado_at or ticket.created_at)),
        ("Referencia", f"Ticket {ticket.numero}"),
        ("Estado", "Anulada" if ticket.estado == "anulado" else "Cobrada"),
    ]
    if es_rectificativa:
        ref = numero_rectificada or (f"Ticket #{ticket_rectificado.id:05d}" if ticket_rectificado else "")
        if ticket_rectificado:
            ref_fecha = _fecha(ticket_rectificado.cobrado_at or ticket_rectificado.created_at)
            ref = f"{ref} ({ref_fecha})" if ref_fecha != "-" else ref
        meta.insert(3, ("Rectifica a", ref or "—"))
        causa = ticket.causa_rectificativa or ticket.motivo_rectificativa
        if ticket.tipo_rectificativa or causa:
            txt = f"{ticket.tipo_rectificativa or 'I'}"
            if causa:
                txt += f" - {causa[:50]}"
            meta.insert(4, ("Tipo/Causa", txt))
    pdf.set_xy(105, 66)
    y_meta = 66.0
    for etiqueta, valor in meta:
        pdf.set_xy(105, y_meta)
        pdf.set_font("Helvetica", "", 8)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(32, 5, etiqueta, align="R")
        pdf.set_xy(140, y_meta)
        pdf.set_font("Helvetica", "B", 8)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(55, 5, valor)
        y_meta += 5

    # ------------------------------------------------------------ líneas
    pdf.set_y(98)
    # Suma 180 mm = ancho útil entre márgenes (15..195), para no pegarse al borde.
    anchos = [82, 16, 28, 16, 38]
    _draw_lineas_header(pdf, anchos)

    for linea in ticket.lineas:
        nombre = linea.producto.nombre if linea.producto else linea.descripcion
        partes = [str(nombre or "").strip()]
        if linea.variante_texto:
            partes.append(str(linea.variante_texto).strip())
        if linea.serie:
            partes.append(f"NS/IMEI: {linea.serie.numero_serie}")
        desc = "\n".join([p for p in partes if p])
        valores = [
            _cantidad(linea.cantidad),
            _eur(linea.precio_unitario),
            f"{float(linea.impuesto_pct):g} %",
            _eur(linea.total),
        ]
        _draw_linea_row(pdf, anchos, desc, valores)

    # ----------------------------------------------------------- totales
    pdf.ln(2)
    pdf.set_fill_color(248, 250, 252)
    totales = [
        ("Importe base", _eur(base)),
        ("IVA incluido", _eur(ticket.impuesto_total)),
    ]
    if ticket.descuento_total:
        totales.insert(1, ("Descuentos", f"-{_eur(ticket.descuento_total)}"))
    # Bloque alineado al margen derecho (195 mm), con aire al borde.
    x_tot = 115  # 115 + 45 + 35 = 195
    for etiqueta, valor in totales:
        pdf.set_x(x_tot)
        pdf.set_font("Helvetica", "", 9)
        pdf.set_text_color(71, 85, 105)
        pdf.cell(45, 6, etiqueta, align="R", fill=True)
        pdf.set_font("Helvetica", "B", 9)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(35, 6, valor, align="R", fill=True)
        pdf.ln()

    pdf.set_x(x_tot)
    pdf.set_font("Helvetica", "B", 12)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(45, 8, "Total", align="R")
    pdf.cell(35, 8, _eur(ticket.total), align="R")
    pdf.ln(8)

    if ticket.estado != "anulado":
        metodo = ticket.metodo_pago.nombre if ticket.metodo_pago else "al contado"
        etiqueta_pago = "Reembolsado" if es_rectificativa else "Pagado"
        pdf.set_x(x_tot)
        pdf.set_font("Helvetica", "", 9)
        pdf.set_text_color(71, 85, 105)
        pdf.cell(45, 6, f"{etiqueta_pago} ({metodo})", align="R")
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(35, 6, _eur(ticket.total), align="R")
        pdf.ln()
        pdf.set_x(x_tot)
        pdf.set_font("Helvetica", "", 9)
        pdf.cell(45, 6, "Importe adeudado", align="R")
        pdf.cell(35, 6, _eur(0), align="R")

    # ------------------------------------------------------------- pie
    pdf.set_y(-30)
    pdf.set_font("Helvetica", "", 8)
    pdf.set_text_color(100, 116, 139)
    pdf.cell(0, 5, "Gracias por su compra.", align="C")

    return pdf.output()


def _fecha(valor) -> str:
    from datetime import datetime

    if not isinstance(valor, datetime):
        return "-"
    return valor.strftime("%d/%m/%Y")


def _cantidad(valor) -> str:
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return str(valor)
    return f"{numero:g}"
