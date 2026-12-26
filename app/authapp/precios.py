"""Módulo Precios: buscador de tarifas de pantallas y mano de obra.

Inspirado en la calculadora de PREUS. El repuesto se guarda por modelo y
color; la mano de obra puede ser global (ajuste `mano_obra_defecto`) o
específica por modelo. Permite importar el CSV del proveedor y aplicar el
total como presupuesto de una reparación.
"""
from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
import urllib.parse
from decimal import Decimal, InvalidOperation

from flask import (
    Blueprint,
    Response,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import delete, func, select

from . import ajustes
from .empresa import empresa_actual
from .db import db_session
from .decorators import login_required
from .models import (
    CatalogoPrecio,
    Cliente,
    Dispositivo,
    ManoObraModelo,
    MovimientoStock,
    ProductoStock,
    Reparacion,
    TarifaPantalla,
    TarifaVariante,
    utcnow,
)
from .session import csrf_ok, new_csrf

bp = Blueprint("precios", __name__, url_prefix="/precios")

CENT = Decimal("0.01")


def _q(valor) -> Decimal:
    return (valor or Decimal("0")).quantize(CENT)


def norm_modelo(texto: str) -> str:
    """Clave estable: sin acentos, sin 'Galaxy' y sin caracteres raros."""
    s = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode()
    s = re.sub(r"\bgalaxy\b", " ", s.lower())
    return re.sub(r"[^a-z0-9]+", "", s)


def head_key(texto: str) -> str:
    return norm_modelo(texto)


def parse_decimal(valor: str) -> Decimal:
    """Acepta '39', '39,50', '1.234,56 €'. Devuelve Decimal con 2 decimales."""
    texto = str(valor or "").strip().replace("€", "").replace(" ", "")
    if not texto:
        raise ValueError("vacío")
    if "," in texto and "." in texto:
        texto = texto.replace(".", "").replace(",", ".")
    else:
        texto = texto.replace(",", ".")
    texto = re.sub(r"[^0-9.\-]", "", texto)
    try:
        numero = Decimal(texto)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("no es un número válido") from exc
    if numero < 0:
        raise ValueError("no puede ser negativo")
    return _q(numero)


def mano_global() -> Decimal:
    try:
        return parse_decimal(ajustes.get_ajuste("mano_obra_defecto", "39"))
    except ValueError:
        return Decimal("39.00")


def mano_de_modelo(key: str) -> Decimal:
    fila = db_session.get(ManoObraModelo, key)
    return _q(fila.importe) if fila is not None else mano_global()


def precios_de(tarifa: TarifaPantalla) -> tuple[Decimal, Decimal, bool, list[dict]]:
    """Devuelve (mín, máx, es_rango, variantes)."""
    if tarifa.precio_fijo is not None:
        precio = _q(tarifa.precio_fijo)
        return precio, precio, False, [{"color": "Sin especificar", "precio": precio}]
    variantes = [
        {"color": v.color, "precio": _q(v.precio)} for v in tarifa.variantes
    ] or [{"color": "Sin especificar", "precio": Decimal("0.00")}]
    minimo = min(v["precio"] for v in variantes)
    maximo = max(v["precio"] for v in variantes)
    return minimo, maximo, minimo != maximo, variantes


def _tarifa_json(tarifa: TarifaPantalla) -> dict:
    minimo, maximo, es_rango, variantes = precios_de(tarifa)
    return {
        "id": tarifa.id,
        "key": tarifa.modelo,
        "nombre": tarifa.nombre,
        "marca": tarifa.marca,
        "referencias": tarifa.referencias or "",
        "min": float(minimo),
        "max": float(maximo),
        "es_rango": es_rango,
        "mano": float(mano_de_modelo(tarifa.modelo)),
        "variantes": [{"color": v["color"], "precio": float(v["precio"])} for v in variantes],
    }


def _filas_admin(tarifas: list[TarifaPantalla]) -> list[dict]:
    filas = []
    for t in tarifas:
        minimo, maximo, es_rango, _ = precios_de(t)
        filas.append({
            "tarifa": t,
            "min": minimo,
            "max": maximo,
            "es_rango": es_rango,
            "mano": mano_de_modelo(t.modelo),
            "mano_fija": db_session.get(ManoObraModelo, t.modelo) is not None,
        })
    return filas


def _tarifas_filtradas(q: str) -> list[TarifaPantalla]:
    stmt = select(TarifaPantalla).where(TarifaPantalla.activo.is_(True))
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        stmt = stmt.where(
            (TarifaPantalla.nombre.like(like)) | (TarifaPantalla.referencias.like(like))
        )
    return list(db_session.scalars(stmt.order_by(TarifaPantalla.nombre)).all())


# ------------------------------------------------------------------ buscador
def _catalogo_data():
    rows = db_session.scalars(
        select(CatalogoPrecio).where(CatalogoPrecio.activo.is_(True)).order_by(
            CatalogoPrecio.marca, CatalogoPrecio.modelo, CatalogoPrecio.tipo_reparacion, CatalogoPrecio.variante
        )
    ).all()
    # precargar productos stock
    prod_ids = {r.producto_stock_id for r in rows if r.producto_stock_id}
    prods = {}
    if prod_ids:
        for p in db_session.scalars(select(ProductoStock).where(ProductoStock.id.in_(prod_ids))).all():
            prods[p.id] = p
    modelos = {}
    for r in rows:
        mk = r.modelo_key or norm_modelo(r.modelo)
        m = modelos.get(mk)
        if m is None:
            m = {
                "key": mk, "marca": r.marca, "nombre": r.modelo, "referencias": r.referencias or "",
                "reparaciones": {}
            }
            modelos[mk] = m
        rep = m["reparaciones"].get(r.tipo_reparacion)
        if rep is None:
            rep = {"tipo": r.tipo_reparacion, "variantes": []}
            m["reparaciones"][r.tipo_reparacion] = rep
        p = prods.get(r.producto_stock_id)
        vname = (r.variante or "Sin especificar").strip() or "Sin especificar"
        vn = norm_modelo(vname)
        is_calidad = any(x in vn for x in ["original", "premium", "economica", "incell", "normal", "compatible"])
        calidad = vname if is_calidad else "Sin especificar"
        color = "Sin especificar" if is_calidad else vname
        rep["variantes"].append({
            "calidad": calidad,
            "color": color,
            "label": vname,
            "precio": float(r.precio),
            "precio_max": float(r.precio_max) if r.precio_max is not None else None,
            "mano": float(r.mano_obra or 0),
            "rec": bool(r.rec),
            "usa_piezas": bool(r.usa_piezas),
            "producto_stock_id": r.producto_stock_id,
            "repuesto": p.nombre if p else None,
            "stock_actual": int(p.stock_actual) if p else None,
            "stock_minimo": int(p.stock_minimo) if p else None,
        })
    out = []
    for m in modelos.values():
        m["reparaciones"] = list(m["reparaciones"].values())
        out.append(m)
    out.sort(key=lambda x: (x["marca"], x["nombre"]))
    return out


@bp.get("/")
@login_required
def buscador():
    reparacion_id = request.args.get("reparacion_id", type=int)
    reparacion = db_session.get(Reparacion, reparacion_id) if reparacion_id else None
    clientes = list(db_session.scalars(select(Cliente).order_by(Cliente.nombre)).all())
    datos = _catalogo_data()
    return render_template(
        "precios/buscador.html",
        catalogo=datos,
        clientes=clientes,
        reparacion=reparacion,
        csrf_token=new_csrf(),
    )


@bp.post("/reparacion")
@login_required
def aplicar_a_reparacion():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("La sesión ha caducado. Recarga la página.", "error")
        return redirect(url_for("precios.buscador"))

    nombre_modelo = (request.form.get("modelo") or "").strip()
    try:
        total = parse_decimal(request.form.get("precio_total", ""))
    except ValueError as exc:
        flash(f"El precio no es válido: {exc}.", "error")
        return redirect(url_for("precios.buscador"))
    if not nombre_modelo or total <= 0:
        flash("Faltan el modelo o el precio.", "error")
        return redirect(url_for("precios.buscador"))

    reparacion_id = request.form.get("reparacion_id", type=int)
    descripcion = (request.form.get("descripcion") or "").strip()
    marca = (request.form.get("marca") or "").strip()
    if not marca:
        # intentar extraer marca del "Marca Modelo"
        partes = nombre_modelo.split(" ", 1)
        marca = partes[0] if partes else ""
    if not descripcion:
        descripcion = f"{nombre_modelo}"
    falla = descripcion if descripcion else "Reparación"

    if reparacion_id:
        rep = db_session.get(Reparacion, reparacion_id)
        if rep is None:
            abort(404)
        rep.precio = total
        if not rep.descripcion:
            rep.descripcion = descripcion
        rep.updated_at = utcnow()
        disp = rep.dispositivo
        if disp is None:
            disp = Dispositivo(reparacion_id=rep.id, nombre=nombre_modelo)
            db_session.add(disp)
        disp.nombre = nombre_modelo
        if marca:
            disp.marca = marca
        if not disp.falla:
            disp.falla = falla
        db_session.commit()
        flash(f"Presupuesto de {total:.2f} € aplicado a {rep.numero}.", "success")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    cliente_id = request.form.get("cliente_id", type=int)
    cliente = db_session.get(Cliente, cliente_id) if cliente_id else None
    if cliente is None:
        flash("Selecciona un cliente para crear la reparación.", "error")
        return redirect(url_for("precios.buscador"))
    rep = Reparacion(
        cliente_id=cliente.id,
        descripcion=descripcion,
        precio=total,
        estado="nuevo",
        agente_nombre=session.get("agente_nombre") or None,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db_session.add(rep)
    db_session.flush()
    db_session.add(Dispositivo(
        reparacion_id=rep.id,
        nombre=nombre_modelo,
        marca=marca or None,
        falla=falla,
    ))
    db_session.commit()
    flash(f"Reparación {rep.numero} creada con presupuesto {total:.2f} €.", "success")
    return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))


