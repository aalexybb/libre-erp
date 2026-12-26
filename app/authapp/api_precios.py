"""API REST solo lectura de precios de reparación para integraciones (n8n)."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import or_, select

from .db import db_session
from .models import CatalogoPrecio, ProductoStock

bp = Blueprint("api_precios", __name__, url_prefix="/api/v1")


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return re.sub(r"\s+", " ", s)


def _tokens(*parts: str) -> list[str]:
    raw = _norm(" ".join(p for p in parts if p))
    return [t for t in raw.split() if len(t) >= 2]


def _check_api_key() -> tuple[bool, object]:
    expected = (current_app.config.get("PRECIOS_API_KEY") or "").strip()
    if not expected:
        return False, (jsonify({"ok": False, "error": "API no configurada"}), 503)
    got = request.headers.get("X-API-Key", "").strip()
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        got = got or auth[7:].strip()
    if not got or got != expected:
        return False, (jsonify({"ok": False, "error": "No autorizado"}), 401)
    return True, None


def _precio_total(r: CatalogoPrecio) -> Decimal:
    return (Decimal(r.precio or 0) + Decimal(r.mano_obra or 0)).quantize(Decimal("0.01"))


def _reparacion_label(r: CatalogoPrecio) -> str:
    base = (r.tipo_reparacion or "").strip()
    variante = (r.variante or "").strip()
    if variante and variante.lower() not in ("sin especificar", "estandar", "estándar"):
        return f"{base} ({variante})"
    return base


def _notas(r: CatalogoPrecio, stock: ProductoStock | None) -> str | None:
    bits = []
    if not r.usa_piezas:
        bits.append("No usa repuestos")
    elif stock is not None:
        st = int(stock.stock_actual or 0)
        bits.append(f"{st} en stock")
    if r.rec:
        bits.append("Recomendada")
    return " · ".join(bits) if bits else None


@bp.get("/precios")
def precios():
    ok, err = _check_api_key()
    if not ok:
        return err

    q = (request.args.get("q") or "").strip()
    marca = (request.args.get("marca") or "").strip()
    modelo = (request.args.get("modelo") or "").strip()
    reparacion = (request.args.get("reparacion") or request.args.get("averia") or "").strip()

    stmt = select(CatalogoPrecio).where(CatalogoPrecio.activo.is_(True))

    # filtros estructurados
    if marca:
        for t in _tokens(marca):
            stmt = stmt.where(CatalogoPrecio.marca.ilike(f"%{t}%"))
    if modelo:
        for t in _tokens(modelo):
            stmt = stmt.where(or_(CatalogoPrecio.modelo.ilike(f"%{t}%"), CatalogoPrecio.referencias.ilike(f"%{t}%")))
    if reparacion:
        for t in _tokens(reparacion):
            stmt = stmt.where(or_(CatalogoPrecio.tipo_reparacion.ilike(f"%{t}%"), CatalogoPrecio.variante.ilike(f"%{t}%")))

    # búsqueda libre q: todos los tokens deben aparecer en algún campo
    qtoks = _tokens(q)
    for t in qtoks:
        like = f"%{t}%"
        stmt = stmt.where(or_(
            CatalogoPrecio.marca.ilike(like),
            CatalogoPrecio.modelo.ilike(like),
            CatalogoPrecio.referencias.ilike(like),
            CatalogoPrecio.tipo_reparacion.ilike(like),
            CatalogoPrecio.variante.ilike(like),
        ))

    rows = list(db_session.scalars(stmt.limit(200)).all())

    # relevancia simple: más tokens coincidentes + rec + coincidencia exacta parcial
    def score(r: CatalogoPrecio) -> tuple:
        hay = _norm(" ".join([r.marca, r.modelo, r.referencias or "", r.tipo_reparacion, r.variante]))
        s = 0
        for t in qtoks:
            if t in hay:
                s += 2
        for t in _tokens(marca, modelo, reparacion):
            if t in hay:
                s += 1
        if r.rec:
            s += 1
        # preferir coincidencias más específicas de modelo
        return (-s, r.marca, r.modelo, r.tipo_reparacion, r.variante)

    rows.sort(key=score)
    rows = rows[:15]

    prod_ids = {r.producto_stock_id for r in rows if r.producto_stock_id}
    prods = {}
    if prod_ids:
        for p in db_session.scalars(select(ProductoStock).where(ProductoStock.id.in_(prod_ids))).all():
            prods[p.id] = p

    resultados = []
    for r in rows:
        total = _precio_total(r)
        resultados.append({
            "marca": r.marca,
            "modelo": r.modelo,
            "reparacion": _reparacion_label(r),
            "precio": float(total),
            "moneda": "EUR",
            "iva_incluido": True,
            "notas": _notas(r, prods.get(r.producto_stock_id)),
        })

    return jsonify({"ok": True, "total": len(resultados), "resultados": resultados})


@bp.get("/reparaciones")
def reparaciones_todas():
    ok, err = _check_api_key()
    if not ok:
        return err

    stmt = select(CatalogoPrecio).where(CatalogoPrecio.activo.is_(True)).order_by(
        CatalogoPrecio.marca, CatalogoPrecio.modelo, CatalogoPrecio.tipo_reparacion, CatalogoPrecio.variante
    )
    rows = list(db_session.scalars(stmt).all())

    prod_ids = {r.producto_stock_id for r in rows if r.producto_stock_id}
    prods = {}
    if prod_ids:
        for p in db_session.scalars(select(ProductoStock).where(ProductoStock.id.in_(prod_ids))).all():
            prods[p.id] = p

    resultados = []
    for r in rows:
        total = _precio_total(r)
        resultados.append({
            "id": r.id,
            "marca": r.marca,
            "modelo": r.modelo,
            "reparacion": _reparacion_label(r),
            "tipo_reparacion": r.tipo_reparacion,
            "variante": r.variante,
            "precio": float(total),
            "precio_repuesto": float(Decimal(r.precio or 0).quantize(Decimal("0.01"))),
            "mano_obra": float(Decimal(r.mano_obra or 0).quantize(Decimal("0.01"))),
            "moneda": "EUR",
            "iva_incluido": True,
            "usa_piezas": bool(r.usa_piezas),
            "recomendada": bool(r.rec),
            "notas": _notas(r, prods.get(r.producto_stock_id)),
        })

    return jsonify({"ok": True, "total": len(resultados), "resultados": resultados})
