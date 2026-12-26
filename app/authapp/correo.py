"""Envío de tickets por correo (SMTP).

Las credenciales llegan del entorno (MAIL_HOST, MAIL_PORT, MAIL_USER,
MAIL_PASSWORD, MAIL_FROM). Si falta alguna, el envío queda desactivado y
`enviar_ticket` lanza un RuntimeError con un mensaje entendible.
"""

import re
import secrets
import smtplib
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from html import escape
from flask import current_app, render_template

from .empresa import empresa_actual, ruta_logo
from .validators import correo_valido as _correo_valido


def correo_valido(valor: str) -> bool:
    """True si parece un correo electrónico (formato x@x.x)."""
    return _correo_valido(valor)


def configurado() -> bool:
    """True si hay servidor SMTP y credenciales en el entorno."""
    cfg = current_app.config
    return bool(cfg.get("MAIL_HOST") and cfg.get("MAIL_USER") and cfg.get("MAIL_PASSWORD"))


def _dominio_mensaje(cfg) -> str:
    """Dominio para el Message-ID, derivado del remitente configurado."""
    for clave in ("MAIL_MESSAGE_ID_DOMAIN", "MAIL_FROM", "MAIL_REPLY_TO", "MAIL_USER"):
        valor = (cfg.get(clave) or "").strip()
        if "@" in valor:
            dominio = valor.rsplit("@", 1)[1].strip().lower()
            if dominio:
                return dominio
    return "localhost"


def _asegurar_cabeceras(msg) -> None:
    """Anade Date y Message-ID si faltan (obligatorios RFC 5322 y
    valorados por Gmail/Outlook como senal de correo legitimo)."""
    if not msg.get("Date"):
        msg["Date"] = formatdate(localtime=True)
    if not msg.get("Message-ID"):
        msg["Message-ID"] = make_msgid(domain=_dominio_mensaje(current_app.config))


def _from_header(cfg) -> str:
    """Cabecera From con nombre visible: "Marca <direccion>"."""
    direccion = cfg.get("MAIL_FROM") or cfg["MAIL_USER"]
    nombre = (cfg.get("MAIL_FROM_NAME") or empresa_actual(cfg)["marca"]).strip()
    return formataddr((nombre, direccion)) if nombre else direccion


def _url_pixel(token: str) -> str:
    """URL pública del pixel 1x1 que marca el correo como abierto."""
    base = (current_app.config.get("PUBLIC_BASE_URL") or "").rstrip("/")
    return f"{base}/r/correo/{token}.gif" if base else ""


def _pixel_img(token: str) -> str:
    """Pixel de apertura DESACTIVADO.

    Se servía desde un dominio distinto al del remitente configurado, lo que
    Gmail/Outlook penalizan como spam.
    Devolvemos "" para no incluirlo en ningun correo.
    """
    return ""


def _html_con_pixel(texto: str, token: str, tipo: str = "") -> str | None:
    """Alternativa HTML del correo: texto escapado y, si aplica, botón.

    El pixel de apertura está desactivado (ver _pixel_img); en el correo de
    recepción el enlace de seguimiento se convierte en un botón. El texto
    plano conserva la URL por si el cliente no ve HTML.
    """
    pixel = _pixel_img(token)
    cuerpo = escape(texto)
    con_boton = False
    if tipo == "confirmado":
        m = re.search(r"https?://\S+", cuerpo)
        if m:
            url = m.group(0)
            boton = (
                '<p style="margin:18px 0;"><a href="' + url + '" '
                'style="display:inline-block;background:#40a828;color:#ffffff;'
                "text-decoration:none;font-weight:700;padding:12px 20px;"
                'border-radius:10px;font-size:15px;">'
                "Veure l'estat de la reparació</a></p>"
            )
            cuerpo = cuerpo[: m.start()] + boton + cuerpo[m.end():]
            con_boton = True
    if not pixel and not con_boton:
        return None
    cuerpo = cuerpo.replace("\n", "<br>")
    return (
        "<!doctype html><html><body>"
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.5;">'
        f"{cuerpo}</div>{pixel}</body></html>"
    )