# --------------------------------------------------------------------- admin
@bp.get("/admin")
@login_required
def admin():
    q = (request.args.get("q") or "").strip()
    stmt = select(CatalogoPrecio).where(CatalogoPrecio.activo.is_(True))
    if q:
        like = "%" + q.replace("\\","\\\\").replace("%","\\%").replace("_","\\_") + "%"
        stmt = stmt.where(
            (CatalogoPrecio.marca.like(like)) |
            (CatalogoPrecio.modelo.like(like)) |
            (CatalogoPrecio.tipo_reparacion.like(like)) |
            (CatalogoPrecio.variante.like(like)) |
            (CatalogoPrecio.referencias.like(like))
        )
    filas = list(db_session.scalars(stmt.order_by(CatalogoPrecio.marca, CatalogoPrecio.modelo, CatalogoPrecio.tipo_reparacion, CatalogoPrecio.variante)).all())
    productos_stock = list(db_session.scalars(select(ProductoStock).where(ProductoStock.activo.is_(True)).order_by(ProductoStock.nombre)).all())
    stock_map = {p.id: p for p in productos_stock}
    return render_template("precios/admin.html", filas=filas, q=q, mano_global=mano_global(), csrf_token=new_csrf(),
                           productos_stock=productos_stock, stock_map=stock_map)


