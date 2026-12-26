"""Stock de repuestos: productos, entradas/salidas y movimientos."""

from datetime import datetime, timezone

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy import func, select

from .db import db_session
from .decorators import login_required
from .models import MovimientoStock, ProductoStock
from .session import csrf_ok, new_csrf

bp = Blueprint("stock", __name__, url_prefix="/stock")


def _now():
    return datetime.now(timezone.utc)


def _int(v, default=0):
    try:
        return int(str(v).strip())
    except Exception:
        return default


@bp.get("/")
@login_required
def index():
    q = (request.args.get("q") or "").strip()
    page = max(1, _int(request.args.get("page"), 1))
    per_page = 25
    stmt = select(ProductoStock)
    if q:
        like = f"%{q}%"
        stmt = stmt.where((ProductoStock.nombre.like(like)) | (ProductoStock.codigo.like(like)))
    total = db_session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    productos = list(db_session.scalars(
        stmt.order_by(ProductoStock.nombre).offset((page - 1) * per_page).limit(per_page)
    ).all())
    movs = list(db_session.scalars(
        select(MovimientoStock).order_by(MovimientoStock.created_at.desc()).limit(20)
    ).all())
    return render_template("stock/index.html", productos=productos, movs=movs, q=q, csrf_token=new_csrf(),
                           page=page, pages=pages, total=total)


@bp.post("/producto/nuevo")
@login_required
def producto_nuevo():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Sesión caducada.", "error")
        return redirect(url_for("stock.index"))
    nombre = (request.form.get("nombre") or "").strip()
    codigo = (request.form.get("codigo") or "").strip() or None
    if not nombre:
        flash("El nombre es obligatorio.", "error")
        return redirect(url_for("stock.index"))
    if codigo:
        existe = db_session.scalar(select(ProductoStock).where(ProductoStock.codigo == codigo))
        if existe:
            flash(f"Ya existe un producto con código {codigo}.", "error")
            return redirect(url_for("stock.index"))
    stock_inicial = max(0, _int(request.form.get("stock_inicial"), 0))
    stock_minimo = max(0, _int(request.form.get("stock_minimo"), 0))
    unidad = (request.form.get("unidad") or "unidad").strip() or "unidad"
    p = ProductoStock(nombre=nombre, codigo=codigo, descripcion=(request.form.get("descripcion") or "").strip() or None,
                      stock_actual=stock_inicial, stock_minimo=stock_minimo, unidad=unidad, activo=True)
    db_session.add(p)
    db_session.flush()
    if stock_inicial > 0:
        db_session.add(MovimientoStock(producto_stock_id=p.id, tipo="entrada", cantidad=stock_inicial,
                                       stock_antes=0, stock_despues=stock_inicial, motivo="Stock inicial",
                                       usuario=getattr(request, "user_name", None)))
    db_session.commit()
    flash(f"Producto '{nombre}' creado.", "success")
    return redirect(url_for("stock.index"))


@bp.post("/producto/<int:pid>/editar")
@login_required
def producto_editar(pid: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Sesión caducada.", "error")
        return redirect(url_for("stock.index"))
    p = db_session.get(ProductoStock, pid)
    if not p:
        abort(404)
    nombre = (request.form.get("nombre") or "").strip()
    if not nombre:
        flash("El nombre es obligatorio.", "error")
        return redirect(url_for("stock.index"))
    codigo = (request.form.get("codigo") or "").strip() or None
    if codigo:
        existe = db_session.scalar(select(ProductoStock).where(ProductoStock.codigo == codigo, ProductoStock.id != pid))
        if existe:
            flash(f"Ya existe otro producto con código {codigo}.", "error")
            return redirect(url_for("stock.index"))
    p.nombre = nombre
    p.codigo = codigo
    p.descripcion = (request.form.get("descripcion") or "").strip() or None
    p.stock_minimo = max(0, _int(request.form.get("stock_minimo"), p.stock_minimo))
    p.unidad = (request.form.get("unidad") or p.unidad).strip() or "unidad"
    p.activo = request.form.get("activo") == "1"
    p.updated_at = _now()
    db_session.commit()
    flash("Producto actualizado.", "success")
    return redirect(url_for("stock.index"))


def _aplicar_movimiento(pid: int, tipo: str):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Sesión caducada.", "error")
        return redirect(url_for("stock.index"))
    p = db_session.get(ProductoStock, pid)
    if not p:
        abort(404)
    cantidad = _int(request.form.get("cantidad"), 0)
    motivo = (request.form.get("motivo") or "").strip() or None
    if tipo in ("entrada", "salida") and cantidad <= 0:
        flash("La cantidad debe ser mayor que 0.", "error")
        return redirect(url_for("stock.index"))
    antes = int(p.stock_actual or 0)
    if tipo == "entrada":
        despues = antes + cantidad
        delta = cantidad
    elif tipo == "salida":
        if cantidad > antes:
            flash(f"Stock insuficiente: disponible {antes} {p.unidad}.", "error")
            return redirect(url_for("stock.index"))
        despues = antes - cantidad
        delta = cantidad
    elif tipo == "ajuste":
        despues = max(0, cantidad)  # cantidad = stock final
        delta = abs(despues - antes)
    else:
        abort(400)
    p.stock_actual = despues
    p.updated_at = _now()
    db_session.add(MovimientoStock(producto_stock_id=p.id, tipo=tipo, cantidad=cantidad,
                                   stock_antes=antes, stock_despues=despues, motivo=motivo,
                                   usuario=getattr(request, "user_name", None)))
    db_session.commit()
    flash(f"Stock actualizado: {antes} → {despues} {p.unidad}.", "success")
    return redirect(url_for("stock.index"))


@bp.post("/producto/<int:pid>/entrada")
@login_required
def entrada(pid: int):
    return _aplicar_movimiento(pid, "entrada")


@bp.post("/producto/<int:pid>/salida")
@login_required
def salida(pid: int):
    return _aplicar_movimiento(pid, "salida")


@bp.post("/producto/<int:pid>/ajuste")
@login_required
def ajuste(pid: int):
    return _aplicar_movimiento(pid, "ajuste")