def enviar_correo(destino: str, asunto: str, texto: str, html: str | None = None) -> None:
    """Envío genérico de correo."""
    if not configurado():
        raise RuntimeError("El envío de correo no está configurado en el servidor.")
    cfg = current_app.config
    msg = EmailMessage()
    msg["Subject"] = asunto
    msg["From"] = _from_header(cfg)
    if cfg.get("MAIL_REPLY_TO"):
        msg["Reply-To"] = cfg["MAIL_REPLY_TO"]
    msg["To"] = destino
    msg.set_content(texto)
    if html:
        msg.add_alternative(html, subtype="html")
    host = cfg["MAIL_HOST"]
    port = int(cfg.get("MAIL_PORT") or 587)
    with smtplib.SMTP(host, port, timeout=25) as servidor:
        if cfg.get("MAIL_STARTTLS", True):
            servidor.starttls()
        servidor.login(cfg["MAIL_USER"], cfg["MAIL_PASSWORD"])
        _asegurar_cabeceras(msg)
        servidor.send_message(msg)


def enviar_ticket(ticket, destino: str) -> None:
    """Envía el ticket en HTML (con texto plano de respaldo) a `destino`."""
    if not configurado():
        raise RuntimeError("El envío de correo no está configurado en el servidor.")

    cfg = current_app.config
    html = render_template("pos/ticket_correo.html", ticket=ticket)
    texto = _texto_plano(ticket)

    msg = EmailMessage()
    msg["Subject"] = f"Ticket {ticket.numero} · {empresa_actual()['marca']}"
    msg["From"] = _from_header(cfg)
    if cfg.get("MAIL_REPLY_TO"):
        msg["Reply-To"] = cfg["MAIL_REPLY_TO"]
    msg["To"] = destino
    msg.set_content(texto)
    msg.add_alternative(html, subtype="html")

    # El logo se incrusta en el correo (cid:) para que no dependa de nadie.
    # Ojo: hay que añadirlo al body HTML (multipart/related interno); si se
    # añade al raíz, que ya es multipart/alternative, Python lanza
    # "Cannot convert alternative to related".
    logo = ruta_logo()
    if logo:
        cuerpo = msg.get_body(preferencelist=("html",))
        with logo.open("rb") as fh:
            cuerpo.add_related(
                fh.read(), "image", "png", filename="logo-empresa.png", cid="logo-empresa"
            )

    host = cfg["MAIL_HOST"]
    port = int(cfg.get("MAIL_PORT") or 587)
    with smtplib.SMTP(host, port, timeout=25) as servidor:
        if cfg.get("MAIL_STARTTLS", True):
            servidor.starttls()
        servidor.login(cfg["MAIL_USER"], cfg["MAIL_PASSWORD"])
        _asegurar_cabeceras(msg)
        servidor.send_message(msg)


def _texto_plano(ticket) -> str:
    """Versión en texto plano del ticket (respaldo si no se ve el HTML)."""
    emp = empresa_actual()
    lineas = [
        emp["marca"],
        emp["lema"],
        "",
        f"Ticket {ticket.numero}",
    ]
    fecha = ticket.cobrado_at or ticket.created_at
    if fecha:
        lineas.append(fecha.strftime("%d/%m/%Y %H:%M"))
    lineas.append("")
    for linea in ticket.lineas:
        nombre = linea.producto.nombre if linea.producto else linea.descripcion
        lineas.append(f"{nombre}  {linea.total} EUR")
        lineas.append(
            f"  {linea.cantidad} x {linea.precio_unitario} EUR"
            + (f"  dto {linea.descuento_pct}%" if linea.descuento_pct else "")
        )
    lineas += [
        "",
        f"Subtotal: {ticket.subtotal} EUR",
        f"IVA incluido: {ticket.impuesto_total} EUR",
        f"TOTAL: {ticket.total} EUR",
        "",
        "Gracias por su compra.",
    ]
    return "\n".join(lineas)


