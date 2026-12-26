"""Módulo CRM: gestión de clientes y vista 360º (datos, reparaciones, ventas, antivirus)."""

import json
from decimal import Decimal

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from .db import db_session
from .decorators import login_required
from . import filtros as af
from .models import (
    Antivirus,
    Cliente,
    LineaTicket,
    Reparacion,
    Ticket,
    REPARACION_ESTADO_ETIQUETAS,
    utcnow,
)
from .session import csrf_ok, new_csrf, safe_next
from .validators import error_correo, error_dni_nie, normalizar_correo, normalizar_documento

bp = Blueprint("crm", __name__, url_prefix="/crm")

AV_ESTADO_ETIQUETAS = {
    "pendiente": "Pendiente",
    "activo": "Activo",
    "cancelado": "Cancelado",
}

TICKET_ESTADO_ETIQUETAS = {
    "abierto": "En curso",
    "cobrado": "Cobrado",
    "anulado": "Anulado",
}

# Campos de texto del formulario (el resto se trata aparte).
CAMPOS = ("nombre", "direccion", "codigo_postal", "dni", "telefono", "correo", "notas_internas")
LONGITUDES = {"nombre": 120, "direccion": 255, "codigo_postal": 10, "dni": 20, "telefono": 30, "correo": 120}

AF_UI = [
    {"key": "nombre", "label": "Nombre", "type": "text"},
    {"key": "dni", "label": "DNI / NIF", "type": "text"},
    {"key": "correo", "label": "Correo", "type": "text"},
    {"key": "telefono", "label": "Teléfono", "type": "text"},
    {"key": "direccion", "label": "Dirección", "type": "text"},
    {"key": "codigo_postal", "label": "Código postal", "type": "text"},
    {"key": "notas_internas", "label": "Notas internas", "type": "text"},
    {"key": "acepta_comunicaciones", "label": "Acepta comunicaciones", "type": "bool"},
]

AF_CAMPOS = {
    "nombre": {"expr": Cliente.nombre, "type": "text"},
    "dni": {"expr": Cliente.dni, "type": "text"},
    "correo": {"expr": Cliente.correo, "type": "text"},
    "telefono": {"expr": Cliente.telefono, "type": "text"},
    "direccion": {"expr": Cliente.direccion, "type": "text"},
    "codigo_postal": {"expr": Cliente.codigo_postal, "type": "text"},
    "notas_internas": {"expr": Cliente.notas_internas, "type": "text"},
    "acepta_comunicaciones": {"expr": Cliente.acepta_comunicaciones, "type": "bool"},
}


def _leer_formulario() -> dict:
    datos = {campo: (request.form.get(campo) or "").strip() for campo in CAMPOS}
    # Checkbox: el hidden "0" viaja siempre; si llega marcado, el último valor
    # ("1") manda. Si no llega ninguno (API, importación...), por defecto sí.
    valores = request.form.getlist("acepta_comunicaciones")
    datos["acepta_comunicaciones"] = True if not valores else valores[-1] in ("1", "on", "true")
    # Normalización básica (el correo y el documento se validan en _validar)
    if datos.get("correo"):
        datos["correo"] = normalizar_correo(datos["correo"])
    if datos.get("dni"):
        datos["dni"] = normalizar_documento(datos["dni"])
    return datos


def _validar(datos: dict) -> dict:
    errores: dict[str, str] = {}

    # Normaliza correo y documento para validar y guardar de forma consistente.
    if "correo" in datos:
        datos["correo"] = normalizar_correo(datos.get("correo", ""))
    if "dni" in datos:
        datos["dni"] = normalizar_documento(datos.get("dni", ""))

    if not datos["nombre"]:
        errores["nombre"] = "El nombre es obligatorio."
    elif len(datos["nombre"]) > LONGITUDES["nombre"]:
        errores["nombre"] = f"Máximo {LONGITUDES['nombre']} caracteres."

    correo = datos.get("correo", "")
    if len(correo) > LONGITUDES["correo"]:
        errores["correo"] = f"Máximo {LONGITUDES['correo']} caracteres."
    else:
        err = error_correo(correo)
        if err:
            errores["correo"] = err

    dni = datos.get("dni", "")
    if len(dni) > LONGITUDES["dni"]:
        errores["dni"] = f"Máximo {LONGITUDES['dni']} caracteres."
    else:
        err = error_dni_nie(dni)
        if err:
            errores["dni"] = err

    for campo in ("direccion", "codigo_postal", "telefono"):
        if len(datos[campo]) > LONGITUDES[campo]:
            errores[campo] = f"Máximo {LONGITUDES[campo]} caracteres."

    return errores


