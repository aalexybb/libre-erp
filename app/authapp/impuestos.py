"""Módulo Impuestos: catálogo reutilizable de impuestos de ventas.

Cada producto apunta a un impuesto de esta tabla (%, normativa: REBU,
general, exento...), de modo que se puede crear uno nuevo y reutilizarlo.
"""

from decimal import Decimal, InvalidOperation

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy import func, select

from .db import db_session
from .decorators import login_required
from .models import Impuesto, Producto, utcnow
from .session import csrf_ok, new_csrf

bp = Blueprint("impuestos", __name__, url_prefix="/impuestos")

NORMATIVAS = ("General", "REBU", "Exento", "Simplificado", "Otra")
LONG_NOMBRE = 60


def _leer_formulario() -> dict:
    f = request.form
    valores = f.getlist("activo")
    return {
        "nombre": (f.get("nombre") or "").strip(),
        "porcentaje": (f.get("porcentaje") or "").strip().replace(" ", "").replace(",", "."),
        "normativa": (f.get("normativa") or "").strip(),
        # Oculto 0 + checkbox: por defecto sí, y se puede desmarcar.
        "activo": True if not valores else valores[-1] in ("1", "on", "true"),
    }


def _validar(datos: dict, impuesto_id: int | None = None) -> dict:
    errores: dict[str, str] = {}

    if not datos["nombre"]:
        errores["nombre"] = "El nombre es obligatorio."
    elif len(datos["nombre"]) > LONG_NOMBRE:
        errores["nombre"] = f"Máximo {LONG_NOMBRE} caracteres."
    else:
        stmt = select(Impuesto).where(func.lower(Impuesto.nombre) == datos["nombre"].lower())
        if impuesto_id is not None:
            stmt = stmt.where(Impuesto.id != impuesto_id)
        if db_session.scalar(stmt) is not None:
            errores["nombre"] = "Ya existe un impuesto con ese nombre."

    try:
        porcentaje = Decimal(datos["porcentaje"])
    except (InvalidOperation, ValueError):
        porcentaje = None
    if porcentaje is None:
        errores["porcentaje"] = "Indica un porcentaje numérico (por ejemplo 21 o 10,5)."
    elif porcentaje < 0 or porcentaje > 100:
        errores["porcentaje"] = "El porcentaje debe estar entre 0 y 100."
    elif porcentaje.as_tuple().exponent < -2:
        errores["porcentaje"] = "Máximo 2 decimales."

    if len(datos["normativa"]) > LONG_NOMBRE:
        errores["normativa"] = f"Máximo {LONG_NOMBRE} caracteres."

    return errores


def _formulario(titulo: str, boton: str, datos: dict, errores: dict, accion: str, impuesto_id=None):
    return render_template(
        "impuestos/formulario.html",
        titulo=titulo,
        boton=boton,
        datos=datos,
        errores=errores,
        accion=accion,
        impuesto_id=impuesto_id,
        normativas=NORMATIVAS,
        csrf_token=new_csrf(),
    )


@bp.get("/")
@login_required
def lista():
    impuestos = db_session.scalars(
        select(Impuesto).order_by(Impuesto.nombre.asc(), Impuesto.id.asc())
    ).all()
    # Nº de productos que usan cada impuesto (para no borrar uno en uso).
    usos = dict(
        db_session.execute(
            select(Producto.impuesto_id, func.count()).group_by(Producto.impuesto_id)
        ).all()
    )
    return render_template(
        "impuestos/lista.html",
        impuestos=impuestos,
        usos=usos,
        csrf_token=new_csrf(),
    )


@bp.route("/nuevo", methods=["GET", "POST"])
@login_required
def nuevo():
    if request.method == "GET":
        datos = {"nombre": "", "porcentaje": "", "normativa": "General", "activo": True}
        return _formulario("Nuevo impuesto", "Crear impuesto", datos, {}, "impuestos.nuevo")

    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("impuestos.nuevo"))

    datos = _leer_formulario()
    errores = _validar(datos)
    if errores:
        return _formulario("Nuevo impuesto", "Crear impuesto", datos, errores,
                           "impuestos.nuevo"), 422

    db_session.add(
        Impuesto(
            nombre=datos["nombre"],
            porcentaje=Decimal(datos["porcentaje"]),
            normativa=datos["normativa"] or "General",
            activo=datos["activo"],
            created_at=utcnow(),
        )
    )
    db_session.commit()
    flash(f"Impuesto «{datos['nombre']}» creado correctamente.", "success")
    return redirect(url_for("impuestos.lista"))


@bp.route("/<int:impuesto_id>/editar", methods=["GET", "POST"])
@login_required
def editar(impuesto_id: int):
    impuesto = db_session.get(Impuesto, impuesto_id)
    if impuesto is None:
        abort(404)

    if request.method == "GET":
        datos = {
            "nombre": impuesto.nombre,
            "porcentaje": str(impuesto.porcentaje),
            "normativa": impuesto.normativa,
            "activo": impuesto.activo,
        }
        return _formulario("Editar impuesto", "Guardar cambios", datos, {},
                           "impuestos.editar", impuesto.id)

    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("impuestos.editar", impuesto_id=impuesto.id))

    datos = _leer_formulario()
    errores = _validar(datos, impuesto.id)
    if errores:
        return _formulario("Editar impuesto", "Guardar cambios", datos, errores,
                           "impuestos.editar", impuesto.id), 422

    impuesto.nombre = datos["nombre"]
    impuesto.porcentaje = Decimal(datos["porcentaje"])
    impuesto.normativa = datos["normativa"] or "General"
    impuesto.activo = datos["activo"]
    db_session.commit()

    flash(f"Impuesto «{impuesto.nombre}» actualizado.", "success")
    return redirect(url_for("impuestos.lista"))


@bp.post("/<int:impuesto_id>/eliminar")
@login_required
def eliminar(impuesto_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida: recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("impuestos.lista"))

    impuesto = db_session.get(Impuesto, impuesto_id)
    if impuesto is None:
        abort(404)

    en_uso = db_session.scalar(
        select(func.count()).select_from(Producto).where(Producto.impuesto_id == impuesto.id)
    )
    if en_uso:
        flash(
            f"No se puede eliminar «{impuesto.nombre}»: lo usan {en_uso} producto"
            f"{'s' if en_uso != 1 else ''}.",
            "error",
        )
        return redirect(url_for("impuestos.lista"))

    nombre = impuesto.nombre
    db_session.delete(impuesto)
    db_session.commit()
    flash(f"Impuesto «{nombre}» eliminado.", "info")
    return redirect(url_for("impuestos.lista"))