def enviar_factura(
    ticket,
    destino: str,
    numero: str,
    base,
    pdf: bytes | None = None,
    es_rectificativa: bool = False,
    ticket_rectificado=None,
    numero_rectificada: str = "",
) -> None:
    """Envía la factura en HTML (con PDF adjunto) a `destino`."""
    if not configurado():
        raise RuntimeError("El envío de correo no está configurado en el servidor.")

    cfg = current_app.config
    html = render_template(
        "pos/factura_correo.html",
        ticket=ticket,
        empresa=empresa_actual(),
        numero=numero,
        base=base,
        es_rectificativa=es_rectificativa,
        ticket_rectificado=ticket_rectificado,
        numero_rectificada=numero_rectificada,
    )
    texto = _texto_plano_factura(
        ticket,
        numero,
        base,
        es_rectificativa=es_rectificativa,
        ticket_rectificado=ticket_rectificado,
        numero_rectificada=numero_rectificada,
    )

    # Cuerpo: texto plano + HTML (con el logo incrustado).
    cuerpo = EmailMessage()
    cuerpo.set_content(texto)
    cuerpo.add_alternative(html, subtype="html")
    logo = ruta_logo()
    if logo:
        bloque_html = cuerpo.get_body(preferencelist=("html",))
        with logo.open("rb") as fh:
            bloque_html.add_related(
                fh.read(), "image", "png", filename="logo-empresa.png", cid="logo-empresa"
            )

    msg = EmailMessage()
    tipo_doc = "Factura rectificativa" if es_rectificativa else "Factura"
    msg["Subject"] = f"{tipo_doc} {numero} · {empresa_actual()['marca']}"
    msg["From"] = _from_header(cfg)
    if cfg.get("MAIL_REPLY_TO"):
        msg["Reply-To"] = cfg["MAIL_REPLY_TO"]
    msg["To"] = destino
    msg.attach(cuerpo)
    if pdf:
        nombre_pdf = f"factura-{numero.replace('/', '-')}.pdf"
        msg.add_attachment(pdf, "application", "pdf", filename=nombre_pdf)

    host = cfg["MAIL_HOST"]
    port = int(cfg.get("MAIL_PORT") or 587)
    with smtplib.SMTP(host, port, timeout=25) as servidor:
        if cfg.get("MAIL_STARTTLS", True):
            servidor.starttls()
        servidor.login(cfg["MAIL_USER"], cfg["MAIL_PASSWORD"])
        _asegurar_cabeceras(msg)
        servidor.send_message(msg)


def _texto_plano_factura(
    ticket,
    numero: str,
    base,
    es_rectificativa: bool = False,
    ticket_rectificado=None,
    numero_rectificada: str = "",
) -> str:
    """Versión en texto plano de la factura."""
    emp = empresa_actual()
    titulo = "FACTURA RECTIFICATIVA" if es_rectificativa else "FACTURA"
    lineas = [
        emp["nombre"],
        f"NIF: {emp['nif']}",
        f"{emp['direccion']} · {emp['ciudad']} ({emp['provincia']})",
        "",
        f"{titulo} {numero}",
        "",
    ]
    if es_rectificativa and ticket_rectificado:
        lineas.append(f"Rectifica a: {numero_rectificada or ticket_rectificado.numero}")
    if es_rectificativa and ticket.motivo_rectificativa:
        lineas.append(f"Motivo: {ticket.motivo_rectificativa}")
    if es_rectificativa:
        lineas.append("")
    if ticket.cliente:
        lineas += [f"Cliente: {ticket.cliente.nombre}"]
        if ticket.cliente.dni:
            lineas += [f"NIF/DNI: {ticket.cliente.dni}"]
        lineas += [""]
    for linea in ticket.lineas:
        nombre = linea.producto.nombre if linea.producto else linea.descripcion
        detalle = ""
        if linea.variante_texto:
            detalle += f" {linea.variante_texto}"
        if linea.serie:
            detalle += f" NS/IMEI: {linea.serie.numero_serie}"
        lineas.append(f"{nombre}{detalle}  {linea.cantidad} x {linea.precio_unitario} EUR")
    lineas += [
        "",
        f"Importe base: {base} EUR",
        f"IVA incluido: {ticket.impuesto_total} EUR",
        f"TOTAL: {ticket.total} EUR",
        "",
        "Gracias por su compra.",
    ]
    return "\n".join(lineas)


# ---------------------------------------------------------------------------
# Correos de reparaciones
# ---------------------------------------------------------------------------


def _precio_texto(rep) -> str:
    total = getattr(rep, "importe_total", None)
    if total is None:
        total = rep.precio
    if total is None:
        return "Pendent"
    try:
        numero = f"{float(total):,.2f}"
        entero, decimales = numero.split(".")
        entero = entero.replace(",", ".")
        return f"{entero},{decimales} €"
    except Exception:
        return "Pendent"


def _modelo_texto(rep) -> str:
    disp = rep.dispositivo
    if not disp:
        return "el seu dispositiu"
    if disp.marca:
        return f"{disp.marca} {disp.nombre}".strip()
    return disp.nombre or "el seu dispositiu"


