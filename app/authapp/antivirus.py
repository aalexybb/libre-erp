"""Módulo Antivirus: licencias/ventas de antivirus con cobro y vigencia anual."""

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from flask import (
    Blueprint,
    abort,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from sqlalchemy import select

from .db import db_session
from .decorators import login_required
from . import filtros as af
from .models import (
    Antivirus,
    Cliente,
    LineaTicket,
    MetodoPago,
    Producto,
    Ticket,
    utcnow,
)
from .pos import caja_abierta, cajero_actual
from .session import csrf_ok, new_csrf
from .validators import error_imei, normalizar_imei

bp = Blueprint("antivirus", __name__, url_prefix="/antivirus")

ESTADOS = ("pendiente", "activo", "cancelado")
ESTADO_ETIQUETAS = {
    "pendiente": "Pendiente",
    "activo": "Activo",
    "cancelado": "Cancelado",
}


def _clientes():
    return db_session.scalars(select(Cliente).order_by(Cliente.nombre.asc())).all()


def _productos_antivirus():
    return db_session.scalars(
        select(Producto)
        .where(Producto.disponible_antivirus.is_(True))
        .order_by(Producto.nombre.asc())
    ).all()


def _parse_precio(valor: str):
    """Devuelve Decimal. Lanza ValueError si no es válido."""
    valor = (valor or "").strip().replace(",", ".")
    if not valor:
        raise ValueError("El precio es obligatorio.")
    try:
        numero = Decimal(valor)
    except InvalidOperation:
        raise ValueError("El precio no es un número válido.")
    if numero < 0:
        raise ValueError("El precio no puede ser negativo.")
    return numero.quantize(Decimal("0.01"))


def _af_config_ui():
    estado_choices = [[e, ESTADO_ETIQUETAS.get(e, e)] for e in ESTADOS]
    return [
        {"key": "cliente_nombre", "label": "Cliente (nombre)", "type": "text"},
        {"key": "cliente_dni", "label": "Cliente (DNI/NIF)", "type": "text"},
        {"key": "cliente_telefono", "label": "Cliente (teléfono)", "type": "text"},
        {"key": "cliente_correo", "label": "Cliente (correo)", "type": "text"},
        {"key": "producto", "label": "Producto antivirus", "type": "text"},
        {"key": "modelo_movil", "label": "Modelo del móvil", "type": "text"},
        {"key": "imei_movil", "label": "IMEI", "type": "text"},
        {"key": "notas", "label": "Notas", "type": "text"},
        {"key": "precio", "label": "Precio (€)", "type": "number"},
        {"key": "estado", "label": "Estado", "type": "choice", "choices": estado_choices},
        {"key": "fecha_creacion", "label": "Fecha de creación", "type": "date"},
        {"key": "fecha_inicio", "label": "Fecha de inicio", "type": "date"},
        {"key": "fecha_vencimiento", "label": "Fecha de vencimiento", "type": "date"},
    ]


AF_CAMPOS = {
    "cliente_nombre": {"expr": Cliente.nombre, "type": "text"},
    "cliente_dni": {"expr": Cliente.dni, "type": "text"},
    "cliente_telefono": {"expr": Cliente.telefono, "type": "text"},
    "cliente_correo": {"expr": Cliente.correo, "type": "text"},
    "producto": {"expr": Producto.nombre, "type": "text"},
    "modelo_movil": {"expr": Antivirus.modelo_movil, "type": "text"},
    "imei_movil": {"expr": Antivirus.imei_movil, "type": "text"},
    "notas": {"expr": Antivirus.notas, "type": "text"},
    "precio": {"expr": Antivirus.precio, "type": "number"},
    "estado": {"expr": Antivirus.estado, "type": "choice"},
    "fecha_creacion": {"expr": Antivirus.created_at, "type": "date"},
    "fecha_inicio": {"expr": Antivirus.fecha_inicio, "type": "date"},
    "fecha_vencimiento": {"expr": Antivirus.fecha_vencimiento, "type": "date"},
}


@bp.get("/")
@login_required
def lista():
    match, reglas = af.parsear(request.args)
    stmt = (
        select(Antivirus)
        .join(Cliente, Antivirus.cliente_id == Cliente.id)
        .join(Producto, Antivirus.producto_id == Producto.id)
        .order_by(Antivirus.id.desc())
    )
    stmt, n_aplicados = af.aplicar(stmt, AF_CAMPOS, match, reglas)
    registros = db_session.scalars(stmt).unique().all()
    return render_template(
        "antivirus/lista.html",
        registros=registros,
        af_match=match,
        af_rules=af.serializar(reglas),
        af_rules_count=n_aplicados,
        af_config_json=json.dumps(_af_config_ui(), ensure_ascii=False),
        estados=ESTADOS,
        estado_etiquetas=ESTADO_ETIQUETAS,
        csrf_token=new_csrf(),
    )


@bp.route("/nueva", methods=["GET", "POST"])
@login_required
def nueva():
    if request.method == "GET":
        datos = {
            "cliente_id": "", "producto_id": "", "modelo_movil": "",
            "imei_movil": "", "precio": "", "notas": "",
        }
        return render_template(
            "antivirus/nueva.html",
            datos=datos,
            errores={},
            clientes=_clientes(),
            productos=_productos_antivirus(),
            csrf_token=new_csrf(),
        )

    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("antivirus.nueva"))

    datos = {
        "cliente_id": (request.form.get("cliente_id") or "").strip(),
        "producto_id": (request.form.get("producto_id") or "").strip(),
        "modelo_movil": (request.form.get("modelo_movil") or "").strip(),
        "imei_movil": normalizar_imei(request.form.get("imei_movil") or ""),
        "precio": (request.form.get("precio") or "").strip(),
        "notas": (request.form.get("notas") or "").strip(),
    }

    errores = {}
    if not datos["cliente_id"]:
        errores["cliente_id"] = "Selecciona un cliente."
    if not datos["producto_id"]:
        errores["producto_id"] = "Selecciona un producto antivirus."
    if not datos["modelo_movil"]:
        errores["modelo_movil"] = "El modelo del móvil es obligatorio."
    elif len(datos["modelo_movil"]) > 120:
        errores["modelo_movil"] = "Máximo 120 caracteres."
    err_imei = error_imei(datos["imei_movil"])
    if err_imei:
        errores["imei_movil"] = err_imei
    precio = None
    try:
        precio = _parse_precio(datos["precio"])
    except ValueError as exc:
        errores["precio"] = str(exc)

    if errores:
        return render_template(
            "antivirus/nueva.html",
            datos=datos,
            errores=errores,
            clientes=_clientes(),
            productos=_productos_antivirus(),
            csrf_token=new_csrf(),
        ), 422

    cliente = db_session.get(Cliente, int(datos["cliente_id"]))
    if cliente is None:
        flash("El cliente seleccionado no existe.", "error")
        return redirect(url_for("antivirus.nueva"))
    producto = db_session.get(Producto, int(datos["producto_id"]))
    if producto is None or not producto.disponible_antivirus:
        flash("El producto antivirus seleccionado no es válido.", "error")
        return redirect(url_for("antivirus.nueva"))

    av = Antivirus(
        cliente_id=cliente.id,
        producto_id=producto.id,
        modelo_movil=datos["modelo_movil"],
        imei_movil=datos["imei_movil"] or None,
        precio=precio,
        notas=datos["notas"] or None,
        estado="pendiente",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db_session.add(av)
    db_session.commit()
    flash(f"Antivirus {av.numero} creado (pendiente de cobro).", "success")
    return redirect(url_for("antivirus.ficha", antivirus_id=av.id))


@bp.get("/<int:antivirus_id>")
@login_required
def ficha(antivirus_id: int):
    av = db_session.get(Antivirus, antivirus_id)
    if av is None:
        abort(404)
    return _render_ficha(av)


def _render_ficha(av, errores=None, status=200):
    return render_template(
        "antivirus/ficha.html",
        av=av,
        errores=errores or {},
        estados=ESTADOS,
        estado_etiquetas=ESTADO_ETIQUETAS,
        csrf_token=new_csrf(),
    ), status


@bp.post("/<int:antivirus_id>/guardar")
@login_required
def guardar(antivirus_id: int):
    av = db_session.get(Antivirus, antivirus_id)
    if av is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("antivirus.ficha", antivirus_id=av.id))
    if av.estado != "pendiente":
        flash("Solo se puede editar un antivirus pendiente de cobro.", "error")
        return redirect(url_for("antivirus.ficha", antivirus_id=av.id))

    errores = {}
    modelo_movil = (request.form.get("modelo_movil") or "").strip()
    imei_movil = normalizar_imei(request.form.get("imei_movil") or "")
    precio_raw = (request.form.get("precio") or "").strip()
    notas = (request.form.get("notas") or "").strip()

    if not modelo_movil:
        errores["modelo_movil"] = "El modelo del móvil es obligatorio."
    elif len(modelo_movil) > 120:
        errores["modelo_movil"] = "Máximo 120 caracteres."
    err_imei = error_imei(imei_movil)
    if err_imei:
        errores["imei_movil"] = err_imei

    try:
        precio = _parse_precio(precio_raw)
    except ValueError as exc:
        precio = av.precio
        errores["precio"] = str(exc)

    if errores:
        db_session.rollback()
        av = db_session.get(Antivirus, antivirus_id)
        av.modelo_movil = modelo_movil
        av.imei_movil = imei_movil or None
        if "precio" not in errores:
            av.precio = precio
        av.notas = notas or None
        return render_template(
            "antivirus/ficha.html",
            av=av,
            errores=errores,
            estados=ESTADOS,
            estado_etiquetas=ESTADO_ETIQUETAS,
            csrf_token=new_csrf(),
        ), 422

    av.modelo_movil = modelo_movil
    av.imei_movil = imei_movil or None
    av.precio = precio
    av.notas = notas or None
    av.updated_at = utcnow()
    db_session.commit()
    flash("Cambios guardados.", "success")
    return redirect(url_for("antivirus.ficha", antivirus_id=av.id))