def _formulario(titulo: str, boton: str, datos: dict, errores: dict, volver: str | None = None):
    return render_template(
        "crm/formulario.html",
        titulo=titulo,
        boton=boton,
        datos=datos,
        errores=errores,
        volver=volver,
        csrf_token=new_csrf(),
    )


def alta_rapida_cliente():
    """Crea un cliente desde el formulario rápido (POS y Reparaciones).

    Comparte validación con el formulario normal del CRM. Devuelve JSON.
    """
    if not csrf_ok(request.form.get("csrf_token", "")):
        return jsonify(ok=False, error="Formulario caducado, recarga la página."), 400

    datos = _leer_formulario()
    errores = _validar(datos)
    # En el alta rápida desde Reparaciones el código postal es obligatorio.
    if request.form.get("origen") == "reparacion" and not datos.get("codigo_postal"):
        errores["codigo_postal"] = "El código postal es obligatorio."
    if errores:
        return jsonify(ok=False, error=list(errores.values())[0], campos=errores), 422

    cliente = Cliente(
        nombre=datos["nombre"],
        direccion=datos["direccion"] or None,
        codigo_postal=datos["codigo_postal"] or None,
        dni=datos["dni"] or None,
        telefono=datos["telefono"] or None,
        correo=datos["correo"] or None,
        acepta_comunicaciones=datos["acepta_comunicaciones"],
        notas_internas=datos["notas_internas"] or None,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db_session.add(cliente)
    db_session.commit()
    return jsonify(ok=True, id=cliente.id, nombre=cliente.nombre)


@bp.get("/")
@login_required
def lista():
    match, reglas = af.parsear(request.args)
    stmt = select(Cliente).order_by(Cliente.nombre.asc(), Cliente.id.asc())
    stmt, n_aplicados = af.aplicar(stmt, AF_CAMPOS, match, reglas)

    por_pagina = 50
    try:
        pagina = max(1, int(request.args.get("page", 1)))
    except (TypeError, ValueError):
        pagina = 1
    total = db_session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    total_paginas = max(1, (total + por_pagina - 1) // por_pagina)
    pagina = min(pagina, total_paginas)
    clientes = db_session.scalars(
        stmt.offset((pagina - 1) * por_pagina).limit(por_pagina)
    ).all()

    def url_pagina(p: int) -> str:
        args = request.args.to_dict(flat=True)
        if p <= 1:
            args.pop("page", None)
        else:
            args["page"] = p
        return url_for("crm.lista", **args)

    return render_template(
        "crm/lista.html",
        clientes=clientes,
        total=total,
        pagina=pagina,
        total_paginas=total_paginas,
        url_pagina_anterior=url_pagina(pagina - 1) if pagina > 1 else None,
        url_pagina_siguiente=url_pagina(pagina + 1) if pagina < total_paginas else None,
        af_match=match,
        af_rules=af.serializar(reglas),
        af_rules_count=n_aplicados,
        af_config_json=json.dumps(AF_UI, ensure_ascii=False),
        csrf_token=new_csrf(),
    )


@bp.route("/nuevo", methods=["GET", "POST"])
@login_required
def nuevo():
    if request.method == "GET":
        datos = {"nombre": "", "direccion": "", "codigo_postal": "", "dni": "", "telefono": "",
                 "correo": "", "notas_internas": "", "acepta_comunicaciones": True}
        return _formulario("Nuevo cliente", "Crear cliente", datos, {})

    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("crm.nuevo"))

    datos = _leer_formulario()
    errores = _validar(datos)
    if errores:
        return _formulario("Nuevo cliente", "Crear cliente", datos, errores), 422

    cliente = Cliente(
        nombre=datos["nombre"],
        direccion=datos["direccion"] or None,
        codigo_postal=datos["codigo_postal"] or None,
        dni=datos["dni"] or None,
        telefono=datos["telefono"] or None,
        correo=datos["correo"] or None,
        acepta_comunicaciones=datos["acepta_comunicaciones"],
        notas_internas=datos["notas_internas"] or None,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db_session.add(cliente)
    db_session.commit()
    flash(f"Cliente «{datos['nombre']}» creado correctamente.", "success")
    return redirect(url_for("crm.lista"))


@bp.route("/<int:cliente_id>/editar", methods=["GET", "POST"])
@login_required
def editar(cliente_id: int):
    cliente = db_session.get(Cliente, cliente_id)
    if cliente is None:
        abort(404)

    # Volver a la ficha de reparación (u otra página) al terminar.
    volver = safe_next(request.args.get("volver"))

    if request.method == "GET":
        datos = {campo: getattr(cliente, campo) or "" for campo in CAMPOS}
        datos["acepta_comunicaciones"] = cliente.acepta_comunicaciones
        return _formulario("Editar cliente", "Guardar cambios", datos, {}, volver)

    es_ajax = request.headers.get("X-Requested-With") == "fetch"
    if not csrf_ok(request.form.get("csrf_token", "")):
        if es_ajax:
            return jsonify(ok=False, error="Formulario caducado"), 400
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("crm.editar", cliente_id=cliente.id, volver=volver) if volver
                        else url_for("crm.editar", cliente_id=cliente.id))

    datos = _leer_formulario()
    errores = _validar(datos)
    if errores:
        if es_ajax:
            return jsonify(ok=False, errores=errores), 422
        return _formulario("Editar cliente", "Guardar cambios", datos, errores, volver), 422

    for campo in CAMPOS:
        setattr(cliente, campo, datos[campo] or None)
    cliente.acepta_comunicaciones = datos["acepta_comunicaciones"]
    cliente.updated_at = utcnow()
    db_session.commit()

    if es_ajax:
        return jsonify(ok=True)
    flash(f"Cliente «{cliente.nombre}» actualizado.", "success")
    return redirect(volver or url_for("crm.lista"))


@bp.post("/<int:cliente_id>/eliminar")
@login_required
def eliminar(cliente_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida: recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("crm.lista"))

    cliente = db_session.get(Cliente, cliente_id)
    if cliente is None:
        abort(404)

    nombre = cliente.nombre
    try:
        db_session.delete(cliente)
        db_session.commit()
    except IntegrityError:
        db_session.rollback()
        flash(
            f"No se puede eliminar «{nombre}»: tiene reparaciones, tickets u otros "
            "datos asociados. Corrige o reasigna esos datos primero.",
            "error",
        )
        return redirect(url_for("crm.lista"))
    flash(f"Cliente «{nombre}» eliminado.", "info")
    return redirect(url_for("crm.lista"))


@bp.get("/cliente/<int:cliente_id>")
@login_required
def cliente(cliente_id: int):
    c = db_session.get(Cliente, cliente_id)
    if c is None:
        abort(404)

    reparaciones = db_session.scalars(
        select(Reparacion)
        .where(Reparacion.cliente_id == cliente_id)
        .options(
            selectinload(Reparacion.dispositivo),
            selectinload(Reparacion.tecnico),
            selectinload(Reparacion.ticket),
        )
        .order_by(Reparacion.id.desc())
    ).all()

    antivirus = db_session.scalars(
        select(Antivirus)
        .where(Antivirus.cliente_id == cliente_id)
        .options(
            selectinload(Antivirus.producto),
            selectinload(Antivirus.ticket),
        )
        .order_by(Antivirus.id.desc())
    ).all()

    tickets = db_session.scalars(
        select(Ticket)
        .where(Ticket.cliente_id == cliente_id)
        .options(
            selectinload(Ticket.metodo_pago),
            selectinload(Ticket.cajero),
            selectinload(Ticket.lineas).selectinload(LineaTicket.producto),
            selectinload(Ticket.lineas).selectinload(LineaTicket.serie),
        )
        .order_by(func.coalesce(Ticket.cobrado_at, Ticket.anulado_at, Ticket.created_at).desc(), Ticket.id.desc())
    ).all()

    total_cobrado = sum(
        (t.total for t in tickets if t.estado == "cobrado"),
        Decimal("0"),
    )
    tickets_cobrados = [t for t in tickets if t.estado == "cobrado"]

    return render_template(
        "crm/cliente.html",
        cliente=c,
        reparaciones=reparaciones,
        antivirus=antivirus,
        tickets=tickets,
        total_cobrado=total_cobrado,
        tickets_cobrados_count=len(tickets_cobrados),
        rep_estado_etiquetas=REPARACION_ESTADO_ETIQUETAS,
        av_estado_etiquetas=AV_ESTADO_ETIQUETAS,
        ticket_estado_etiquetas=TICKET_ESTADO_ETIQUETAS,
        csrf_token=new_csrf(),
    )
