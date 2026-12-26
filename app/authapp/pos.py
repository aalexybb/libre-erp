"""Módulo POS: control de caja, venta, cajeros, métodos de pago y reportes.

Cómo funciona:
  * La caja se abre con un fondo inicial y se cierra con arqueo (conteo de
    efectivo y diferencia con lo esperado).
  * Todo el mundo entra en la aplicación como usuario normal; al empezar a
    vender se identifica con el PIN de 4 dígitos de su cajero.
  * El ticket en curso (estado "abierto") vive en la base de datos, así que
    se puede continuar después de un refresco o desde otra pestaña.
  * Precio y descuento se modifican solo en ese ticket: el precio guardado
    del producto no se toca.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import and_, delete, func, or_, select

from .ajustes import get_ajuste
from .crm import alta_rapida_cliente
from .correo import correo_valido, enviar_factura, enviar_ticket
from .empresa import empresa_actual
from .db import db_session
from .factura import generar_pdf
from .decorators import login_required
from .models import (
    Caja,
    Cajero,
    Cliente,
    Encargo,
    LineaTicket,
    MetodoPago,
    MovimientoCaja,
    PagoTicket,
    Producto,
    RASTREO_SERIE,
    Serie,
    Ticket,
    as_utc,
    utcnow,
)
from .session import csrf_ok, new_csrf

bp = Blueprint("pos", __name__, url_prefix="/pos")

DOS = Decimal("0.01")
ESTADOS_TICKET = ("abierto", "cobrado", "anulado")

PERMISOS = {
    "puede_descuento": "aplicar descuentos",
    "puede_precio": "cambiar precios",
    "puede_cerrar": "cerrar caja",
    "puede_anular": "anular tickets",
}


# ------------------------------------------------------------------ utilidades


def _num(texto: str | None, max_dec: int = 2) -> Decimal | None:
    """'12,50' / '1.234,56' -> Decimal. Devuelve None si no es número."""
    t = (texto or "").strip().replace(" ", "")
    if not t:
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        valor = Decimal(t)
    except (InvalidOperation, ValueError):
        return None
    if valor.as_tuple().exponent < -max_dec:
        return None
    return valor


def _q(valor) -> Decimal:
    return Decimal(valor or 0).quantize(DOS)


def caja_abierta() -> Caja | None:
    return db_session.scalar(
        select(Caja).where(Caja.abierta.is_(True)).order_by(Caja.id.desc())
    )


def cajero_actual() -> Cajero | None:
    """Cajero identificado con PIN en esta sesión."""
    cajero_id = session.get("pos_cajero_id")
    if not cajero_id:
        return None
    cajero = db_session.get(Cajero, cajero_id)
    if cajero is None or not cajero.activo:
        session.pop("pos_cajero_id", None)
        return None
    return cajero


def _tickets_delCajero(caja: Caja, cajero: Cajero) -> list[Ticket]:
    """Pedidos abiertos de este cajero en esta caja (los del menú superior)."""
    return db_session.scalars(
        select(Ticket)
        .where(
            Ticket.caja_id == caja.id,
            Ticket.cajero_id == cajero.id,
            Ticket.estado == "abierto",
        )
        .order_by(Ticket.id.asc())
    ).all()


def _ticket_enCurso(caja: Caja, cajero: Cajero) -> Ticket:
    """Ticket seleccionado de este cajero en esta caja (lo crea si no existe).

    La selección vive en la sesión (varios pedidos en curso, tipo Odoo): si
    el pedido elegido sigue abierto y es de este cajero, se continúa ese.
    """
    abiertos = _tickets_delCajero(caja, cajero)

    elegido_id = session.get("pos_ticket_id")
    if elegido_id:
        elegido = next((t for t in abiertos if t.id == elegido_id), None)
        if elegido is not None:
            return elegido
        session.pop("pos_ticket_id", None)

    # Sin selección válida: se continúa el que ya tiene líneas.
    ticket = next((t for t in abiertos if t.lineas), None)
    if ticket is None:
        if abiertos:
            return abiertos[0]
        ticket = Ticket(
            caja_id=caja.id,
            cajero_id=cajero.id,
            estado="abierto",
            created_at=utcnow(),
        )
        db_session.add(ticket)
        db_session.commit()
    session["pos_ticket_id"] = ticket.id
    return ticket


def _stock_disponible(producto: Producto, ticket: Ticket | None = None) -> Decimal:
    """Stock real menos lo que ya está reservado por tickets en curso.

    Para productos por serie, unidades marcadas como disponibles y no
    cogidas por otro ticket en curso.
    """
    reservado_stmt = (
        select(func.coalesce(func.sum(LineaTicket.cantidad), 0))
        .join(Ticket, LineaTicket.ticket_id == Ticket.id)
        .where(
            Ticket.estado == "abierto",
            LineaTicket.producto_id == producto.id,
        )
    )
    if ticket is not None:
        reservado_stmt = reservado_stmt.where(Ticket.id != ticket.id)

    if producto.rastreo == RASTREO_SERIE:
        # Unidades físicamente disponibles.
        libres = set(
            db_session.scalars(
                select(Serie.id).where(
                    Serie.producto_id == producto.id,
                    Serie.estado == "disponible",
                )
            ).all()
        )
        # ...y todavía no cogidas por otro ticket en curso.
        cogidas_stmt = (
            select(LineaTicket.serie_id)
            .join(Ticket, LineaTicket.ticket_id == Ticket.id)
            .where(
                Ticket.estado == "abierto",
                LineaTicket.serie_id.is_not(None),
                LineaTicket.producto_id == producto.id,
            )
        )
        if ticket is not None:
            cogidas_stmt = cogidas_stmt.where(Ticket.id != ticket.id)
        cogidas = set(db_session.scalars(cogidas_stmt).all())
        return Decimal(len(libres - cogidas))

    reservado = db_session.scalar(reservado_stmt)
    return Decimal(producto.stock or 0) - Decimal(reservado or 0)


def _tickets_enCurso(caja: Caja) -> list[Ticket]:
    """Tickets en curso que tienen líneas.

    Un ticket vacío (creado al abrir la pantalla de venta sin vender nada)
    no debe bloquear el cierre de caja: se considera que no está en curso.
    """
    return db_session.scalars(
        select(Ticket)
        .join(LineaTicket, LineaTicket.ticket_id == Ticket.id, isouter=True)
        .where(
            Ticket.caja_id == caja.id,
            Ticket.estado == "abierto",
            LineaTicket.id.is_not(None),
        )
        .distinct()
    ).all()


def _efectivo_esperado(caja: Caja) -> Decimal:
    """Fondo + ventas en efectivo + aportes - retiradas."""
    efectivo_ids = select(MetodoPago.id).where(MetodoPago.es_efectivo.is_(True))
    # Pagos detallados (cobros mixtos)
    ventas_pagos = db_session.scalar(
        select(func.coalesce(func.sum(PagoTicket.importe), 0))
        .join(Ticket, PagoTicket.ticket_id == Ticket.id)
        .where(
            Ticket.caja_id == caja.id,
            Ticket.estado == "cobrado",
            PagoTicket.metodo_pago_id.in_(efectivo_ids),
        )
    ) or 0
    # Tickets legacy sin filas en pagos_ticket
    ventas_legacy = db_session.scalar(
        select(func.coalesce(func.sum(Ticket.total), 0)).where(
            Ticket.caja_id == caja.id,
            Ticket.estado == "cobrado",
            Ticket.metodo_pago_id.in_(efectivo_ids),
            ~Ticket.id.in_(select(PagoTicket.ticket_id)),
        )
    ) or 0
    movimientos = db_session.scalar(
        select(func.coalesce(func.sum(MovimientoCaja.importe), 0)).where(
            MovimientoCaja.caja_id == caja.id
        )
    )
    # Las retiradas se guardan en negativo y los aportes en positivo.
    return _q(
        Decimal(caja.fondo_inicial or 0)
        + Decimal(ventas_pagos or 0)
        + Decimal(ventas_legacy or 0)
        + Decimal(movimientos or 0)
    )


def _ventas_por_metodo(caja: Caja) -> list[tuple[MetodoPago, Decimal, int]]:
    # Pagos detallados
    filas_pagos = db_session.execute(
        select(
            MetodoPago,
            func.coalesce(func.sum(PagoTicket.importe), 0),
            func.count(func.distinct(PagoTicket.ticket_id)),
        )
        .join(PagoTicket, PagoTicket.metodo_pago_id == MetodoPago.id)
        .join(Ticket, PagoTicket.ticket_id == Ticket.id)
        .where(Ticket.caja_id == caja.id, Ticket.estado == "cobrado")
        .group_by(MetodoPago.id)
    ).all()
    # Tickets legacy sin pagos detallados
    filas_legacy = db_session.execute(
        select(MetodoPago, func.coalesce(func.sum(Ticket.total), 0), func.count(Ticket.id))
        .join(Ticket, Ticket.metodo_pago_id == MetodoPago.id)
        .where(
            Ticket.caja_id == caja.id,
            Ticket.estado == "cobrado",
            ~Ticket.id.in_(select(PagoTicket.ticket_id)),
        )
        .group_by(MetodoPago.id)
    ).all()

    agregados: dict[int, tuple[MetodoPago, Decimal, int]] = {}
    for m, total, n in list(filas_pagos) + list(filas_legacy):
        if m.id in agregados:
            prev_m, prev_t, prev_n = agregados[m.id]
            agregados[m.id] = (prev_m, _q(prev_t + Decimal(total)), prev_n + int(n))
        else:
            agregados[m.id] = (m, _q(total), int(n))
    return sorted(agregados.values(), key=lambda x: x[0].nombre)


def _exigir_permiso(cajero: Cajero, permiso: str) -> bool:
    if getattr(cajero, permiso, False):
        return True
    flash(
        f"Tu cajero «{cajero.nombre}» no tiene permiso para {PERMISOS[permiso]}. "
        f"Pídeselo a un cajero con ese permiso.",
        "error",
    )
    return False


def _pin_valido(pin: str) -> Cajero | None:
    cajero = db_session.scalar(select(Cajero).where(Cajero.pin == pin, Cajero.activo.is_(True)))
    return cajero


def _fmt_fecha(valor) -> str:
    if isinstance(valor, str):
        return valor
    if isinstance(valor, datetime):
        return as_utc(valor).strftime("%Y-%m-%d")
    return str(valor)


# ------------------------------------------------------------------ entrada


@bp.get("/")
@login_required
def entrada():
    caja = caja_abierta()
    cajero = cajero_actual()

    resumen_caja = None
    if caja is not None:
        cobrados = db_session.execute(
            select(func.count(Ticket.id), func.coalesce(func.sum(Ticket.total), 0)).where(
                Ticket.caja_id == caja.id, Ticket.estado == "cobrado"
            )
        ).one()
        resumen_caja = {
            "tickets": cobrados[0],
            "total": _q(cobrados[1]),
            "metodos": _ventas_por_metodo(caja),
            "efectivo_esperado": _efectivo_esperado(caja),
        }

    hoy = utcnow().date()
    ultimos = _resumen_dias(hoy - timedelta(days=6), hoy)

    return render_template(
        "pos/entrada.html",
        caja=caja,
        cajero=cajero,
        resumen=resumen_caja,
        cajeros=db_session.scalars(
            select(Cajero).order_by(Cajero.activo.desc(), Cajero.nombre)
        ).all(),
        ultimos=ultimos,
        csrf_token=new_csrf(),
    )


def _resumen_dias(desde, hasta) -> list[dict]:
    """Ventas agrupadas por día (cobrados y anulados) en un rango."""
    filas = db_session.execute(
        select(
            func.date(Ticket.cobrado_at),
            func.count(Ticket.id),
            func.coalesce(func.sum(Ticket.total), 0),
        )
        .where(
            Ticket.estado == "cobrado",
            Ticket.cobrado_at >= datetime.combine(desde, datetime.min.time(),
                                                  tzinfo=timezone.utc),
            Ticket.cobrado_at < datetime.combine(hasta + timedelta(days=1),
                                                 datetime.min.time(), tzinfo=timezone.utc),
        )
        .group_by(func.date(Ticket.cobrado_at))
        .order_by(func.date(Ticket.cobrado_at).desc())
    ).all()
    return [
        {"fecha": _fmt_fecha(fecha), "tickets": n, "total": _q(total)}
        for fecha, n, total in filas
    ]


# ------------------------------------------------------------------ caja


@bp.post("/caja/abrir")
@login_required
def caja_abrir():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.entrada"))

    if caja_abierta() is not None:
        flash("Ya hay una caja abierta.", "error")
        return redirect(url_for("pos.entrada"))

    cajero = _pin_valido((request.form.get("pin") or "").strip())
    if cajero is None:
        flash("PIN incorrecto.", "error")
        return redirect(url_for("pos.entrada"))

    fondo = _num(request.form.get("fondo_inicial"))
    if fondo is None or fondo < 0:
        flash("El fondo inicial no es un importe válido.", "error")
        return redirect(url_for("pos.entrada"))

    caja = Caja(
        cajero_id=cajero.id,
        abierta=True,
        fondo_inicial=_q(fondo),
        abierta_at=utcnow(),
    )
    db_session.add(caja)
    db_session.commit()

    session["pos_cajero_id"] = cajero.id
    flash(f"Caja abierta por {cajero.nombre} con fondo de {_q(fondo)} €.", "success")
    return redirect(url_for("pos.venta"))


@bp.post("/caja/entrar")
@login_required
def caja_entrar():
    """Identificarse con el PIN para continuar (o empezar) a vender."""
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.entrada"))

    caja = caja_abierta()
    if caja is None:
        flash("No hay ninguna caja abierta.", "error")
        return redirect(url_for("pos.entrada"))

    cajero = _pin_valido((request.form.get("pin") or "").strip())
    if cajero is None:
        flash("PIN incorrecto.", "error")
        return redirect(url_for("pos.entrada"))

    session["pos_cajero_id"] = cajero.id
    flash(f"Hola, {cajero.nombre}. Puedes continuar vendiendo.", "success")
    return redirect(url_for("pos.venta"))


@bp.post("/caja/salir")
@login_required
def caja_salir():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida: recarga la página.", "error")
        return redirect(url_for("pos.entrada"))
    session.pop("pos_cajero_id", None)
    flash("Cajero desconectado.", "info")
    return redirect(url_for("pos.entrada"))


@bp.get("/cerrar")
@login_required
def cerrar():
    caja = caja_abierta()
    if caja is None:
        flash("No hay ninguna caja abierta.", "error")
        return redirect(url_for("pos.entrada"))
    cajero = cajero_actual()
    if cajero is None or not cajero.puede_cerrar:
        if cajero is not None:
            flash("Tu cajero no tiene permiso para cerrar caja.", "error")
        return redirect(url_for("pos.entrada"))

    en_curso = len(_tickets_enCurso(caja))
    movimientos = db_session.scalars(
        select(MovimientoCaja)
        .where(MovimientoCaja.caja_id == caja.id)
        .order_by(MovimientoCaja.created_at.desc())
    ).all()

    return render_template(
        "pos/cerrar.html",
        caja=caja,
        cajero=cajero,
        esperado=_efectivo_esperado(caja),
        metodos=_ventas_por_metodo(caja),
        en_curso=en_curso,
        movimientos=movimientos,
        csrf_token=new_csrf(),
    )


@bp.post("/cerrar")
@login_required
def cerrar_post():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.cerrar"))

    caja = caja_abierta()
    if caja is None:
        flash("No hay ninguna caja abierta.", "error")
        return redirect(url_for("pos.entrada"))

    cajero = cajero_actual()
    if cajero is None or not _exigir_permiso(cajero, "puede_cerrar"):
        return redirect(url_for("pos.entrada"))

    en_curso = len(_tickets_enCurso(caja))
    if en_curso:
        flash(
            f"Hay {en_curso} ticket{'s' if en_curso != 1 else ''} en curso. "
            "Cóbralos o vacíalos antes de cerrar la caja.",
            "error",
        )
        return redirect(url_for("pos.cerrar"))

    conteo = _num(request.form.get("conteo_efectivo"))
    if conteo is None or conteo < 0:
        flash("El conteo de efectivo no es un importe válido.", "error")
        return redirect(url_for("pos.cerrar"))

    esperado = _efectivo_esperado(caja)
    diferencia = _q(_q(conteo) - esperado)

    caja.abierta = False
    caja.cerrada_at = utcnow()
    caja.conteo_efectivo = _q(conteo)
    caja.efectivo_esperado = esperado
    caja.diferencia = diferencia
    caja.notas = (request.form.get("notas") or "").strip() or None
    # Los tickets vacíos que quedaron abiertos (nadie vendió con ellos) se
    # retiran al cerrar para que no arrastren al siguiente turno.
    db_session.execute(
        delete(Ticket).where(Ticket.caja_id == caja.id, Ticket.estado == "abierto")
    )
    db_session.commit()

    session.pop("pos_cajero_id", None)

    if diferencia == 0:
        flash("Caja cerrada. El arqueo cuadra perfectamente.", "success")
    elif diferencia > 0:
        flash(f"Caja cerrada. Sobran {diferencia} € de lo esperado.", "success")
    else:
        flash(f"Caja cerrada. Faltan {abs(diferencia)} € de lo esperado.", "error")
    return redirect(url_for("pos.entrada"))


@bp.post("/caja/movimiento")
@login_required
def caja_movimiento():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.cerrar"))

    caja = caja_abierta()
    if caja is None:
        flash("No hay ninguna caja abierta.", "error")
        return redirect(url_for("pos.entrada"))

    cajero = cajero_actual()
    if cajero is None or not _exigir_permiso(cajero, "puede_cerrar"):
        return redirect(url_for("pos.cerrar"))

    tipo = (request.form.get("tipo") or "").strip()
    if tipo not in MovimientoCaja.TIPOS:
        flash("Tipo de movimiento no válido.", "error")
        return redirect(url_for("pos.cerrar"))

    importe = _num(request.form.get("importe"))
    if importe is None or importe <= 0:
        flash("El importe debe ser un número positivo.", "error")
        return redirect(url_for("pos.cerrar"))

    # La retirada reduce el efectivo esperado; el aporte lo aumenta.
    cantidad = -importe if tipo == "retirada" else importe
    db_session.add(
        MovimientoCaja(
            caja_id=caja.id,
            cajero_id=cajero.id,
            tipo=tipo,
            importe=_q(cantidad),
            concepto=(request.form.get("concepto") or "").strip() or None,
            created_at=utcnow(),
        )
    )
    db_session.commit()
    flash(f"Movimiento registrado ({tipo} de {_q(importe)} €).", "success")
    return redirect(url_for("pos.cerrar"))


# ------------------------------------------------------------------ venta


@bp.get("/venta")
@login_required
def venta():
    caja = caja_abierta()
    if caja is None:
        flash("Abre la caja antes de empezar a vender.", "error")
        return redirect(url_for("pos.entrada"))
    cajero = cajero_actual()
    if cajero is None:
        return redirect(url_for("pos.entrada"))

    ticket = _ticket_enCurso(caja, cajero)

    # Panel de "cobro completado": solo aparece tras cobrar, con la opción
    # de imprimir el ticket o volver a la venta.
    cobrado = None
    cobrado_id = request.args.get("cobrado") or ""
    if cobrado_id.isdigit():
        fila = db_session.get(Ticket, int(cobrado_id))
        if (
            fila is not None
            and fila.estado in ("cobrado", "anulado")
            and fila.cajero_id == cajero.id
        ):
            cobrado = fila

    return render_template(
        "pos/venta.html",
        caja=caja,
        cajero=cajero,
        ticket=ticket,
        tickets=_tickets_delCajero(caja, cajero),
        cobrado=cobrado,
        sel=request.args.get("sel") or "",
        metodos=db_session.scalars(
            select(MetodoPago).where(MetodoPago.activo.is_(True)).order_by(MetodoPago.nombre)
        ).all(),
        clientes=db_session.scalars(
            select(Cliente).order_by(Cliente.nombre.asc()).limit(500)
        ).all(),
        csrf_token=new_csrf(),
    )


@bp.post("/ticket/nuevo")
@login_required
def ticket_nuevo():
    """Empieza otro pedido en curso (botón + del menú superior)."""
    caja = caja_abierta()
    cajero = cajero_actual()
    if caja is None or cajero is None:
        return redirect(url_for("pos.entrada"))
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.venta"))

    actual = _ticket_enCurso(caja, cajero)
    if not actual.lineas:
        # El pedido actual está vacío: ya es "el nuevo", no se acumulan vacíos.
        return redirect(url_for("pos.venta"))

    nuevo = Ticket(
        caja_id=caja.id,
        cajero_id=cajero.id,
        estado="abierto",
        created_at=utcnow(),
    )
    db_session.add(nuevo)
    db_session.commit()
    session["pos_ticket_id"] = nuevo.id
    flash(f"Pedido {nuevo.numero} iniciado.", "info")
    return redirect(url_for("pos.venta"))


@bp.post("/ticket/<int:ticket_id>/abrir")
@login_required
def ticket_abrir(ticket_id: int):
    """Cambia al pedido indicado (pestañas del menú superior)."""
    caja = caja_abierta()
    cajero = cajero_actual()
    if caja is None or cajero is None:
        return redirect(url_for("pos.entrada"))
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.venta"))

    fila = db_session.get(Ticket, ticket_id)
    if (
        fila is None
        or fila.estado != "abierto"
        or fila.caja_id != caja.id
        or fila.cajero_id != cajero.id
    ):
        flash("Ese pedido ya no está en curso.", "error")
        return redirect(url_for("pos.venta"))

    session["pos_ticket_id"] = fila.id
    return redirect(url_for("pos.venta"))


@bp.post("/lineas")
@login_required
def linea_aniadir():
    caja = caja_abierta()
    cajero = cajero_actual()
    if caja is None or cajero is None:
        return redirect(url_for("pos.entrada"))
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.venta"))

    ticket = _ticket_enCurso(caja, cajero)
    producto = db_session.get(Producto, int(request.form.get("producto_id") or 0))
    if producto is None:
        flash("El producto no existe.", "error")
        return redirect(url_for("pos.venta"))
    if not producto.disponible_pos:
        flash(f"«{producto.nombre}» no está disponible en el POS.", "error")
        return redirect(url_for("pos.venta"))

    cantidad = _num(request.form.get("cantidad"), max_dec=3) or Decimal("1")
    if cantidad <= 0:
        flash("La cantidad debe ser mayor que cero.", "error")
        return redirect(url_for("pos.venta"))

    serie = None
    variante_texto = None
    if producto.rastreo == RASTREO_SERIE:
        serie_id = int(request.form.get("serie_id") or 0)
        serie = db_session.get(Serie, serie_id) if serie_id else None
        if serie is None or serie.producto_id != producto.id:
            flash("Elige la unidad (número de serie) que se lleva el cliente.", "error")
            return redirect(url_for("pos.venta"))
        if serie.estado != "disponible":
            flash(f"La unidad «{serie.numero_serie}» ya no está disponible.", "error")
            return redirect(url_for("pos.venta"))
        cantidad = Decimal("1")
        variante_texto = serie.variantes_texto if serie.valores else None
    # Nota: no se bloquea por stock — se puede vender aunque no queden
    # unidades (el stock puede quedar en negativo y se corrige a mano).

    # Se fusiona con la línea existente si el producto es el mismo y no ha
    # tocado precio ni descuento. Las unidades con nº de serie NO se fusionan:
    # cada una es distinta (y su cantidad es siempre 1).
    linea = None
    if serie is None:
        linea = db_session.scalar(
            select(LineaTicket).where(
                LineaTicket.ticket_id == ticket.id,
                LineaTicket.producto_id == producto.id,
                LineaTicket.serie_id.is_(None),
                LineaTicket.precio_unitario == producto.precio,
                LineaTicket.descuento_pct == 0,
            )
        )
    if linea is not None:
        linea.cantidad = linea.cantidad + cantidad
        linea.recalcular()
    else:
        linea = LineaTicket(
            ticket_id=ticket.id,
            producto_id=producto.id,
            serie_id=serie.id if serie else None,
            descripcion=producto.nombre,
            variante_texto=variante_texto,
            cantidad=cantidad,
            precio_original=_q(producto.precio),
            precio_unitario=_q(producto.precio),
            descuento_pct=Decimal("0"),
            impuesto_pct=producto.impuesto.porcentaje if producto.impuesto else Decimal("0"),
            total=Decimal("0"),
        )
        linea.recalcular()
        db_session.add(linea)

    # Flush explícito + invalidación de la colección: _ticket_enCurso puede
    # haber cargado ticket.lineas (vacía) al buscarlo, y la carga perezosa no
    # se repite; sin esto recalcular() vería una lista obsoleta.
    db_session.flush()
    db_session.expire(ticket, ["lineas"])
    ticket.recalcular()
    db_session.commit()
    return redirect(url_for("pos.venta", sel=linea.id))


@bp.post("/lineas/<int:linea_id>/editar")
@login_required
def linea_editar(linea_id: int):
    def _volver():
        # vuelve a la venta con esta línea seleccionada (teclado numérico)
        return redirect(url_for("pos.venta", sel=linea_id))

    caja = caja_abierta()
    cajero = cajero_actual()
    if caja is None or cajero is None:
        return redirect(url_for("pos.entrada"))
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return _volver()

    linea = db_session.get(LineaTicket, linea_id)
    if linea is None:
        abort(404)
    ticket = linea.ticket
    if ticket.estado != "abierto" or ticket.caja_id != caja.id:
        flash("Ese ticket ya no está en curso.", "error")
        return _volver()

    producto = linea.producto

    # ---------------------------------------------------------- cantidad
    if request.form.get("accion") in ("mas", "menos"):
        delta = Decimal("1") if request.form.get("accion") == "mas" else Decimal("-1")
        nueva = linea.cantidad + delta
    elif "cantidad" in request.form:
        nueva = _num(request.form.get("cantidad"), max_dec=3)
    else:
        # Solo se ha enviado precio o descuento: la cantidad no cambia.
        nueva = linea.cantidad

    if nueva is None or nueva <= 0:
        flash("La cantidad debe ser mayor que cero.", "error")
        return _volver()

    if linea.serie_id is not None:
        if nueva != 1:
            flash("Las unidades con número de serie se venden de una en una.", "error")
            return _volver()
    # Sin control de stock: se puede vender por encima de lo disponible.
    linea.cantidad = nueva

    # ------------------------------------------------------------ precio
    if "precio_unitario" in request.form:
        if not _exigir_permiso(cajero, "puede_precio"):
            return _volver()
        precio = _num(request.form.get("precio_unitario"))
        if precio is None or precio < 0:
            flash("El precio no es válido.", "error")
            return _volver()
        linea.precio_unitario = _q(precio)

    # --------------------------------------------------------- descuento
    if "descuento_pct" in request.form:
        if not _exigir_permiso(cajero, "puede_descuento"):
            return _volver()
        descuento = _num(request.form.get("descuento_pct"))
        if descuento is None or descuento < 0 or descuento > 100:
            flash("El descuento debe estar entre 0 y 100 %.", "error")
            return _volver()
        linea.descuento_pct = descuento

    linea.recalcular()
    ticket.recalcular()
    db_session.commit()
    return _volver()


@bp.post("/lineas/<int:linea_id>/eliminar")
@login_required
def linea_eliminar(linea_id: int):
    caja = caja_abierta()
    cajero = cajero_actual()
    if caja is None or cajero is None:
        return redirect(url_for("pos.entrada"))
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.venta"))

    linea = db_session.get(LineaTicket, linea_id)
    if linea is None:
        abort(404)
    ticket = linea.ticket
    if ticket.estado != "abierto" or ticket.caja_id != caja.id:
        flash("Ese ticket ya no está en curso.", "error")
        return redirect(url_for("pos.venta"))

    descripcion = linea.descripcion
    db_session.delete(linea)
    db_session.flush()  # la línea borrada no debe seguir en ticket.lineas
    ticket.recalcular()
    db_session.commit()
    flash(f"«{descripcion}» quitado del ticket.", "info")
    return redirect(url_for("pos.venta"))


@bp.post("/ticket/cliente")
@login_required
def ticket_cliente():
    caja = caja_abierta()
    cajero = cajero_actual()
    if caja is None or cajero is None:
        return redirect(url_for("pos.entrada"))
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.venta"))

    ticket = _ticket_enCurso(caja, cajero)
    cliente_id = int(request.form.get("cliente_id") or 0)
    cliente = db_session.get(Cliente, cliente_id) if cliente_id else None
    ticket.cliente_id = cliente.id if cliente else None
    db_session.commit()

    if cliente:
        flash(f"Cliente «{cliente.nombre}» añadido al ticket.", "success")
    else:
        flash("Ticket sin cliente.", "info")
    return redirect(url_for("pos.venta"))


@bp.post("/ticket/vaciar")
@login_required
def ticket_vaciar():
    caja = caja_abierta()
    cajero = cajero_actual()
    if caja is None or cajero is None:
        return redirect(url_for("pos.entrada"))
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.venta"))

    ticket = _ticket_enCurso(caja, cajero)
    for linea in list(ticket.lineas):
        db_session.delete(linea)
    db_session.flush()
    ticket.recalcular()
    db_session.commit()
    flash("Ticket vaciado.", "info")
    return redirect(url_for("pos.venta"))


@bp.post("/cobro")
@login_required
def cobro():
    import json

    caja = caja_abierta()
    cajero = cajero_actual()
    if caja is None or cajero is None:
        return redirect(url_for("pos.entrada"))
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.venta"))

    ticket = _ticket_enCurso(caja, cajero)
    if not ticket.lineas:
        flash("Añade al menos un producto antes de cobrar.", "error")
        return redirect(url_for("pos.venta"))

    # --- Pagos: soporte mixto (pagos_json) o simple (metodo_pago_id + entregado) ---
    pagos_data = []
    pagos_json = (request.form.get("pagos_json") or "").strip()
    if pagos_json:
        try:
            raw_pagos = json.loads(pagos_json)
            if not isinstance(raw_pagos, list) or not raw_pagos:
                raise ValueError("formato")
        except Exception:
            flash("Formato de pagos no válido.", "error")
            return redirect(url_for("pos.venta"))
        for p in raw_pagos:
            mid = int(p.get("metodo_pago_id") or 0)
            importe = _num(str(p.get("importe") or ""))
            entregado_p = _num(str(p.get("entregado") or "")) if p.get("entregado") not in (None, "") else None
            if mid <= 0 or importe is None or importe == 0:
                flash("Cada pago debe tener un método y un importe válido.", "error")
                return redirect(url_for("pos.venta"))
            metodo_p = db_session.get(MetodoPago, mid)
            if metodo_p is None or not metodo_p.activo:
                flash("Uno de los métodos de pago no es válido.", "error")
                return redirect(url_for("pos.venta"))
            pagos_data.append({"metodo": metodo_p, "importe": _q(importe), "entregado": entregado_p})
    else:
        metodo = db_session.get(MetodoPago, int(request.form.get("metodo_pago_id") or 0))
        if metodo is None or not metodo.activo:
            flash("Elige un método de pago.", "error")
            return redirect(url_for("pos.venta"))
        entregado = _num(request.form.get("entregado"))
        pagos_data.append({"metodo": metodo, "importe": _q(ticket.total), "entregado": entregado})

    # Normalizar signo para devoluciones (total negativo)
    if _q(ticket.total) < 0:
        for p in pagos_data:
            if p["importe"] > 0:
                p["importe"] = _q(-p["importe"])
            # en devolución, el efectivo entregado es el que se devuelve (abs)
            if p["entregado"] is not None and p["entregado"] < 0:
                p["entregado"] = _q(abs(p["entregado"]))

    suma_pagos = _q(sum((p["importe"] for p in pagos_data), Decimal("0")))
    if suma_pagos != _q(ticket.total):
        flash(f"La suma de los pagos ({suma_pagos} €) debe ser igual al total ({_q(ticket.total)} €).", "error")
        return redirect(url_for("pos.venta"))

    total_entregado_cash = Decimal("0")
    total_cambio_cash = Decimal("0")
    pagos_rows = []
    for p in pagos_data:
        metodo_p = p["metodo"]
        importe_p = p["importe"]
        entregado_p = p["entregado"]
        cambio_p = None
        if metodo_p.es_efectivo:
            if _q(ticket.total) < 0:
                # Devolución en efectivo: se devuelve el importe (sin cambio)
                entregado_p = _q(abs(importe_p))
                cambio_p = Decimal("0.00")
                total_entregado_cash += (-entregado_p)  # sale de caja
            else:
                if entregado_p is None or _q(entregado_p) < importe_p:
                    flash(
                        f"Falta efectivo en {metodo_p.nombre}: faltan {_q(importe_p - _q(entregado_p or 0))} €.",
                        "error",
                    )
                    return redirect(url_for("pos.venta"))
                cambio_p = _q(_q(entregado_p) - importe_p)
                total_entregado_cash += _q(entregado_p)
                total_cambio_cash += cambio_p
                entregado_p = _q(entregado_p)
        else:
            entregado_p = None
            cambio_p = None
        pagos_rows.append(
            PagoTicket(
                metodo_pago_id=metodo_p.id,
                importe=importe_p,
                entregado=entregado_p,
                cambio=cambio_p,
                created_at=utcnow(),
            )
        )

    # Stock y series.
    es_devolucion = ticket.tipo == "devolucion" or _q(ticket.total) < 0
    for linea in ticket.lineas:
        producto = linea.producto
        if linea.serie_id is not None and linea.serie is not None:
            linea.serie.estado = "disponible" if es_devolucion else "vendido"
        elif producto is not None:
            producto.stock = Decimal(producto.stock or 0) - linea.cantidad

    ticket.estado = "cobrado"
    # Compat: método principal (mayor importe) y totales de efectivo
    metodo_principal = max(pagos_data, key=lambda x: x["importe"])["metodo"]
    ticket.metodo_pago_id = metodo_principal.id
    ticket.entregado = _q(total_entregado_cash) if total_entregado_cash > 0 else None
    ticket.cambio = _q(total_cambio_cash) if total_entregado_cash > 0 else None
    ticket.cobrado_at = utcnow()
    ticket.recalcular()

    for pr in pagos_rows:
        pr.ticket_id = ticket.id
        db_session.add(pr)

    # Marcar como cobrados los encargos vinculados a este ticket
    encargos_cobrados = db_session.scalars(
        select(Encargo).where(
            Encargo.ticket_id == ticket.id,
            Encargo.estado != "cobrado",
            Encargo.estado != "cancelado",
        )
    ).all()
    for enc in encargos_cobrados:
        enc.estado = "cobrado"
        enc.cobrado_at = ticket.cobrado_at
        enc.updated_at = utcnow()

    db_session.commit()

    # En vez del resumen del ticket: se vuelve a la venta con un panel que
    # solo ofrece imprimir el ticket o seguir vendiendo.
    return redirect(url_for("pos.venta", cobrado=ticket.id))


@bp.get("/ticket/<int:ticket_id>")
@login_required
def ticket(ticket_id: int):
    fila = db_session.get(Ticket, ticket_id)
    if fila is None:
        abort(404)
    cajero = cajero_actual()
    rectificativas = db_session.scalars(
        select(Ticket)
        .where(
            Ticket.estado == "cobrado",
            (Ticket.rectifica_ticket_id == fila.id)
            | ((Ticket.ticket_original_id == fila.id) & (Ticket.tipo == "devolucion")),
        )
        .order_by(Ticket.id.desc())
    ).all()
    return render_template(
        "pos/ticket.html",
        ticket=fila,
        cajero=cajero,
        csrf_token=new_csrf(),
        rectificativas=rectificativas,
    )


@bp.get("/ticket/<int:ticket_id>/imprimir")
@login_required
def ticket_imprimir(ticket_id: int):
    """Ticket para imprimir: logo de la tienda, productos y resumen con IVA.

    Debajo de la hoja (y solo en pantalla) hay un botón de volver y el
    formulario para enviarlo por correo.
    """
    fila = db_session.get(Ticket, ticket_id)
    if fila is None:
        abort(404)
    return render_template(
        "pos/ticket_imprimir.html",
        ticket=fila,
        csrf_token=new_csrf(),
        correo=request.args.get("correo") or "",
        enviado=request.args.get("enviado") or "",
        error_envio=request.args.get("error") or "",
    )


@bp.post("/ticket/<int:ticket_id>/correo")
@login_required
def ticket_enviar(ticket_id: int):
    """Envía el ticket por correo al dirección indicada en el formulario."""
    fila = db_session.get(Ticket, ticket_id)
    if fila is None:
        abort(404)

    destino = (request.form.get("correo") or "").strip()
    ajax = request.form.get("ajax") == "1"

    def _volver(error: str = "", enviado: str = ""):
        if ajax:
            if error:
                return jsonify(ok=False, error=error), 400
            return jsonify(ok=True, enviado=enviado)
        return redirect(
            url_for(
                "pos.ticket_imprimir",
                ticket_id=fila.id,
                correo=destino,
                enviado=enviado,
                error=error,
            )
        )

    if not csrf_ok(request.form.get("csrf_token", "")):
        return _volver("El formulario ha caducado. Recarga la página.")
    if not correo_valido(destino):
        return _volver("Escribe un correo electrónico válido.")

    try:
        enviar_ticket(fila, destino)
    except Exception as exc:  # noqa: BLE001 - se registra y se avisa abajo
        current_app.logger.exception("No se pudo enviar el ticket %s", fila.id)
        current_app.logger.error("Detalle del error de envío: %s", exc)
        return _volver("No se pudo enviar el correo. Inténtalo de nuevo.")

    return _volver(enviado=destino)


@bp.post("/ticket/<int:ticket_id>/devolucion")
@login_required
def ticket_devolucion(ticket_id: int):
    """Crea un ticket de devolución (abono) a partir de un ticket cobrado."""
    caja = caja_abierta()
    cajero = cajero_actual()
    if caja is None or cajero is None:
        flash("Abre la caja e identifícate como cajero para crear una devolución.", "error")
        return redirect(url_for("pos.entrada"))
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.ticket", ticket_id=ticket_id))

    original = db_session.get(Ticket, ticket_id)
    if original is None:
        abort(404)
    if original.estado != "cobrado":
        flash("Solo se pueden devolver tickets cobrados.", "error")
        return redirect(url_for("pos.ticket", ticket_id=ticket_id))
    if original.tipo == "devolucion":
        flash("No se puede crear una devolución de otra devolución.", "error")
        return redirect(url_for("pos.ticket", ticket_id=ticket_id))

    devol = Ticket(
        caja_id=caja.id,
        cajero_id=cajero.id,
        cliente_id=original.cliente_id,
        estado="abierto",
        tipo="devolucion",
        ticket_original_id=original.id,
        rectifica_ticket_id=original.id,
        subtotal=Decimal("0.00"),
        descuento_total=Decimal("0.00"),
        impuesto_total=Decimal("0.00"),
        total=Decimal("0.00"),
        created_at=utcnow(),
    )
    db_session.add(devol)
    db_session.flush()

    for l in original.lineas:
        nl = LineaTicket(
            ticket_id=devol.id,
            producto_id=l.producto_id,
            serie_id=l.serie_id,
            descripcion=l.descripcion,
            variante_texto=l.variante_texto,
            cantidad=-(l.cantidad or Decimal("0")),
            precio_original=l.precio_original,
            precio_unitario=l.precio_unitario,
            descuento_pct=l.descuento_pct,
            impuesto_pct=l.impuesto_pct,
            total=Decimal("0.00"),
        )
        nl.recalcular()
        db_session.add(nl)

    db_session.flush()
    db_session.expire(devol, ["lineas"])
    devol.recalcular()
    db_session.commit()

    session["pos_ticket_id"] = devol.id
    flash(f"Devolución creada desde {original.numero}. Revisa las líneas y confirma el reembolso en caja.", "info")
    return redirect(url_for("pos.venta"))


@bp.post("/ticket/<int:ticket_id>/rectificativa")
@login_required
def ticket_rectificativa(ticket_id: int):
    """Crea un ticket rectificativo (abono) a partir de un ticket cobrado."""
    caja = caja_abierta()
    cajero = cajero_actual()
    if caja is None or cajero is None:
        flash("Abre la caja e identifícate como cajero para crear una factura rectificativa.", "error")
        return redirect(url_for("pos.entrada"))
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.ticket", ticket_id=ticket_id))

    original = db_session.get(Ticket, ticket_id)
    if original is None:
        abort(404)
    if original.estado != "cobrado":
        flash("Solo se pueden rectificar tickets cobrados.", "error")
        return redirect(url_for("pos.ticket", ticket_id=ticket_id))
    if original.tipo == "devolucion":
        flash("No se puede crear una rectificativa de otra devolución.", "error")
        return redirect(url_for("pos.ticket", ticket_id=ticket_id))

    motivo = (request.form.get("motivo") or "").strip() or "Rectificación de factura"
    tipo_rect = (request.form.get("tipo_rectificativa") or "I").strip().upper()
    if tipo_rect not in ("S", "I"):
        tipo_rect = "I"
    causa = (request.form.get("causa_rectificativa") or "").strip()[:120] or None

    rect = Ticket(
        caja_id=caja.id,
        cajero_id=cajero.id,
        cliente_id=original.cliente_id,
        estado="abierto",
        tipo="devolucion",
        ticket_original_id=original.id,
        rectifica_ticket_id=original.id,
        motivo_rectificativa=motivo[:255],
        tipo_rectificativa=tipo_rect,
        causa_rectificativa=causa,
        subtotal=Decimal("0.00"),
        descuento_total=Decimal("0.00"),
        impuesto_total=Decimal("0.00"),
        total=Decimal("0.00"),
        created_at=utcnow(),
    )
    db_session.add(rect)
    db_session.flush()

    for l in original.lineas:
        nl = LineaTicket(
            ticket_id=rect.id,
            producto_id=l.producto_id,
            serie_id=l.serie_id,
            descripcion=l.descripcion,
            variante_texto=l.variante_texto,
            cantidad=-(l.cantidad or Decimal("0")),
            precio_original=l.precio_original,
            precio_unitario=l.precio_unitario,
            descuento_pct=l.descuento_pct,
            impuesto_pct=l.impuesto_pct,
            total=Decimal("0.00"),
        )
        nl.recalcular()
        db_session.add(nl)

    db_session.flush()
    db_session.expire(rect, ["lineas"])
    rect.recalcular()
    db_session.commit()

    session["pos_ticket_id"] = rect.id
    flash(f"Factura rectificativa creada desde {original.numero}. Revisa las líneas y confirma el reembolso en caja.", "info")
    return redirect(url_for("pos.venta"))


@bp.get("/ticket/<int:ticket_id>/rectificativa/parcial")
@login_required
def rectificativa_parcial(ticket_id: int):
    original = db_session.get(Ticket, ticket_id)
    if original is None:
        abort(404)
    if original.estado != "cobrado" or original.tipo == "devolucion":
        flash("Solo se pueden rectificar tickets de venta cobrados.", "error")
        return redirect(url_for("pos.ticket", ticket_id=ticket_id))
    return render_template("pos/rectificativa_parcial.html", ticket=original, csrf_token=new_csrf())


@bp.post("/ticket/<int:ticket_id>/rectificativa/parcial")
@login_required
def rectificativa_parcial_post(ticket_id: int):
    caja = caja_abierta()
    cajero = cajero_actual()
    if caja is None or cajero is None:
        flash("Abre la caja e identifícate como cajero para crear una factura rectificativa.", "error")
        return redirect(url_for("pos.entrada"))
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("La sesión ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.rectificativa_parcial", ticket_id=ticket_id))
    original = db_session.get(Ticket, ticket_id)
    if original is None:
        abort(404)
    if original.estado != "cobrado" or original.tipo == "devolucion":
        flash("Solo se pueden rectificar tickets de venta cobrados.", "error")
        return redirect(url_for("pos.ticket", ticket_id=ticket_id))

    motivo = (request.form.get("motivo") or "").strip() or "Rectificación parcial de factura"
    tipo_rect = (request.form.get("tipo_rectificativa") or "I").strip().upper()
    if tipo_rect not in ("S", "I"): tipo_rect = "I"
    causa = (request.form.get("causa_rectificativa") or "").strip()[:120] or None

    seleccionadas = []
    for l in original.lineas:
        q_raw = (request.form.get(f"qty_{l.id}") or "").strip().replace(",", ".")
        if not q_raw: 
            continue
        try:
            q = Decimal(q_raw)
        except Exception:
            continue
        if q <= 0:
            continue
        if q > (l.cantidad or Decimal("0")):
            q = l.cantidad
        seleccionadas.append((l, q))
    if not seleccionadas:
        flash("Selecciona al menos una línea y cantidad a rectificar.", "error")
        return redirect(url_for("pos.rectificativa_parcial", ticket_id=ticket_id))

    rect = Ticket(
        caja_id=caja.id, cajero_id=cajero.id, cliente_id=original.cliente_id,
        estado="abierto", tipo="devolucion", ticket_original_id=original.id,
        rectifica_ticket_id=original.id, motivo_rectificativa=motivo[:255],
        tipo_rectificativa=tipo_rect, causa_rectificativa=causa,
        subtotal=Decimal("0.00"), descuento_total=Decimal("0.00"),
        impuesto_total=Decimal("0.00"), total=Decimal("0.00"), created_at=utcnow(),
    )
    db_session.add(rect)
    db_session.flush()
    for l, q in seleccionadas:
        nl = LineaTicket(
            ticket_id=rect.id, producto_id=l.producto_id, serie_id=l.serie_id,
            descripcion=l.descripcion, variante_texto=l.variante_texto,
            cantidad=-(q), precio_original=l.precio_original,
            precio_unitario=l.precio_unitario, descuento_pct=l.descuento_pct,
            impuesto_pct=l.impuesto_pct, total=Decimal("0.00"),
        )
        nl.recalcular()
        db_session.add(nl)
    db_session.flush()
    db_session.expire(rect, ["lineas"])
    rect.recalcular()
    db_session.commit()
    session["pos_ticket_id"] = rect.id
    flash(f"Factura rectificativa parcial creada desde {original.numero}. Revisa y confirma el reembolso en caja.", "info")
    return redirect(url_for("pos.venta"))


@bp.post("/ticket/<int:ticket_id>/anular")
@login_required
def ticket_anular(ticket_id: int):
    ajax = request.form.get("ajax") == "1"

    def _err(msg, code=400):
        if ajax:
            return jsonify(ok=False, error=msg), code
        flash(msg, "error")
        return redirect(url_for("pos.ticket", ticket_id=ticket_id))

    if not csrf_ok(request.form.get("csrf_token", "")):
        return _err("El formulario ha caducado. Recarga la página.")

    fila = db_session.get(Ticket, ticket_id)
    if fila is None:
        abort(404)
    if fila.estado != "cobrado":
        return _err("Solo se pueden anular tickets ya cobrados.")

    cajero = cajero_actual()
    if cajero is None or not cajero.puede_anular:
        return _err("Tu cajero no tiene permiso para anular tickets.", 403)

    # Devolución de stock.
    for linea in fila.lineas:
        producto = linea.producto
        if linea.serie_id is not None and linea.serie is not None:
            linea.serie.estado = "disponible"
        elif producto is not None:
            producto.stock = Decimal(producto.stock or 0) + linea.cantidad

    fila.estado = "anulado"
    fila.anulado_at = utcnow()
    fila.anulado_por = cajero.id
    fila.motivo_anulacion = (request.form.get("motivo") or "").strip() or None
    db_session.commit()

    if ajax:
        return jsonify(ok=True, estado=fila.estado, numero=fila.numero)
    flash(f"Ticket {fila.numero} anulado y stock devuelto.", "info")
    return redirect(url_for("pos.ticket", ticket_id=fila.id))


# ------------------------------------------------------------------ catálogos


@bp.route("/cajeros", methods=["GET", "POST"])
@login_required
def cajeros():
    if request.method == "POST":
        if not csrf_ok(request.form.get("csrf_token", "")):
            flash("El formulario ha caducado. Recarga la página.", "error")
            return redirect(url_for("pos.cajeros"))

        nombre = (request.form.get("nombre") or "").strip()
        pin = (request.form.get("pin") or "").strip()
        if not nombre:
            flash("El nombre del cajero es obligatorio.", "error")
            return redirect(url_for("pos.cajeros"))
        if not (pin.isdigit() and len(pin) == 4):
            flash("El PIN debe ser exactamente 4 dígitos.", "error")
            return redirect(url_for("pos.cajeros"))

        duplicado = db_session.scalar(
            select(Cajero).where(
                or_(Cajero.nombre == nombre, Cajero.pin == pin)
            )
        )
        if duplicado is not None:
            flash("Ya hay un cajero con ese nombre o con ese PIN.", "error")
            return redirect(url_for("pos.cajeros"))

        db_session.add(
            Cajero(
                nombre=nombre,
                pin=pin,
                activo=True,
                puede_descuento=request.form.get("puede_descuento") == "1",
                puede_precio=request.form.get("puede_precio") == "1",
                puede_cerrar=request.form.get("puede_cerrar") == "1",
                puede_anular=request.form.get("puede_anular") == "1",
                created_at=utcnow(),
                updated_at=utcnow(),
            )
        )
        db_session.commit()
        flash(f"Cajero «{nombre}» creado.", "success")
        return redirect(url_for("pos.cajeros"))

    cajeros_lista = db_session.scalars(
        select(Cajero).order_by(Cajero.activo.desc(), Cajero.nombre)
    ).all()
    ventas = dict(
        db_session.execute(
            select(Ticket.cajero_id, func.count(Ticket.id))
            .where(Ticket.estado == "cobrado")
            .group_by(Ticket.cajero_id)
        ).all()
    )
    return render_template(
        "pos/cajeros.html",
        cajeros=cajeros_lista,
        ventas=ventas,
        permisos=PERMISOS,
        csrf_token=new_csrf(),
    )


@bp.post("/cajeros/<int:cajero_id>/editar")
@login_required
def cajero_editar(cajero_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.cajeros"))

    cajero = db_session.get(Cajero, cajero_id)
    if cajero is None:
        abort(404)

    nombre = (request.form.get("nombre") or "").strip()
    pin = (request.form.get("pin") or "").strip()
    if not nombre:
        flash("El nombre del cajero es obligatorio.", "error")
        return redirect(url_for("pos.cajeros"))
    if not (pin.isdigit() and len(pin) == 4):
        flash("El PIN debe ser exactamente 4 dígitos.", "error")
        return redirect(url_for("pos.cajeros"))
    duplicado = db_session.scalar(
        select(Cajero).where(
            or_(Cajero.nombre == nombre, Cajero.pin == pin), Cajero.id != cajero.id
        )
    )
    if duplicado is not None:
        flash("Ya hay un cajero con ese nombre o con ese PIN.", "error")
        return redirect(url_for("pos.cajeros"))

    cajero.nombre = nombre
    cajero.pin = pin
    cajero.activo = request.form.get("activo") == "1"
    cajero.puede_descuento = request.form.get("puede_descuento") == "1"
    cajero.puede_precio = request.form.get("puede_precio") == "1"
    cajero.puede_cerrar = request.form.get("puede_cerrar") == "1"
    cajero.puede_anular = request.form.get("puede_anular") == "1"
    db_session.commit()
    flash(f"Cajero «{cajero.nombre}» actualizado.", "success")
    return redirect(url_for("pos.cajeros"))


@bp.post("/cajeros/<int:cajero_id>/eliminar")
@login_required
def cajero_eliminar(cajero_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.cajeros"))

    cajero = db_session.get(Cajero, cajero_id)
    if cajero is None:
        abort(404)

    usado = db_session.scalar(
        select(func.count()).select_from(Ticket).where(Ticket.cajero_id == cajero.id)
    ) + db_session.scalar(
        select(func.count()).select_from(Caja).where(Caja.cajero_id == cajero.id)
    )
    if usado:
        # Con historial no se borra: se desactiva para que no pueda entrar.
        cajero.activo = False
        db_session.commit()
        flash(
            f"«{cajero.nombre}» tiene historial, así que se ha desactivado en lugar de borrarlo.",
            "info",
        )
        return redirect(url_for("pos.cajeros"))

    nombre = cajero.nombre
    db_session.delete(cajero)
    db_session.commit()
    flash(f"Cajero «{nombre}» eliminado.", "info")
    return redirect(url_for("pos.cajeros"))


@bp.route("/metodos", methods=["GET", "POST"])
@login_required
def metodos():
    if request.method == "POST":
        if not csrf_ok(request.form.get("csrf_token", "")):
            flash("El formulario ha caducado. Recarga la página.", "error")
            return redirect(url_for("pos.metodos"))

        nombre = (request.form.get("nombre") or "").strip()
        if not nombre:
            flash("El nombre del método de pago es obligatorio.", "error")
            return redirect(url_for("pos.metodos"))
        if len(nombre) > 40:
            flash("Máximo 40 caracteres.", "error")
            return redirect(url_for("pos.metodos"))
        if db_session.scalar(select(MetodoPago).where(MetodoPago.nombre == nombre)):
            flash("Ya existe un método de pago con ese nombre.", "error")
            return redirect(url_for("pos.metodos"))

        db_session.add(
            MetodoPago(
                nombre=nombre,
                es_efectivo=request.form.get("es_efectivo") == "1",
                activo=True,
                created_at=utcnow(),
            )
        )
        db_session.commit()
        flash(f"Método de pago «{nombre}» creado.", "success")
        return redirect(url_for("pos.metodos"))

    metodos_lista = db_session.scalars(
        select(MetodoPago).order_by(MetodoPago.nombre)
    ).all()
    cobros = dict(
        db_session.execute(
            select(Ticket.metodo_pago_id, func.count(Ticket.id))
            .where(Ticket.estado == "cobrado")
            .group_by(Ticket.metodo_pago_id)
        ).all()
    )
    return render_template(
        "pos/metodos.html",
        metodos=metodos_lista,
        cobros=cobros,
        csrf_token=new_csrf(),
    )


@bp.post("/metodos/<int:metodo_id>/editar")
@login_required
def metodo_editar(metodo_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.metodos"))

    metodo = db_session.get(MetodoPago, metodo_id)
    if metodo is None:
        abort(404)

    nombre = (request.form.get("nombre") or "").strip()
    if not nombre or len(nombre) > 40:
        flash("El nombre es obligatorio (máximo 40 caracteres).", "error")
        return redirect(url_for("pos.metodos"))
    duplicado = db_session.scalar(
        select(MetodoPago).where(MetodoPago.nombre == nombre, MetodoPago.id != metodo.id)
    )
    if duplicado:
        flash("Ya existe un método de pago con ese nombre.", "error")
        return redirect(url_for("pos.metodos"))

    metodo.nombre = nombre
    metodo.es_efectivo = request.form.get("es_efectivo") == "1"
    metodo.activo = request.form.get("activo") == "1"
    db_session.commit()
    flash(f"Método «{nombre}» actualizado.", "success")
    return redirect(url_for("pos.metodos"))


@bp.post("/metodos/<int:metodo_id>/eliminar")
@login_required
def metodo_eliminar(metodo_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.metodos"))

    metodo = db_session.get(MetodoPago, metodo_id)
    if metodo is None:
        abort(404)

    en_uso = db_session.scalar(
        select(func.count()).select_from(Ticket).where(Ticket.metodo_pago_id == metodo.id)
    )
    if en_uso:
        metodo.activo = False
        db_session.commit()
        flash(
            f"«{metodo.nombre}» tiene {en_uso} cobro"
            f"{'s' if en_uso != 1 else ''}, así que se ha desactivado en lugar de borrarlo.",
            "info",
        )
        return redirect(url_for("pos.metodos"))

    nombre = metodo.nombre
    db_session.delete(metodo)
    db_session.commit()
    flash(f"Método «{nombre}» eliminado.", "info")
    return redirect(url_for("pos.metodos"))


# ------------------------------------------------------------------ reportes


@bp.get("/reportes")
@login_required
def reportes():
    hoy = utcnow().date()
    try:
        desde = datetime.strptime(request.args.get("desde") or "", "%Y-%m-%d").date()
    except ValueError:
        desde = hoy - timedelta(days=29)
    try:
        hasta = datetime.strptime(request.args.get("hasta") or "", "%Y-%m-%d").date()
    except ValueError:
        hasta = hoy
    if hasta < desde:
        desde, hasta = hasta, desde

    inicio = datetime.combine(desde, datetime.min.time(), tzinfo=timezone.utc)
    fin = datetime.combine(hasta + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)

    # Totales del rango por método de pago.
    por_metodo = db_session.execute(
        select(
            MetodoPago.nombre,
            func.coalesce(func.sum(Ticket.total), 0),
            func.count(Ticket.id),
        )
        .join(Ticket, Ticket.metodo_pago_id == MetodoPago.id)
        .where(Ticket.estado == "cobrado", Ticket.cobrado_at >= inicio, Ticket.cobrado_at < fin)
        .group_by(MetodoPago.id, MetodoPago.nombre)
        .order_by(func.sum(Ticket.total).desc())
    ).all()

    por_cajero = db_session.execute(
        select(
            Cajero.nombre,
            func.coalesce(func.sum(Ticket.total), 0),
            func.count(Ticket.id),
        )
        .join(Ticket, Ticket.cajero_id == Cajero.id)
        .where(Ticket.estado == "cobrado", Ticket.cobrado_at >= inicio, Ticket.cobrado_at < fin)
        .group_by(Cajero.id, Cajero.nombre)
        .order_by(func.sum(Ticket.total).desc())
    ).all()

    totales = db_session.execute(
        select(
            func.count(Ticket.id),
            func.coalesce(func.sum(Ticket.total), 0),
        ).where(Ticket.estado == "cobrado", Ticket.cobrado_at >= inicio,
                Ticket.cobrado_at < fin)
    ).one()

    anulados = db_session.scalar(
        select(func.count(Ticket.id)).where(
            Ticket.estado == "anulado", Ticket.anulado_at >= inicio, Ticket.anulado_at < fin
        )
    )

    return render_template(
        "pos/reportes.html",
        desde=desde,
        hasta=hasta,
        dias=_resumen_dias(desde, hasta),
        por_metodo=[(n, _q(t), c) for n, t, c in por_metodo],
        por_cajero=[(n, _q(t), c) for n, t, c in por_cajero],
        total=_q(totales[1]),
        tickets=totales[0],
        anulados=anulados,
        csrf_token=new_csrf(),
    )


@bp.get("/reportes/<fecha>")
@login_required
def reporte_dia(fecha: str):
    try:
        dia = datetime.strptime(fecha, "%Y-%m-%d").date()
    except ValueError:
        abort(404)

    inicio = datetime.combine(dia, datetime.min.time(), tzinfo=timezone.utc)
    fin = inicio + timedelta(days=1)

    filas = db_session.scalars(
        select(Ticket)
        .where(
            Ticket.estado.in_(("cobrado", "anulado")),
            or_(
                and_(Ticket.cobrado_at >= inicio, Ticket.cobrado_at < fin),
                and_(Ticket.anulado_at >= inicio, Ticket.anulado_at < fin),
            ),
        )
        .order_by(Ticket.cobrado_at.desc(), Ticket.id.desc())
    ).all()

    por_metodo = db_session.execute(
        select(MetodoPago.nombre, func.coalesce(func.sum(Ticket.total), 0),
               func.count(Ticket.id))
        .join(Ticket, Ticket.metodo_pago_id == MetodoPago.id)
        .where(Ticket.estado == "cobrado", Ticket.cobrado_at >= inicio,
               Ticket.cobrado_at < fin)
        .group_by(MetodoPago.id, MetodoPago.nombre)
        .order_by(func.sum(Ticket.total).desc())
    ).all()

    total = sum((t.total for t in filas if t.estado == "cobrado"), Decimal("0"))

    return render_template(
        "pos/reporte_dia.html",
        fecha=fecha,
        tickets=filas,
        por_metodo=[(n, _q(t), c) for n, t, c in por_metodo],
        total=_q(total),
        csrf_token=new_csrf(),
    )


# ------------------------------------------------------------------ API (JSON)


@bp.get("/api/productos")
@login_required
def api_productos():
    q = (request.args.get("q") or "").strip()
    if q:
        like = f"%{q}%"
        stmt = (
            select(Producto)
            .where(
                Producto.disponible_pos.is_(True),
                or_(Producto.nombre.like(like), Producto.codigo_barras.like(like)),
            )
            .order_by(
                # Los códigos exactos van primero (lectores de código de barras).
                func.char_length(Producto.nombre),
                Producto.nombre,
            )
            .limit(30)
        )
    else:
        # Sin búsqueda: el catálogo entero en orden alfabético (rejilla del POS).
        stmt = (
            select(Producto)
            .where(Producto.disponible_pos.is_(True))
            .order_by(Producto.nombre)
            .limit(500)
        )
    productos = db_session.scalars(stmt).all()

    caja = caja_abierta()
    cajero = cajero_actual()
    ticket = _ticket_enCurso(caja, cajero) if (caja and cajero) else None

    return jsonify(
        [
            {
                "id": p.id,
                "nombre": p.nombre,
                "precio": str(p.precio),
                "tipo": p.tipo,
                "rastreo": p.rastreo,
                "codigo": p.codigo_barras or "",
                "foto": p.foto or "",
                "stock": str(_stock_disponible(p, ticket)) if p.rastreo != RASTREO_SERIE
                else str(int(_stock_disponible(p, ticket))),
                "series": [
                    {"id": s.id, "numero": s.numero_serie, "texto": s.variantes_texto}
                    for s in db_session.scalars(
                        select(Serie)
                        .where(Serie.producto_id == p.id, Serie.estado == "disponible")
                        .order_by(Serie.numero_serie)
                        .limit(50)
                    ).all()
                ]
                if p.rastreo == RASTREO_SERIE
                else [],
            }
            for p in productos
        ]
    )


@bp.post("/api/clientes")
@login_required
def api_clientes():
    """Alta rápida de cliente desde el propio pedido (sin salir de la venta)."""
    return alta_rapida_cliente()


# ------------------------------------------------------------- factura
#
# La factura se genera a partir de un ticket ya cobrado. Lleva los mismos
# datos que la factura del sistema actual: empresa, cliente, líneas con IVA,
# base, total y estado de pago. Si el ticket no tiene cliente, la pantalla de
# la factura ofrece seleccionarlo o crearlo (igual que el POS).


def _es_rectificativa(ticket: Ticket) -> bool:
    return bool(ticket.rectifica_ticket_id or (ticket.tipo == "devolucion" and ticket.ticket_original_id))


def _ticket_rectificado(ticket: Ticket) -> Ticket | None:
    tid = ticket.rectifica_ticket_id or (ticket.ticket_original_id if ticket.tipo == "devolucion" else None)
    return db_session.get(Ticket, tid) if tid else None


def _factura_numero(ticket: Ticket) -> str:
    """Número de factura configurable. Fallback: INV/RECT/<año>/<id>."""
    fecha = ticket.cobrado_at or ticket.created_at or utcnow()
    rect = _es_rectificativa(ticket)
    serie = get_ajuste("rectificativa_serie" if rect else "factura_serie")
    fmt = get_ajuste("rectificativa_formato" if rect else "factura_formato")
    ctx = {
        "serie": serie,
        "year": fecha.year,
        "month": f"{fecha.month:02d}",
        "id": ticket.id,
    }
    try:
        return fmt.format(**ctx)
    except Exception:
        prefijo = "RECT" if rect else "INV"
        return f"{prefijo}/{fecha.year}/{ticket.id:05d}"


def _factura_base(ticket: Ticket) -> Decimal:
    """Base imponible: total cobrado menos el IVA que lleva incluido."""
    return (ticket.total - ticket.impuesto_total).quantize(Decimal("0.01"))


def _factura_clientes() -> list:
    return db_session.scalars(
        select(Cliente).order_by(Cliente.nombre.asc()).limit(500)
    ).all()


@bp.get("/ticket/<int:ticket_id>/factura")
@login_required
def factura_imprimir(ticket_id: int):
    """Factura del ticket: imprimible (A4) y enviable por correo.

    Si el ticket no tiene cliente, la página muestra el modal para
    seleccionar o crear uno antes de enseñar la factura.
    """
    fila = db_session.get(Ticket, ticket_id)
    if fila is None:
        abort(404)
    rectificada = _ticket_rectificado(fila)
    rectificativas = db_session.scalars(
        select(Ticket).where(
            Ticket.estado == "cobrado",
            (Ticket.rectifica_ticket_id == fila.id)
            | ((Ticket.ticket_original_id == fila.id) & (Ticket.tipo == "devolucion")),
        ).order_by(Ticket.id.desc())
    ).all() if not _es_rectificativa(fila) else []
    return render_template(
        "pos/factura.html",
        ticket=fila,
        empresa=empresa_actual(),
        numero=_factura_numero(fila),
        base=_factura_base(fila),
        clientes=_factura_clientes(),
        csrf_token=new_csrf(),
        correo=request.args.get("correo") or "",
        enviado=request.args.get("enviado") or "",
        error_envio=request.args.get("error") or "",
        es_rectificativa=_es_rectificativa(fila),
        ticket_rectificado=rectificada,
        numero_rectificada=_factura_numero(rectificada) if rectificada else "",
        rectificativas=rectificativas,
    )


@bp.post("/ticket/<int:ticket_id>/cliente")
@login_required
def factura_cliente(ticket_id: int):
    """Asocia un cliente al ticket desde la pantalla de la factura."""
    fila = db_session.get(Ticket, ticket_id)
    if fila is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página.", "error")
        return redirect(url_for("pos.factura_imprimir", ticket_id=fila.id))

    cliente_id = int(request.form.get("cliente_id") or 0)
    cliente = db_session.get(Cliente, cliente_id) if cliente_id else None
    fila.cliente_id = cliente.id if cliente else None
    db_session.commit()
    return redirect(url_for("pos.factura_imprimir", ticket_id=fila.id, cliente=1))


@bp.get("/ticket/<int:ticket_id>/factura.pdf")
@login_required
def factura_pdf(ticket_id: int):
    """Factura en PDF (A4): se imprime sin los encabezados del navegador."""
    fila = db_session.get(Ticket, ticket_id)
    if fila is None:
        abort(404)
    if fila.cliente is None:
        # Sin cliente no hay factura: se va a la página para escoger uno.
        return redirect(url_for("pos.factura_imprimir", ticket_id=fila.id))
    rectificada = _ticket_rectificado(fila)
    pdf = bytes(
        generar_pdf(
            fila,
            _factura_numero(fila),
            _factura_base(fila),
            es_rectificativa=_es_rectificativa(fila),
            ticket_rectificado=rectificada,
            numero_rectificada=_factura_numero(rectificada) if rectificada else "",
        )
    )
    return Response(
        pdf,
        mimetype="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="factura-{_factura_numero(fila)}.pdf"'
        },
    )


@bp.post("/ticket/<int:ticket_id>/factura/correo")
@login_required
def factura_enviar(ticket_id: int):
    """Envía la factura por correo a la dirección indicada."""
    fila = db_session.get(Ticket, ticket_id)
    if fila is None:
        abort(404)
    destino = (request.form.get("correo") or "").strip()
    ajax = request.form.get("ajax") == "1"

    def _volver(error: str = "", enviado: str = ""):
        if ajax:
            if error:
                return jsonify(ok=False, error=error), 400
            return jsonify(ok=True, enviado=enviado)
        return redirect(
            url_for(
                "pos.factura_imprimir",
                ticket_id=fila.id,
                correo=destino,
                enviado=enviado,
                error=error,
            )
        )

    if not csrf_ok(request.form.get("csrf_token", "")):
        return _volver("El formulario ha caducado. Recarga la página.")
    if not correo_valido(destino):
        return _volver("Escribe un correo electrónico válido.")
    if fila.cliente is None:
        return _volver("La factura necesita un cliente: seleccióna o crea uno.")

    try:
        rectificada = _ticket_rectificado(fila)
        enviar_factura(
            fila,
            destino,
            _factura_numero(fila),
            _factura_base(fila),
            pdf=generar_pdf(
                fila,
                _factura_numero(fila),
                _factura_base(fila),
                es_rectificativa=_es_rectificativa(fila),
                ticket_rectificado=rectificada,
                numero_rectificada=_factura_numero(rectificada) if rectificada else "",
            ),
            es_rectificativa=_es_rectificativa(fila),
            ticket_rectificado=rectificada,
            numero_rectificada=_factura_numero(rectificada) if rectificada else "",
        )
    except Exception as exc:  # noqa: BLE001 - se registra y se avisa abajo
        current_app.logger.exception("No se pudo enviar la factura %s", fila.id)
        current_app.logger.error("Detalle del error de envío: %s", exc)
        return _volver("No se pudo enviar la factura. Inténtalo de nuevo.")

    return _volver(enviado=destino)


# ------------------------------------------------------------- cobros (historial)

@bp.get("/api/cobros")
@login_required
def api_cobros():
    """Lista de cobros (tickets cobrados/anulados), todos los días, orden cronológico desc."""
    filas = db_session.scalars(
        select(Ticket)
        .where(Ticket.estado.in_(("cobrado", "anulado")))
        .order_by(
            func.coalesce(Ticket.cobrado_at, Ticket.anulado_at, Ticket.created_at).desc(),
            Ticket.id.desc(),
        )
        .limit(500)
    ).all()

    def _fdt(dt):
        if not dt:
            return ""
        try:
            return as_utc(dt).strftime("%d/%m/%Y %H:%M")
        except Exception:
            return str(dt)

    datos = []
    for t in filas:
        cliente = t.cliente
        datos.append(
            {
                "id": t.id,
                "numero": t.numero,
                "estado": t.estado,
                "total": str(t.total),
                "metodo_id": t.metodo_pago_id,
                "metodo": t.metodo_pago.nombre if t.metodo_pago else "",
                "cliente_id": t.cliente_id,
                "cliente": cliente.nombre if cliente else "",
                "cliente_correo": (cliente.correo if cliente and cliente.correo else ""),
                "caja_id": t.caja_id,
                "cajero": t.cajero.nombre if t.cajero else "",
                "fecha": _fdt(t.cobrado_at or t.anulado_at or t.created_at),
                "cobrado_at": _fdt(t.cobrado_at),
                "anulado_at": _fdt(t.anulado_at),
                "entregado": str(t.entregado) if t.entregado is not None else "",
                "cambio": str(t.cambio) if t.cambio is not None else "",
                "motivo_anulacion": t.motivo_anulacion or "",
            }
        )
    return jsonify(ok=True, cobros=datos)


@bp.post("/ticket/<int:ticket_id>/metodo")
@login_required
def ticket_cambiar_metodo(ticket_id: int):
    ajax = request.form.get("ajax") == "1"

    def _resp(ok, error="", **extra):
        if ajax:
            if not ok:
                return jsonify(ok=False, error=error), 400
            return jsonify(ok=True, **extra)
        if not ok:
            flash(error, "error")
        return redirect(url_for("pos.ticket", ticket_id=ticket_id))

    if not csrf_ok(request.form.get("csrf_token", "")):
        return _resp(False, "El formulario ha caducado. Recarga la página.")

    fila = db_session.get(Ticket, ticket_id)
    if fila is None:
        abort(404)
    if fila.estado != "cobrado":
        return _resp(False, "Solo se puede cambiar el método de pago de tickets cobrados.")

    metodo = db_session.get(MetodoPago, int(request.form.get("metodo_pago_id") or 0))
    if metodo is None or not metodo.activo:
        return _resp(False, "Elige un método de pago válido.")

    fila.metodo_pago_id = metodo.id
    if metodo.es_efectivo:
        if fila.entregado is None:
            fila.entregado = _q(fila.total)
            fila.cambio = _q(Decimal("0"))
    else:
        fila.entregado = None
        fila.cambio = None
    db_session.commit()

    if ajax:
        return jsonify(
            ok=True,
            metodo_id=metodo.id,
            metodo=metodo.nombre,
            es_efectivo=bool(metodo.es_efectivo),
        )
    flash(f"Método de pago de {fila.numero} actualizado.", "success")
    return redirect(url_for("pos.ticket", ticket_id=fila.id))