def _nombre_cliente(rep) -> str:
    """Nombre de pila del cliente (sin apellidos), como en WhatsApp."""
    completo = ((rep.cliente.nombre or "").strip() if rep.cliente else "")
    return completo.split()[0] if completo else ""


def _aplicar_plantilla(texto: str, rep) -> str:
    nombre = _nombre_cliente(rep)
    numero = rep.numero  # ej. REP-00001
    precio = _precio_texto(rep)
    modelo = _modelo_texto(rep)
    agente = (getattr(rep, "agente_nombre", None) or "").strip()
    if not agente:
        texto = texto.replace("{{ agente }}\n", "")
    # Sustituciones de placeholders usados en las plantillas.
    reemplazos = {
        "{{ object.name }}": numero,
        "{{ agente }}": f"Has sigut ates per {agente}",
        "Name": nombre,
        "Nombre": nombre,
        "modelo": modelo,
        "(Preu €)": precio,
        "Preu €": precio,
    }
    for k, v in reemplazos.items():
        texto = texto.replace(k, v)
    return texto


# (asunto, cuerpo, adjuntar_ficha_pdf)
def _correos_reparacion() -> dict:
    emp = empresa_actual()
    marca = emp["marca"]
    contacto = f"Per a altres consultes {emp['email']} o {emp['telefono']}"
    return {
        "confirmado": (
            "Dispositiu ingressat - Reparació núm. {{ object.name }}",
            "Estimat/da Name,\n\n"
            "{{ agente }}\n"
            "Hem rebut correctament el seu dispositiu, modelo.\n"
            "Tan bon punt tinguem novetats us ho farem saber.\n"
            "Gràcies per confiar en nosaltres. \n\n"
            f"{contacto}\n"
            f"Equip tècnic {marca}",
            True,
        ),
        "reparado": (
            "El teu dispositiu ja està llest per recollir - Reparació núm. {{ object.name }}",
            "Bones noticies Nombre,\n"
            "{{ agente }}\n"
            "Informem que despres de realitzar totes les proves pertinents, el teu dispositiu ja esta llest per entregar.\n"
            "Si pot portar limport (Preu €) en efectiu millor, per tal devitar comissions i recarrecs bancaris.\n"
            "Recorda tambe que per haver reparat, el protector i la funda surten amb descompte.\n"
            "Fins aviat i moltes gracies per la confiança",
            True,
        ),
        "entregado": (
            f"Dispositiu entregat - {marca}",
            "Genial Nombre,\n"
            "{{ agente }}\n"
            "El teu dispositiu ja ha estat entregat amb èxit. Ara toca gaudir-lo i cuidar-lo bé.\n"
            "Recorda que tens 12 mesos de garantia, perquè el facis servir amb total tranquil·litat.\n"
            "Si necessites qualsevol cosa, estem a la teva disposició.\n"
            "Fins aviat i gràcies per tot!\n"
            f"L’equip de {marca}",
            False,
        ),
        "cancelado": (
            "Devolució - Reparació núm. {{ object.name }}",
            "Estimat/da Name,\n\n"
            "{{ agente }}\n"
            "Lamentablement, informem que despres de fer totes les operacions pertinents per tal de reparar el dispositiu,\n"
            "no ha estat possible, i per tant es troba en estat de devolucio.\n"
            "Quan passi per la botiga li donarem mes detalls.\n\n"
            "Gracies per la confiança, fins aviat.",
            True,
        ),
    }


def enviar_correo_reparacion(rep, tipo: str):
    """Encola el correo de reparación del `tipo` indicado y lo envía en segundo plano.

    Devuelve el registro `CorreoReparacion` si se encola, o None si se omite
    (tipo desconocido, sin correo válido o sin configuración SMTP).
    """
    import threading

    from .db import db_session
    from .models import CorreoReparacion, utcnow

    plantilla = _correos_reparacion().get(tipo)
    if not plantilla:
        return None
    destino = (rep.cliente.correo or "").strip() if rep.cliente else ""
    if not destino or not correo_valido(destino):
        return None
    if not configurado():
        return None

    asunto_tpl, cuerpo_tpl, adjuntar = plantilla
    asunto = _aplicar_plantilla(asunto_tpl, rep)
    cuerpo = _aplicar_plantilla(cuerpo_tpl, rep)

    # En el correo de recepción se incluye el enlace de seguimiento del portal.
    if tipo == "confirmado":
        if not rep.seguimiento_token:
            rep.seguimiento_token = secrets.token_urlsafe(24)
        base = (current_app.config.get("PORTAL_BASE_URL") or "").rstrip("/")
        if base and rep.seguimiento_token:
            cuerpo += (
                "\n\nPots consultar l'estat de la teva reparació en aquest enllaç:\n"
                f"{base}/seguimiento/{rep.seguimiento_token}"
            )

    registro = CorreoReparacion(
        reparacion_id=rep.id,
        tipo=tipo,
        destinatario=destino,
        asunto=asunto,
        cuerpo=cuerpo,
        adjunto=bool(adjuntar),
        estado="pendiente",
        tracking_token=secrets.token_urlsafe(24),
        created_at=utcnow(),
    )
    db_session.add(registro)
    db_session.commit()

    app = current_app._get_current_object()
    hilo = threading.Thread(
        target=_enviar_reparacion_fondo,
        args=(app, registro.id, rep.id),
        daemon=True,
    )
    hilo.start()
    return registro