@bp.post("/<int:antivirus_id>/cobrar")
@login_required
def cobrar(antivirus_id: int):
    av = db_session.get(Antivirus, antivirus_id)
    if av is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("antivirus.ficha", antivirus_id=av.id))
    if av.estado != "pendiente":
        flash("Solo se puede cobrar un antivirus pendiente.", "error")
        return redirect(url_for("antivirus.ficha", antivirus_id=av.id))

    # Guardar datos editables si vienen en el formulario
    if "modelo_movil" in request.form:
        modelo_movil = (request.form.get("modelo_movil") or "").strip()
        if not modelo_movil:
            flash("El modelo del móvil es obligatorio.", "error")
            return redirect(url_for("antivirus.ficha", antivirus_id=av.id))
        if len(modelo_movil) > 120:
            flash("El modelo del móvil es demasiado largo.", "error")
            return redirect(url_for("antivirus.ficha", antivirus_id=av.id))
        av.modelo_movil = modelo_movil
    if "imei_movil" in request.form:
        imei_movil = normalizar_imei(request.form.get("imei_movil") or "")
        err_imei = error_imei(imei_movil)
        if err_imei:
            flash(err_imei, "error")
            return redirect(url_for("antivirus.ficha", antivirus_id=av.id))
        av.imei_movil = imei_movil or None
    if "precio" in request.form:
        try:
            av.precio = _parse_precio(request.form.get("precio") or "")
        except ValueError:
            flash("El precio no es válido.", "error")
            return redirect(url_for("antivirus.ficha", antivirus_id=av.id))
    av.notas = (request.form.get("notas") or "").strip() or av.notas

    pago_metodo = (request.form.get("pago_metodo") or "").strip()
    if pago_metodo not in ("tarjeta", "efectivo"):
        flash("Selecciona el método de pago (tarjeta o efectivo).", "error")
        return redirect(url_for("antivirus.ficha", antivirus_id=av.id))

    total_cobro = av.precio.quantize(Decimal("0.01"))
    pago_entregado = None
    cambio = None
    if pago_metodo == "efectivo":
        raw = (request.form.get("pago_entregado") or "").strip().replace(",", ".")
        if not raw:
            flash("Indica cuánto entrega el cliente en efectivo.", "error")
            return redirect(url_for("antivirus.ficha", antivirus_id=av.id))
        try:
            pago_entregado = Decimal(raw).quantize(Decimal("0.01"))
        except InvalidOperation:
            flash("El importe entregado no es válido.", "error")
            return redirect(url_for("antivirus.ficha", antivirus_id=av.id))
        if pago_entregado < total_cobro:
            flash("El importe entregado es inferior al total a cobrar.", "error")
            return redirect(url_for("antivirus.ficha", antivirus_id=av.id))
        cambio = (pago_entregado - total_cobro).quantize(Decimal("0.01"))

    caja = caja_abierta()
    cajero = cajero_actual()
    if caja is None or cajero is None:
        flash(
            "Para registrar el cobro debes tener la caja abierta y un cajero identificado en el POS.",
            "error",
        )
        return redirect(url_for("antivirus.ficha", antivirus_id=av.id))

    nombre_metodo = "Efectivo" if pago_metodo == "efectivo" else "Tarjeta"
    metodo = db_session.scalar(
        select(MetodoPago).where(MetodoPago.nombre == nombre_metodo, MetodoPago.activo.is_(True))
    ) or db_session.scalar(select(MetodoPago).where(MetodoPago.nombre == nombre_metodo))
    if metodo is None:
        flash(f"No existe el método de pago «{nombre_metodo}» en el POS.", "error")
        return redirect(url_for("antivirus.ficha", antivirus_id=av.id))

    producto = av.producto
    if producto is None:
        flash("El producto antivirus no está disponible.", "error")
        return redirect(url_for("antivirus.ficha", antivirus_id=av.id))

    ahora = utcnow()
    ticket = Ticket(
        caja_id=caja.id,
        cajero_id=cajero.id,
        cliente_id=av.cliente_id,
        estado="cobrado",
        metodo_pago_id=metodo.id,
        entregado=pago_entregado,
        cambio=cambio,
        subtotal=Decimal("0"),
        descuento_total=Decimal("0"),
        impuesto_total=Decimal("0"),
        total=Decimal("0"),
        created_at=ahora,
        cobrado_at=ahora,
    )
    db_session.add(ticket)
    db_session.flush()

    linea = LineaTicket(
        ticket_id=ticket.id,
        producto_id=producto.id,
        descripcion=producto.nombre,
        cantidad=Decimal("1.000"),
        precio_original=total_cobro,
        precio_unitario=total_cobro,
        descuento_pct=Decimal("0.00"),
        impuesto_pct=producto.impuesto.porcentaje if producto.impuesto else Decimal("0.00"),
        total=Decimal("0.00"),
    )
    linea.recalcular()
    db_session.add(linea)
    db_session.flush()
    db_session.expire(ticket, ["lineas"])

    if producto.rastreo != "serie":
        producto.stock = Decimal(producto.stock or 0) - linea.cantidad

    ticket.recalcular()

    av.pago_metodo = pago_metodo
    av.pago_entregado = pago_entregado
    av.ticket_id = ticket.id
    av.estado = "activo"
    av.fecha_inicio = ahora
    av.fecha_vencimiento = ahora + timedelta(days=365)
    av.updated_at = ahora
    db_session.commit()

    flash(
        f"Antivirus {av.numero} cobrado (ticket {ticket.numero}, {total_cobro} €). Activo hasta {av.fecha_vencimiento.strftime('%d/%m/%Y')}.",
        "success",
    )
    return redirect(url_for("antivirus.ficha", antivirus_id=av.id))


@bp.post("/<int:antivirus_id>/cancelar")
@login_required
def cancelar(antivirus_id: int):
    av = db_session.get(Antivirus, antivirus_id)
    if av is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("antivirus.ficha", antivirus_id=av.id))
    if av.estado == "cancelado":
        return redirect(url_for("antivirus.ficha", antivirus_id=av.id))
    av.estado = "cancelado"
    av.updated_at = utcnow()
    db_session.commit()
    flash(f"Antivirus {av.numero} cancelado.", "info")
    return redirect(url_for("antivirus.ficha", antivirus_id=av.id))
