"""Módulo Variantes: atributos reutilizables (Color, Talla, Capacidad...).

El catálogo es global; cada producto decide qué variantes tiene activas y
qué valores concretos admite (un móvil puede no existir en rosa).
"""

from flask import Blueprint, flash, redirect, render_template, request, url_for
from sqlalchemy import func, select

from .db import db_session
from .decorators import login_required
from .models import ProductoVariante, SerieValor, Variante, utcnow
from .session import csrf_ok, new_csrf

bp = Blueprint("variantes", __name__, url_prefix="/variantes")

LONG_NOMBRE = 60


def _usos() -> tuple[dict, dict]:
    productos = dict(
        db_session.execute(
            select(ProductoVariante.variante_id, func.count())
            .group_by(ProductoVariante.variante_id)
        ).all()
    )
    series = dict(
        db_session.execute(
            select(SerieValor.variante_id, func.count()).group_by(SerieValor.variante_id)
        ).all()
    )
    return productos, series


def _nombre_valido(nombre: str, variante_id: int | None = None) -> str | None:
    if not nombre:
        return "El nombre es obligatorio."
    if len(nombre) > LONG_NOMBRE:
        return f"Máximo {LONG_NOMBRE} caracteres."
    stmt = select(Variante).where(func.lower(Variante.nombre) == nombre.lower())
    if variante_id is not None:
        stmt = stmt.where(Variante.id != variante_id)
    if db_session.scalar(stmt) is not None:
        return "Ya existe una variante con ese nombre."
    return None


@bp.get("/")
@login_required
def lista():
    variantes = db_session.scalars(
        select(Variante).order_by(Variante.nombre.asc(), Variante.id.asc())
    ).all()
    productos, series = _usos()
    return render_template(
        "variantes/lista.html",
        variantes=variantes,
        usos_productos=productos,
        usos_series=series,
        csrf_token=new_csrf(),
        error=request.args.get("error") or None,
    )


@bp.post("/nueva")
@login_required
def nueva():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("variantes.lista"))

    nombre = (request.form.get("nombre") or "").strip()
    error = _nombre_valido(nombre)
    if error:
        return redirect(url_for("variantes.lista", error=error))

    db_session.add(Variante(nombre=nombre, created_at=utcnow()))
    db_session.commit()
    flash(f"Variante «{nombre}» creada.", "success")
    return redirect(url_for("variantes.lista"))


@bp.post("/<int:variante_id>/editar")
@login_required
def editar(variante_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida: recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("variantes.lista"))

    variante = db_session.get(Variante, variante_id)
    if variante is None:
        flash("Variante no encontrada.", "error")
        return redirect(url_for("variantes.lista"))

    nombre = (request.form.get("nombre") or "").strip()
    error = _nombre_valido(nombre, variante.id)
    if error:
        return redirect(url_for("variantes.lista", error=error))

    variante.nombre = nombre
    db_session.commit()
    flash(f"Variante renombrada a «{nombre}».", "success")
    return redirect(url_for("variantes.lista"))


@bp.post("/<int:variante_id>/eliminar")
@login_required
def eliminar(variante_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida: recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("variantes.lista"))

    variante = db_session.get(Variante, variante_id)
    if variante is None:
        flash("Variante no encontrada.", "error")
        return redirect(url_for("variantes.lista"))

    productos, series = _usos()
    en_productos = productos.get(variante.id, 0)
    en_series = series.get(variante.id, 0)
    if en_productos or en_series:
        flash(
            f"No se puede eliminar «{variante.nombre}»: la usan {en_productos} producto"
            f"{'s' if en_productos != 1 else ''} y {en_series} unidad"
            f"{'es' if en_series != 1 else ''} de serie.",
            "error",
        )
        return redirect(url_for("variantes.lista"))

    nombre = variante.nombre
    db_session.delete(variante)
    db_session.commit()
    flash(f"Variante «{nombre}» eliminada.", "info")
    return redirect(url_for("variantes.lista"))