def _enviar_reparacion_fondo(app, correo_id: int, reparacion_id: int) -> None:
    """Envía en segundo plano un correo de reparación ya registrado."""
    from .db import db_session
    from .models import CorreoReparacion, utcnow

    with app.app_context():
        try:
            registro = db_session.get(CorreoReparacion, correo_id)
            if registro is None:
                return
            cfg = current_app.config
            msg = EmailMessage()
            msg["Subject"] = registro.asunto
            msg["From"] = _from_header(cfg)
            if cfg.get("MAIL_REPLY_TO"):
                msg["Reply-To"] = cfg["MAIL_REPLY_TO"]
            msg["To"] = registro.destinatario
            # Message-ID propio: las respuestas lo citan y así se enlazan solas.
            from email.utils import make_msgid

            msg["Message-ID"] = registro.message_id or make_msgid(domain=_dominio_mensaje(cfg))
            registro.message_id = msg["Message-ID"]
            msg.set_content(registro.cuerpo)
            if registro.tracking_token:
                html = _html_con_pixel(registro.cuerpo, registro.tracking_token, registro.tipo)
                if html:
                    msg.add_alternative(html, subtype="html")

            if registro.adjunto:
                from .reparacion_pdf import generar_orden_pdf
                from .models import Reparacion

                rep = db_session.get(Reparacion, reparacion_id)
                if rep is not None:
                    pdf = generar_orden_pdf(rep)
                    nombre_pdf = f"orden-reparacion-N{rep.id:05d}.pdf"
                    msg.add_attachment(pdf, "application", "pdf", filename=nombre_pdf)

            host = cfg["MAIL_HOST"]
            port = int(cfg.get("MAIL_PORT") or 587)
            with smtplib.SMTP(host, port, timeout=25) as servidor:
                if cfg.get("MAIL_STARTTLS", True):
                    servidor.starttls()
                servidor.login(cfg["MAIL_USER"], cfg["MAIL_PASSWORD"])
                _asegurar_cabeceras(msg)
                servidor.send_message(msg)

            registro.estado = "enviado"
            registro.enviado_at = utcnow()
            registro.error_texto = None
            db_session.commit()
        except Exception as exc:  # noqa: BLE001 - no debe tumbar el hilo
            try:
                registro = db_session.get(CorreoReparacion, correo_id)
                if registro is not None:
                    registro.estado = "error"
                    registro.error_texto = str(exc)[:500]
                    db_session.commit()
            except Exception:
                pass
        finally:
            db_session.remove()