@bp.post("/admin/<int:row_id>/precio")
@login_required
def fijar_precio(row_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("La sesión ha caducado. Recarga la página.", "error")
        return redirect(url_for("precios.admin"))
    row = db_session.get(CatalogoPrecio, row_id)
    if row is None: abort(404)
    try:
        precio = parse_decimal(request.form.get("precio", ""))
    except ValueError as exc:
        flash(f"Precio no válido: {exc}.", "error")
    else:
        row.precio = precio
        row.precio_max = None
        row.updated_at = utcnow()
        db_session.commit()
        flash(f"Precio actualizado: {row.marca} {row.modelo} - {row.tipo_reparacion}.", "success")
    return redirect(url_for("precios.admin", q=request.form.get("q", "")))


@bp.post("/admin/<int:row_id>/mano")
@login_required
def fijar_mano(row_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("La sesión ha caducado. Recarga la página.", "error")
        return redirect(url_for("precios.admin"))
    row = db_session.get(CatalogoPrecio, row_id)
    if row is None: abort(404)
    try:
        importe = parse_decimal(request.form.get("importe", ""))
    except ValueError as exc:
        flash(f"Mano de obra no válida: {exc}.", "error")
    else:
        row.mano_obra = importe
        row.updated_at = utcnow()
        db_session.commit()
        flash("Mano de obra actualizada.", "success")
    return redirect(url_for("precios.admin", q=request.form.get("q", "")))


@bp.post("/admin/<int:row_id>/stock")
@login_required
def fijar_stock(row_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("La sesión ha caducado. Recarga la página.", "error")
        return redirect(url_for("precios.admin"))
    row = db_session.get(CatalogoPrecio, row_id)
    if row is None: abort(404)
    row.usa_piezas = request.form.get("usa_piezas") == "1"
    pid = request.form.get("producto_stock_id", "").strip()
    row.producto_stock_id = int(pid) if pid.isdigit() else None
    if not row.usa_piezas:
        row.producto_stock_id = None
    row.updated_at = utcnow()
    db_session.commit()
    flash("Vinculación de stock actualizada.", "success")
    return redirect(url_for("precios.admin", q=request.form.get("q", "")))


@bp.post("/admin/global")
@login_required
def guardar_global():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("La sesión ha caducado. Recarga la página.", "error")
        return redirect(url_for("precios.admin"))
    try:
        importe = parse_decimal(request.form.get("mano_obra_defecto", ""))
    except ValueError as exc:
        flash(f"Mano de obra global no válida: {exc}.", "error")
    else:
        ajustes.set_ajuste("mano_obra_defecto", f"{importe:.2f}")
        db_session.commit()
        flash(f"Mano de obra global: {importe:.2f} €.", "success")
    return redirect(url_for("precios.admin"))


@bp.post("/admin/bulk")
@login_required
def bulk():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("La sesión ha caducado. Recarga la página.", "error")
        return redirect(url_for("precios.admin"))
    q = (request.form.get("q", "") or "").strip()
    accion = request.form.get("accion", "")
    stmt = select(CatalogoPrecio).where(CatalogoPrecio.activo.is_(True))
    if q:
        like = "%" + q.replace("\\","\\\\").replace("%","\\%").replace("_","\\_") + "%"
        stmt = stmt.where((CatalogoPrecio.marca.like(like)) | (CatalogoPrecio.modelo.like(like)) | (CatalogoPrecio.tipo_reparacion.like(like)) | (CatalogoPrecio.variante.like(like)) | (CatalogoPrecio.referencias.like(like)))
    filas = list(db_session.scalars(stmt).all())
    n = 0
    if accion in ("precio_subir", "precio_bajar"):
        try:
            pct = parse_decimal(request.form.get("porcentaje", ""))
        except ValueError:
            flash("El porcentaje no es válido.", "error")
            return redirect(url_for("precios.admin", q=q))
        signo = Decimal("1") if accion == "precio_subir" else Decimal("-1")
        for row in filas:
            base = Decimal(row.precio or 0)
            row.precio = _q(base * (Decimal("1") + signo * pct / Decimal("100")))
            row.precio_max = None
            row.updated_at = utcnow(); n += 1
        flash(f"Precio ajustado en {n} filas ({'+' if signo>0 else '-'}{pct:.2f}%).", "success")
    elif accion == "mano_fijar":
        try:
            importe = parse_decimal(request.form.get("importe", ""))
        except ValueError as exc:
            flash(f"Importe no válido: {exc}.", "error")
            return redirect(url_for("precios.admin", q=q))
        for row in filas:
            row.mano_obra = importe; row.updated_at = utcnow(); n += 1
        flash(f"Mano de obra fijada a {importe:.2f} € en {n} filas.", "success")
    else:
        flash("Acción desconocida.", "error")
        return redirect(url_for("precios.admin", q=q))
    db_session.commit()
    return redirect(url_for("precios.admin", q=q))


# ------------------------------------------------------------------ importar
def _csv_rows(texto: str) -> list[dict]:
    primera = texto.splitlines()[0] if texto.splitlines() else ""
    delim = ";" if primera.count(";") > primera.count(",") else ","
    lector = csv.DictReader(io.StringIO(texto), delimiter=delim)
    return [dict(r) for r in lector]


def _xlsx_rows(raw: bytes) -> list[dict]:
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    if not rows:
        return []
    headers = [str(h or "").strip() for h in rows[0]]
    out = []
    for row in rows[1:]:
        vals = ["" if v is None else str(v).strip() for v in row]
        if any(vals):
            out.append({headers[i]: vals[i] for i in range(min(len(headers), len(vals)))})
    return out


def _norm_row(raw: dict) -> dict:
    r = {head_key(k): (v.strip() if isinstance(v, str) else ("" if v is None else str(v).strip())) for k, v in raw.items()}
    def g(*keys):
        for k in keys:
            kk = head_key(k)
            if kk in r and r[kk] != "":
                return r[kk]
        return ""
    row_id = g("id")
    marca = g("marca") or "Samsung"
    modelo = g("modelo", "model", "nombre")
    refs = g("referencias", "referencia", "codigosamsung", "codigo", "ref")
    tipo = g("tipo_reparacion", "reparacion", "tiporeparacion", "falla") or "Cambio de pantalla"
    variante = g("variante", "color", "calidad") or "Sin especificar"
    mano_raw = g("mano_obra", "manoobra", "mano", "manodeobra")
    repuesto_raw = g("precio_repuesto", "preciorepuesto", "precio", "preu", "price")
    total_raw = g("precio_reparacion", "precioreparacion", "precio_final", "preciofinal", "total")
    activo_raw = g("activo")
    usa_piezas_raw = g("usa_piezas", "usapiezas", "usa_repuesto", "usarepuesto")
    producto_stock_id_raw = g("producto_stock_id", "id_producto_stock", "stock_id")
    repuesto_raw_name = g("repuesto", "producto_stock", "nombre_repuesto", "codigo_repuesto")
    stock_disp_raw = g("stock_disponible", "disponibilidad", "stock")
    err = None
    try:
        mano = parse_decimal(mano_raw) if mano_raw != "" else None
    except ValueError:
        mano = None; err = f"mano de obra inválida: {mano_raw}"
    repuesto = None
    total = None
    if repuesto_raw != "":
        try: repuesto = parse_decimal(repuesto_raw)
        except ValueError: err = f"precio repuesto inválido: {repuesto_raw}"
    if total_raw != "":
        try: total = parse_decimal(total_raw)
        except ValueError: err = f"precio reparación inválido: {total_raw}"
    if err is None and repuesto is None and total is None:
        err = "falta precio_repuesto o precio_reparacion"
    if err is None and repuesto is None and total is not None:
        repuesto = _q(total - (mano if mano is not None else Decimal("0.00")))
        if repuesto < 0:
            err = "precio_reparacion menor que mano de obra"
    if mano is None:
        mano = Decimal("0.00")
    activo = True
    if activo_raw != "":
        activo = head_key(activo_raw) not in ("0", "no", "false", "inactivo")
    usa_piezas = True
    if usa_piezas_raw != "":
        usa_piezas = head_key(usa_piezas_raw) not in ("0", "no", "false")
    producto_stock_id = int(producto_stock_id_raw) if producto_stock_id_raw.isdigit() else None
    stock_disponible = None
    if stock_disp_raw != "":
        try:
            stock_disponible = int(float(stock_disp_raw.replace(",", ".")))
        except Exception:
            # disponibilidad como true/false
            hk = head_key(stock_disp_raw)
            if hk in ("si", "true", "1", "disponible"):
                stock_disponible = 1
            elif hk in ("no", "false", "0", "agotado", "sinstock"):
                stock_disponible = 0
    key = norm_modelo(modelo)
    if not modelo or not key:
        err = err or "falta modelo"
    return {
        "id": int(row_id) if row_id.isdigit() else None,
        "marca": marca, "modelo": modelo, "modelo_key": key, "referencias": refs,
        "tipo_reparacion": tipo, "variante": variante,
        "precio_repuesto": f"{repuesto:.2f}" if repuesto is not None else "",
        "mano_obra": f"{mano:.2f}",
        "precio_reparacion": f"{(repuesto + mano):.2f}" if repuesto is not None else "",
        "usa_piezas": usa_piezas,
        "producto_stock_id": producto_stock_id,
        "repuesto": repuesto_raw_name,
        "stock_disponible": stock_disponible,
        "activo": activo, "error": err,
    }


@bp.get("/importar")
@login_required
def importar():
    return render_template("precios/importar.html", csrf_token=new_csrf())


@bp.post("/importar")
@login_required
def importar_vista_previa():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("La sesión ha caducado. Recarga la página.", "error")
        return redirect(url_for("precios.importar"))
    archivo = request.files.get("archivo")
    if archivo is None or not archivo.filename:
        flash("Selecciona un archivo CSV o XLSX.", "error")
        return redirect(url_for("precios.importar"))
    nombre = (archivo.filename or "").lower()
    raw = archivo.read()
    try:
        raws = _xlsx_rows(raw) if nombre.endswith(".xlsx") else _csv_rows(raw.decode("utf-8-sig", errors="replace"))
    except Exception as exc:
        flash(f"Archivo no válido: {exc}", "error")
        return redirect(url_for("precios.importar"))

    filas = [_norm_row(r) for r in raws]
    existentes_id = set(db_session.scalars(select(CatalogoPrecio.id)).all())
    existentes_key = {}
    for r in db_session.scalars(select(CatalogoPrecio)).all():
        existentes_key[(head_key(r.marca), r.modelo_key, head_key(r.tipo_reparacion), head_key(r.variante))] = r.id

    resumen = {"leidas": len(filas), "errores": 0, "actualizar": 0, "crear": 0}
    vista = []
    for f in filas:
        if f["error"]:
            f["accion"] = f"Error: {f['error']}"
            resumen["errores"] += 1
        elif f["id"] and f["id"] in existentes_id:
            f["accion"] = f"Actualizar ID {f['id']}"
            resumen["actualizar"] += 1
        else:
            k = (head_key(f["marca"]), f["modelo_key"], head_key(f["tipo_reparacion"]), head_key(f["variante"]))
            if k in existentes_key:
                f["id_existente"] = existentes_key[k]
                f["accion"] = f"Actualizar ID {existentes_key[k]}"
                resumen["actualizar"] += 1
            else:
                f["accion"] = "Crear"
                resumen["crear"] += 1
        vista.append(f)

    payload = json.dumps(filas, ensure_ascii=False)
    return render_template("precios/importar.html", vista=vista, resumen=resumen, payload=payload, csrf_token=new_csrf())


@bp.post("/importar/aplicar")
@login_required
def importar_aplicar():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("La sesión ha caducado. Repite la importación.", "error")
        return redirect(url_for("precios.importar"))
    try:
        filas = json.loads(request.form.get("payload", "[]"))
    except (TypeError, ValueError):
        flash("Los datos de importación están corruptos.", "error")
        return redirect(url_for("precios.importar"))
    if not isinstance(filas, list) or len(filas) > 10000:
        flash("Importación vacía o demasiado grande.", "error")
        return redirect(url_for("precios.importar"))

    creadas = actualizadas = errores = 0
    for f in filas:
        if not isinstance(f, dict) or f.get("error"):
            errores += 1
            continue
        try:
            repuesto_val = parse_decimal(f.get("precio_repuesto", ""))
            mano = parse_decimal(f.get("mano_obra", "0") or "0")
        except ValueError:
            errores += 1
            continue

        # resolver producto stock
        usa_piezas = bool(f.get("usa_piezas", True))
        producto_stock_id = f.get("producto_stock_id")
        repuesto_nombre = (f.get("repuesto") or "").strip()
        stock_disp = f.get("stock_disponible")
        prod = None
        if usa_piezas:
            if producto_stock_id:
                try: prod = db_session.get(ProductoStock, int(producto_stock_id))
                except Exception: prod = None
            if prod is None and repuesto_nombre:
                prod = db_session.scalar(select(ProductoStock).where(
                    (ProductoStock.codigo == repuesto_nombre) | (ProductoStock.nombre == repuesto_nombre)
                ))
            if prod is None and repuesto_nombre:
                prod = ProductoStock(nombre=repuesto_nombre, codigo=repuesto_nombre[:60], stock_actual=0, activo=True)
                db_session.add(prod)
                db_session.flush()
            if prod is not None and stock_disp is not None:
                try:
                    nuevo_stock = max(0, int(stock_disp))
                    antes = int(prod.stock_actual or 0)
                    if nuevo_stock != antes:
                        prod.stock_actual = nuevo_stock
                        prod.updated_at = utcnow()
                        db_session.add(MovimientoStock(producto_stock_id=prod.id, tipo="ajuste", cantidad=nuevo_stock,
                                                       stock_antes=antes, stock_despues=nuevo_stock,
                                                       motivo="Importación catálogo"))
                except Exception:
                    pass

        row = None
        fid = f.get("id")
        if fid:
            row = db_session.get(CatalogoPrecio, int(fid))
        if row is None:
            fid2 = f.get("id_existente")
            if fid2:
                row = db_session.get(CatalogoPrecio, int(fid2))
        if row is None:
            row = db_session.scalar(select(CatalogoPrecio).where(
                CatalogoPrecio.marca == f.get("marca", "Samsung"),
                CatalogoPrecio.modelo_key == f.get("modelo_key", ""),
                CatalogoPrecio.tipo_reparacion == f.get("tipo_reparacion", ""),
                CatalogoPrecio.variante == f.get("variante", "Sin especificar"),
            ))
        vals = dict(
            marca=f.get("marca") or "Samsung",
            modelo=f.get("modelo") or "",
            modelo_key=f.get("modelo_key") or norm_modelo(f.get("modelo")),
            referencias=f.get("referencias") or None,
            tipo_reparacion=f.get("tipo_reparacion") or "Cambio de pantalla",
            variante=f.get("variante") or "Sin especificar",
            precio=repuesto_val, precio_max=None, mano_obra=mano,
            usa_piezas=usa_piezas,
            producto_stock_id=prod.id if (usa_piezas and prod) else None,
            activo=bool(f.get("activo", True)),
            updated_at=utcnow(),
        )
        if row is None:
            row = CatalogoPrecio(created_at=utcnow(), **vals)
            db_session.add(row)
            creadas += 1
        else:
            for k, v in vals.items():
                setattr(row, k, v)
            actualizadas += 1
    try:
        db_session.commit()
    except Exception as exc:
        db_session.rollback()
        flash(f"Error al importar: {exc}", "error")
        return redirect(url_for("precios.importar"))
    flash(f"Importación aplicada: {creadas} creadas, {actualizadas} actualizadas, {errores} con error/saltadas.", "success")
    return redirect(url_for("precios.admin"))


@bp.get("/exportar.csv")
@login_required
def exportar_csv():
    q = (request.args.get("q") or "").strip()
    stmt = select(CatalogoPrecio).where(CatalogoPrecio.activo.is_(True))
    if q:
        like = "%" + q.replace("\\","\\\\").replace("%","\\%").replace("_","\\_") + "%"
        stmt = stmt.where(
            (CatalogoPrecio.marca.like(like)) | (CatalogoPrecio.modelo.like(like)) |
            (CatalogoPrecio.tipo_reparacion.like(like)) | (CatalogoPrecio.variante.like(like)) |
            (CatalogoPrecio.referencias.like(like))
        )
    rows = db_session.scalars(stmt.order_by(CatalogoPrecio.id)).all()
    # precargar productos stock
    prod_ids = {r.producto_stock_id for r in rows if r.producto_stock_id}
    prods = {}
    if prod_ids:
        for p in db_session.scalars(select(ProductoStock).where(ProductoStock.id.in_(prod_ids))).all():
            prods[p.id] = p
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id","marca","modelo","referencias","tipo_reparacion","variante","precio_repuesto","mano_obra","precio_reparacion","usa_piezas","producto_stock_id","repuesto","stock_disponible","activo"])
    for r in rows:
        repuesto = Decimal(r.precio or 0)
        mano = Decimal(r.mano_obra or 0)
        p = prods.get(r.producto_stock_id)
        w.writerow([r.id, r.marca, r.modelo, r.referencias or "", r.tipo_reparacion, r.variante,
                    f"{repuesto:.2f}", f"{mano:.2f}", f"{(repuesto+mano):.2f}",
                    1 if r.usa_piezas else 0, r.producto_stock_id or "", p.nombre if p else "", p.stock_actual if p else "", 1 if r.activo else 0])
    return Response(
        "\uFEFF" + buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="catalogo-precios.csv"'},
    )


@bp.post("/enviar-presupuesto")
@login_required
def enviar_presupuesto():
    data = request.get_json(silent=True) or {}
    token = request.headers.get("X-CSRF-Token") or data.get("csrf_token") or ""
    if not csrf_ok(token):
        return {"ok": False, "error": "Sesión caducada"}, 400
    tipo = (data.get("tipo") or "").strip()
    telefono = re.sub(r"\D", "", (data.get("telefono") or ""))
    correo = (data.get("correo") or "").strip().lower()
    modelo = (data.get("modelo") or "").strip()
    reparacion = (data.get("reparacion") or "").strip()
    color = (data.get("color") or "").strip()
    precio = (data.get("precio") or "").strip()
    if not modelo or not reparacion or not precio:
        return {"ok": False, "error": "Faltan datos del presupuesto"}, 400

    marca = empresa_actual()["marca"]
    texto = f"Presupuesto {marca}\nModelo: {modelo}\nReparación: {reparacion}"
    if color and color.lower() not in ("sin especificar", "estándar", "estandar"):
        texto += f"\nColor: {color}"
    texto += f"\nPrecio: {precio}"

    if tipo == "email":
        if not correo or "@" not in correo:
            return {"ok": False, "error": "Indica un correo válido"}, 400
        try:
            from .correo import enviar_correo
            enviar_correo(correo, f"Presupuesto {modelo} - {reparacion}", texto)
            return {"ok": True, "msg": f"Presupuesto enviado a {correo}"}
        except Exception as exc:
            return {"ok": False, "error": f"No se pudo enviar el correo: {exc}"}, 500

    if tipo == "whatsapp":
        if not telefono:
            return {"ok": False, "error": "Indica un teléfono"}, 400
        if not telefono.startswith("34"):
            telefono = "34" + telefono
        wa_url = "https://wa.me/" + telefono + "?text=" + urllib.parse.quote(texto)
        return {"ok": True, "msg": "Abre WhatsApp para enviar el presupuesto.", "wa_url": wa_url}

    return {"ok": False, "error": "Tipo no válido"}, 400