def enviar_presupuesto_reparacion(rep, url_presupuesto: str):
    """Envía al cliente el enlace para aceptar el presupuesto de la reparación.

    Crea y devuelve un registro CorreoReparacion (enviado/error) para el chatter.
    Lanza RuntimeError si no está configurado, si falta correo o si falla el envío.
    No modifica el estado de presupuesto de la reparación (lo gestiona el llamador).
    """
    from .db import db_session
    from .models import CorreoReparacion, utcnow

    if not configurado():
        raise RuntimeError("El envío de correo no está configurado en el servidor.")

    destino = (rep.cliente.correo or "").strip() if rep.cliente else ""
    if not destino or not correo_valido(destino):
        raise RuntimeError("El cliente no tiene un correo electrónico válido.")

    cfg = current_app.config
    nombre = _nombre_cliente(rep) or "cliente"
    dispositivo = _modelo_texto(rep)
    precio = _precio_texto(rep)
    emp = empresa_actual()
    marca = emp["marca"]
    asunto = f"Presupuesto reparación {rep.numero} · {marca}"

    texto = (
        f"Hola {nombre},\n\n"
        f"Te enviamos el presupuesto de la reparación {rep.numero} ({dispositivo}).\n"
        f"Importe del presupuesto: {precio}\n\n"
        "El presupuesto es válido durante 7 días.\n\n"
        "Para aceptar el presupuesto, abre este enlace desde tu móvil, indica tu DNI/NIE y firma con el dedo:\n"
        f"{url_presupuesto}\n\n"
        "Si tienes cualquier duda, puedes responder a este correo o llamarnos.\n\n"
        f"Gracias,\n{marca}"
    )

    def _esc(v: str) -> str:
        return (v or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    concepto_html = (
        f"<strong>Reparación:</strong> {_esc(rep.numero)}<br>"
        f"<strong>Dispositivo:</strong> {_esc(dispositivo)}<br>"
        f"<strong>Presupuesto:</strong> {_esc(precio)}"
    )
    html = f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f1f5f9;font-family:system-ui,-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0f172a;">
  <div style="max-width:560px;margin:0 auto;padding:24px 16px;">
    <div style="background:#ffffff;border-radius:14px;padding:24px;box-shadow:0 8px 24px rgba(15,23,42,.08);">
      <h1 style="margin:0 0 8px;font-size:20px;">Presupuesto de reparación · {_esc(marca)}</h1>
      <p style="margin:0 0 16px;color:#475569;">Hola <strong>{_esc(nombre)}</strong>, te enviamos el presupuesto para tu revisión y aceptación.</p>
      <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:14px;margin:0 0 18px;font-size:15px;line-height:1.6;">
        {concepto_html}
      </div>
      <p style="margin:0 0 18px;color:#334155;">Para <strong>aceptar el presupuesto</strong>, abre el enlace desde tu móvil, indica tu <strong>DNI/NIE</strong> y firma con el dedo en el recuadro. El presupuesto es válido durante <strong>7 días</strong>.</p>
      <p style="margin:0 0 20px;text-align:center;">
        <a href="{url_presupuesto}" style="display:inline-block;background:#2563eb;color:#ffffff;text-decoration:none;font-weight:700;padding:14px 22px;border-radius:10px;font-size:16px;">Ver y aceptar presupuesto</a>
      </p>
      <p style="margin:0;font-size:13px;color:#64748b;word-break:break-all;">Si el botón no funciona, copia este enlace:<br><a href="{url_presupuesto}" style="color:#2563eb;">{url_presupuesto}</a></p>
    </div>
  </div>
</body></html>"""

    tracking_token = secrets.token_urlsafe(24)
    html = html.replace("</body>", f"{_pixel_img(tracking_token)}</body>")

    registro = CorreoReparacion(
        reparacion_id=rep.id,
        tipo="presupuesto",
        destinatario=destino,
        asunto=asunto,
        cuerpo=texto,
        adjunto=False,
        estado="pendiente",
        tracking_token=tracking_token,
        created_at=utcnow(),
    )
    db_session.add(registro)
    db_session.flush()

    msg = EmailMessage()
    msg["Subject"] = asunto
    msg["From"] = _from_header(cfg)
    if cfg.get("MAIL_REPLY_TO"):
        msg["Reply-To"] = cfg["MAIL_REPLY_TO"]
    msg["To"] = destino
    from email.utils import make_msgid

    msg["Message-ID"] = make_msgid(domain=_dominio_mensaje(cfg))
    registro.message_id = msg["Message-ID"]
    msg.set_content(texto)
    msg.add_alternative(html, subtype="html")

    try:
        host = cfg["MAIL_HOST"]
        port = int(cfg.get("MAIL_PORT") or 587)
        with smtplib.SMTP(host, port, timeout=25) as servidor:
            if cfg.get("MAIL_STARTTLS", True):
                servidor.starttls()
            servidor.login(cfg["MAIL_USER"], cfg["MAIL_PASSWORD"])
            _asegurar_cabeceras(msg)
            servidor.send_message(msg)
        registro.estado = "enviado"
        registro.enviado_at = utcnow()
        registro.error_texto = None
        db_session.commit()
        return registro
    except Exception as exc:  # noqa: BLE001
        registro.estado = "error"
        registro.error_texto = str(exc)[:500]
        db_session.commit()
        raise RuntimeError(f"No se pudo enviar el correo: {exc}") from exc

