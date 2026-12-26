"""Módulo Productos: catálogo con precios, impuestos, variantes y stock.

Campos: nombre, tipo (bien/servicio), disponible en POS, precio, impuesto
(tabla reutilizable), descripción para ticket/factura, foto, código de
barras, control de stock por cantidad o por número de serie, y variantes
del catálogo con sus valores propios de cada producto.
"""

import os
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

import json

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from sqlalchemy import func, select
from werkzeug.utils import secure_filename

from .db import db_session
from .decorators import login_required
from . import filtros as af
from .models import (
    ESTADO_ETIQUETAS,
    ESTADOS_SERIE,
    RASTREO_ETIQUETAS,
    RASTREOS,
    TIPO_ETIQUETAS,
    TIPOS,
    CategoriaProducto,
    Impuesto,
    Producto,
    ProductoValor,
    ProductoVariante,
    Serie,
    SerieValor,
    Variante,
    utcnow,
)
from .session import csrf_ok, new_csrf
from .validators import imei_luhn_valido, normalizar_imei

bp = Blueprint("productos", __name__, url_prefix="/productos")

MAX_FOTO_BYTES = 2 * 1024 * 1024  # 2 MB
EXTENSIONES_FOTO = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
SUBDIRECTORIO_FOTO = ("static", "uploads", "productos")

LONG_NOMBRE = 120
LONG_BARRAS = 64


# ------------------------------------------------------------------ utilidades


def _decimal(texto: str) -> Decimal | None:
    """Acepta '12', '12,5', '12.5' y '1.234,56'."""
    t = (texto or "").strip().replace(" ", "")
    if not t:
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        return Decimal(t)
    except (InvalidOperation, ValueError):
        return None


def _catalogo_variantes() -> list[Variante]:
    return db_session.scalars(select(Variante).order_by(Variante.nombre.asc())).all()


def _impuestos() -> list[Impuesto]:
    return db_session.scalars(select(Impuesto).order_by(Impuesto.nombre.asc())).all()


def _categorias() -> list[CategoriaProducto]:
    return db_session.scalars(select(CategoriaProducto).order_by(CategoriaProducto.padre_id.asc(), CategoriaProducto.nombre.asc())).all()


def _leer_formulario(catalogo: list[Variante]) -> dict:
    f = request.form

    def flag(name: str, default: bool) -> bool:
        valores = f.getlist(name)
        if not valores:
            return default
        return valores[-1] in ("1", "on", "true")

    variantes: dict[str, list[str]] = {}
    for variante in catalogo:
        if flag(f"var_{variante.id}", False):
            crudo = f.get(f"val_{variante.id}") or ""
            valores = [v.strip() for v in crudo.replace(";", ",").split(",") if v.strip()]
            variantes[str(variante.id)] = valores

    return {
        "nombre": (f.get("nombre") or "").strip(),
        "tipo": (f.get("tipo") or "").strip(),
        "disponible_pos": flag("disponible_pos", True),
        "disponible_antivirus": flag("disponible_antivirus", False),
        "precio": (f.get("precio") or "").strip(),
        "impuesto_id": (f.get("impuesto_id") or "").strip(),
        "categoria_id": (f.get("categoria_id") or "").strip(),
        "descripcion_ticket": (f.get("descripcion_ticket") or "").strip(),
        "foto": (f.get("foto_actual") or "").strip(),
        "quitar_foto": flag("quitar_foto", False),
        "codigo_barras": (f.get("codigo_barras") or "").strip(),
        "rastreo": (f.get("rastreo") or "").strip(),
        "stock": (f.get("stock") or "").strip(),
        "variantes": variantes,
    }


def _validar(datos: dict, impuestos: list[Impuesto], catalogo: list[Variante],
             producto_id: int | None = None) -> dict:
    errores: dict[str, str] = {}

    # ---------------------------------------------------------- básico
    if not datos["nombre"]:
        errores["nombre"] = "El nombre es obligatorio."
    elif len(datos["nombre"]) > LONG_NOMBRE:
        errores["nombre"] = f"Máximo {LONG_NOMBRE} caracteres."

    if datos["tipo"] not in TIPOS:
        errores["tipo"] = "Elige un tipo de producto (Bien o Servicio)."

    if datos["rastreo"] not in RASTREOS:
        errores["rastreo"] = "Elige el tipo de control de stock."

    # ---------------------------------------------------------- precio
    precio = _decimal(datos["precio"])
    if precio is None:
        errores["precio"] = "Indica un precio numérico (por ejemplo 120 o 19,99)."
    elif precio < 0:
        errores["precio"] = "El precio no puede ser negativo."
    elif precio.as_tuple().exponent < -2:
        errores["precio"] = "Máximo 2 decimales."

    # ---------------------------------------------------------- impuesto
    impuesto_id = None
    if not datos["impuesto_id"]:
        errores["impuesto_id"] = "Elige un impuesto de ventas."
    else:
        try:
            impuesto_id = int(datos["impuesto_id"])
        except ValueError:
            impuesto_id = None
        if impuesto_id is None or not any(i.id == impuesto_id for i in impuestos):
            errores["impuesto_id"] = "El impuesto elegido no existe."

    # ---------------------------------------------------------- categoría
    cat_id = (datos.get("categoria_id") or "").strip()
    if cat_id:
        try:
            cid = int(cat_id)
        except ValueError:
            cid = None
        if cid is None or db_session.get(CategoriaProducto, cid) is None:
            errores["categoria_id"] = "La categoría elegida no existe."

    # ---------------------------------------------------------- stock
    if datos["rastreo"] == "cantidad":
        stock = _decimal(datos["stock"])
        if stock is None:
            errores["stock"] = "Indica las unidades en stock (usa 0 si no hay)."
        elif stock < 0:
            errores["stock"] = "El stock no puede ser negativo."
        elif stock.as_tuple().exponent < -3:
            errores["stock"] = "Máximo 3 decimales."

    # ---------------------------------------------------------- código de barras
    barras = datos["codigo_barras"]
    if len(barras) > LONG_BARRAS:
        errores["codigo_barras"] = f"Máximo {LONG_BARRAS} caracteres."
    elif barras:
        stmt = select(Producto).where(Producto.codigo_barras == barras)
        if producto_id is not None:
            stmt = stmt.where(Producto.id != producto_id)
        if db_session.scalar(stmt) is not None:
            errores["codigo_barras"] = "Ya hay un producto con ese código de barras."

    # ---------------------------------------------------------- variantes
    if len(datos["descripcion_ticket"]) > 65535:
        errores["descripcion_ticket"] = "Texto demasiado largo."
    if len(datos["foto"]) > 255:
        errores["foto"] = "Ruta de foto demasiado larga."

    ids_catalogo = {v.id for v in catalogo}
    for vid, valores in datos["variantes"].items():
        try:
            variante_id = int(vid)
        except ValueError:
            continue
        if variante_id not in ids_catalogo:
            continue
        if not valores:
            nombre = next(v.nombre for v in catalogo if v.id == variante_id)
            errores[f"val_{variante_id}"] = (
                f"Indica al menos un valor para «{nombre}» o desmárcala."
            )
        elif any(len(v) > 60 for v in valores):
            errores[f"val_{variante_id}"] = "Cada valor admite máximo 60 caracteres."

    return errores


# ------------------------------------------------------------------ fotos


def _ruta_foto(nombre: str) -> Path:
    return Path(current_app.root_path).joinpath(*SUBDIRECTORIO_FOTO, nombre)


def _guardar_foto(actual: str | None) -> tuple[str | None, str | None]:
    """Devuelve (ruta_final, error). Conserva la actual si no se sube otra."""
    fichero = request.files.get("foto")
    nuevo = fichero is not None and fichero.filename

    if not nuevo:
        if request.form.get("quitar_foto") == "1":
            _borrar_foto(actual)
            return None, None
        return actual or None, None

    original = fichero.filename
    ext = os.path.splitext(original)[1].lower()
    if ext not in EXTENSIONES_FOTO:
        return actual, "Formato de foto no admitido (png, jpg, jpeg, webp, gif o svg)."

    datos = fichero.read()
    if len(datos) > MAX_FOTO_BYTES:
        return actual, "La foto supera el máximo de 2 MB."

    nombre = f"{uuid4().hex}{ext}"
    destino = _ruta_foto(nombre)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(datos)

    if actual and actual.startswith("/static/uploads/productos/"):
        _borrar_foto(actual)
    return f"/static/uploads/productos/{nombre}", None


def _borrar_foto(ruta: str | None) -> None:
    if not ruta or not ruta.startswith("/static/uploads/productos/"):
        return
    try:
        _ruta_foto(os.path.basename(ruta)).unlink(missing_ok=True)
    except OSError:  # pragma: no cover - no crítico
        pass


# ------------------------------------------------------------------ variantes


def _filas_variantes(producto: Producto | None) -> list[dict]:
    """Una fila por variante del catálogo: ¿activa en el producto y sus valores."""
    activas: dict[int, str] = {}
    if producto is not None:
        for pv in producto.variantes:
            activas[pv.variante_id] = ", ".join(v.valor for v in pv.valores)
    return [
        {
            "variante": v,
            "activa": v.id in activas,
            "valores": activas.get(v.id, ""),
        }
        for v in _catalogo_variantes()
    ]


def _filas_desde_datos(datos: dict) -> list[dict]:
    """Filas del formulario reconstruidas desde lo que envió el usuario (422)."""
    activas: dict[str, list[str]] = datos.get("variantes") or {}
    return [
        {
            "variante": v,
            "activa": str(v.id) in activas,
            "valores": ", ".join(activas.get(str(v.id), [])),
        }
        for v in _catalogo_variantes()
    ]


def _guardar_variantes(producto: Producto, datos: dict) -> None:
    """Reescribe las variantes del producto a partir del formulario."""
    for pv in list(producto.variantes):
        db_session.delete(pv)
    db_session.flush()

    for vid, valores in datos["variantes"].items():
        variante_id = int(vid)
        pv = ProductoVariante(producto_id=producto.id, variante_id=variante_id)
        db_session.add(pv)
        db_session.flush()
        for valor in valores:
            db_session.add(ProductoValor(producto_variante_id=pv.id, valor=valor))
    db_session.flush()


# ------------------------------------------------------------------ plantillas


def _formulario(titulo: str, boton: str, datos: dict, errores: dict,
                accion: str, producto_id=None, variantes_filas=None):
    return render_template(
        "productos/formulario.html",
        titulo=titulo,
        boton=boton,
        datos=datos,
        errores=errores,
        accion=accion,
        producto_id=producto_id,
        impuestos=_impuestos(),
        categorias=_categorias(),
        tipos=TIPOS,
        tipo_etiquetas=TIPO_ETIQUETAS,
        rastreos=RASTREOS,
        rastreo_etiquetas=RASTREO_ETIQUETAS,
        variantes_filas=variantes_filas if variantes_filas is not None else _filas_variantes(None),
        csrf_token=new_csrf(),
    )


# ------------------------------------------------------------------ rutas


def _af_config_ui():
    tipos_choices = [[t, TIPO_ETIQUETAS.get(t, t)] for t in TIPOS]
    rastreo_choices = [[r, RASTREO_ETIQUETAS.get(r, r)] for r in RASTREOS]
    return [
        {"key": "nombre", "label": "Nombre", "type": "text"},
        {"key": "codigo_barras", "label": "Código de barras", "type": "text"},
        {"key": "descripcion_ticket", "label": "Descripción de ticket", "type": "text"},
        {"key": "tipo", "label": "Tipo", "type": "choice", "choices": tipos_choices},
        {"key": "precio", "label": "Precio (€)", "type": "number"},
        {"key": "rastreo", "label": "Control de stock", "type": "choice", "choices": rastreo_choices},
        {"key": "stock", "label": "Stock", "type": "number"},
        {"key": "disponible_pos", "label": "Disponible en POS", "type": "bool"},
        {"key": "disponible_antivirus", "label": "Disponible en Antivirus", "type": "bool"},
    ]


AF_CAMPOS = {
    "nombre": {"expr": Producto.nombre, "type": "text"},
    "codigo_barras": {"expr": Producto.codigo_barras, "type": "text"},
    "descripcion_ticket": {"expr": Producto.descripcion_ticket, "type": "text"},
    "tipo": {"expr": Producto.tipo, "type": "choice"},
    "precio": {"expr": Producto.precio, "type": "number"},
    "rastreo": {"expr": Producto.rastreo, "type": "choice"},
    "stock": {"expr": Producto.stock, "type": "number"},
    "disponible_pos": {"expr": Producto.disponible_pos, "type": "bool"},
    "disponible_antivirus": {"expr": Producto.disponible_antivirus, "type": "bool"},
}


@bp.get("/")
@login_required
def lista():
    match, reglas = af.parsear(request.args)
    stmt = select(Producto).order_by(Producto.nombre.asc(), Producto.id.asc())
    stmt, n_aplicados = af.aplicar(stmt, AF_CAMPOS, match, reglas)
    productos = db_session.scalars(stmt).all()
    return render_template(
        "productos/lista.html",
        productos=productos,
        af_match=match,
        af_rules=af.serializar(reglas),
        af_rules_count=n_aplicados,
        af_config_json=json.dumps(_af_config_ui(), ensure_ascii=False),
        rastreo_etiquetas=RASTREO_ETIQUETAS,
        tipo_etiquetas=TIPO_ETIQUETAS,
        csrf_token=new_csrf(),
    )


@bp.route("/nuevo", methods=["GET", "POST"])
@login_required
def nuevo():
    if request.method == "GET":
        datos = {
            "nombre": "", "tipo": "bien", "disponible_pos": True, "disponible_antivirus": False, "precio": "",
            "impuesto_id": "", "categoria_id": "", "descripcion_ticket": "", "foto": None,
            "codigo_barras": "", "rastreo": "cantidad", "stock": "0",
            "variantes": {},
        }
        return _formulario("Nuevo producto", "Crear producto", datos, {}, "productos.nuevo")

    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("productos.nuevo"))

    impuestos = _impuestos()
    catalogo = _catalogo_variantes()
    datos = _leer_formulario(catalogo)
    errores = _validar(datos, impuestos, catalogo)
    if errores:
        return _formulario("Nuevo producto", "Crear producto", datos, errores,
                           "productos.nuevo",
                           variantes_filas=_filas_desde_datos(datos)), 422

    foto, error_foto = _guardar_foto(None)
    if error_foto:
        errores["foto"] = error_foto
        return _formulario("Nuevo producto", "Crear producto", datos, errores,
                           "productos.nuevo",
                           variantes_filas=_filas_desde_datos(datos)), 422

    producto = Producto(
        nombre=datos["nombre"],
        tipo=datos["tipo"],
        disponible_pos=datos["disponible_pos"],
        disponible_antivirus=datos["disponible_antivirus"],
        precio=_decimal(datos["precio"]),
        impuesto_id=int(datos["impuesto_id"]),
        categoria_id=int(datos["categoria_id"]) if datos.get("categoria_id") else None,
        descripcion_ticket=datos["descripcion_ticket"] or None,
        foto=foto,
        codigo_barras=datos["codigo_barras"] or None,
        rastreo=datos["rastreo"],
        stock=_decimal(datos["stock"]) or Decimal("0"),
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db_session.add(producto)
    db_session.flush()
    _guardar_variantes(producto, datos)
    db_session.commit()

    flash(f"Producto «{producto.nombre}» creado correctamente.", "success")
    return redirect(url_for("productos.lista"))


@bp.route("/<int:producto_id>/editar", methods=["GET", "POST"])
@login_required
def editar(producto_id: int):
    producto = db_session.get(Producto, producto_id)
    if producto is None:
        abort(404)

    if request.method == "GET":
        datos = {
            "nombre": producto.nombre,
            "tipo": producto.tipo,
            "disponible_pos": producto.disponible_pos,
            "disponible_antivirus": getattr(producto, "disponible_antivirus", False),
            # Se muestra con coma decimal (199,99) y _decimal() lo vuelve a leer.
            "precio": str(producto.precio).replace(".", ","),
            "impuesto_id": str(producto.impuesto_id),
            "categoria_id": str(producto.categoria_id or ""),
            "descripcion_ticket": producto.descripcion_ticket or "",
            "foto": producto.foto,
            "codigo_barras": producto.codigo_barras or "",
            "rastreo": producto.rastreo,
            "stock": str(producto.stock).replace(".", ","),
            "variantes": {},
        }
        return _formulario("Editar producto", "Guardar cambios", datos, {},
                           "productos.editar", producto.id,
                           variantes_filas=_filas_variantes(producto))

    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("productos.editar", producto_id=producto.id))

    impuestos = _impuestos()
    catalogo = _catalogo_variantes()
    datos = _leer_formulario(catalogo)
    errores = _validar(datos, impuestos, catalogo, producto.id)
    if errores:
        return _formulario("Editar producto", "Guardar cambios", datos, errores,
                           "productos.editar", producto.id,
                           variantes_filas=_filas_desde_datos(datos)), 422

    foto, error_foto = _guardar_foto(producto.foto)
    if error_foto:
        errores["foto"] = error_foto
        return _formulario("Editar producto", "Guardar cambios", datos, errores,
                           "productos.editar", producto.id,
                           variantes_filas=_filas_desde_datos(datos)), 422

    producto.nombre = datos["nombre"]
    producto.tipo = datos["tipo"]
    producto.disponible_pos = datos["disponible_pos"]
    producto.disponible_antivirus = datos["disponible_antivirus"]
    producto.precio = _decimal(datos["precio"])
    producto.impuesto_id = int(datos["impuesto_id"])
    producto.categoria_id = int(datos["categoria_id"]) if datos.get("categoria_id") else None
    producto.descripcion_ticket = datos["descripcion_ticket"] or None
    producto.foto = foto
    producto.codigo_barras = datos["codigo_barras"] or None
    producto.rastreo = datos["rastreo"]
    if datos["rastreo"] == "cantidad":
        producto.stock = _decimal(datos["stock"]) or Decimal("0")
    _guardar_variantes(producto, datos)
    producto.updated_at = utcnow()
    db_session.commit()

    flash(f"Producto «{producto.nombre}» actualizado.", "success")
    return redirect(url_for("productos.lista"))


@bp.post("/<int:producto_id>/eliminar")
@login_required
def eliminar(producto_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida: recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("productos.lista"))

    producto = db_session.get(Producto, producto_id)
    if producto is None:
        abort(404)

    nombre = producto.nombre
    foto = producto.foto
    db_session.delete(producto)
    db_session.commit()
    _borrar_foto(foto)

    flash(f"Producto «{nombre}» eliminado.", "info")
    return redirect(url_for("productos.lista"))


# ------------------------------------------------------------------ series


def _valores_serie_formulario(producto: Producto) -> list[dict]:
    """Selects para cada variante activa del producto (con sus valores)."""
    filas = []
    for pv in producto.variantes:
        opciones = sorted(v.valor for v in pv.valores)
        if opciones:
            filas.append({"variante": pv.variante, "opciones": opciones})
    return filas


@bp.get("/<int:producto_id>/series")
@login_required
def series(producto_id: int):
    producto = db_session.get(Producto, producto_id)
    if producto is None:
        abort(404)

    unidades = db_session.scalars(
        select(Serie)
        .where(Serie.producto_id == producto.id)
        .order_by(Serie.estado.asc(), Serie.numero_serie.asc())
    ).all()
    return render_template(
        "productos/series.html",
        producto=producto,
        unidades=unidades,
        estados=ESTADOS_SERIE,
        estado_etiquetas=ESTADO_ETIQUETAS,
        selects=_valores_serie_formulario(producto),
        csrf_token=new_csrf(),
        error=request.args.get("error") or None,
    )


@bp.post("/<int:producto_id>/series/nueva")
@login_required
def series_nueva(producto_id: int):
    producto = db_session.get(Producto, producto_id)
    if producto is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("productos.series", producto_id=producto.id))

    numero = (request.form.get("numero_serie") or "").strip()
    estado = (request.form.get("estado") or "disponible").strip()

    def error(msg: str):
        return redirect(url_for("productos.series", producto_id=producto.id, error=msg))

    if not numero:
        return error("El número de serie / IMEI es obligatorio.")
    if len(numero) > 64:
        return error("Máximo 64 caracteres en el número de serie.")

    # Si parece un IMEI/IMEISV (15 o 16 dígitos), se normaliza y valida.
    imei_norm = normalizar_imei(numero)
    if re.fullmatch(r"\d{15,16}", imei_norm):
        if not imei_luhn_valido(imei_norm):
            return error("El IMEI no es válido (no supera la verificación del dígito de control).")
        numero = imei_norm

    if estado not in ESTADOS_SERIE:
        return error("Estado no válido.")
    duplicada = db_session.scalar(
        select(Serie).where(Serie.producto_id == producto.id, Serie.numero_serie == numero)
    )
    if duplicada is not None:
        return error(f"Ya existe la unidad «{numero}» en este producto.")

    selects = _valores_serie_formulario(producto)
    elegidos: list[tuple[int, str]] = []
    for fila in selects:
        valor = (request.form.get(f"valor_{fila['variante'].id}") or "").strip()
        if not valor:
            return error(f"Selecciona un valor para «{fila['variante'].nombre}».")
        if valor not in fila["opciones"]:
            return error(f"Valor no permitido para «{fila['variante'].nombre}».")
        elegidos.append((fila["variante"].id, valor))

    serie = Serie(
        producto_id=producto.id,
        numero_serie=numero,
        estado=estado,
        created_at=utcnow(),
    )
    db_session.add(serie)
    db_session.flush()
    for variante_id, valor in elegidos:
        db_session.add(SerieValor(serie_id=serie.id, variante_id=variante_id, valor=valor))
    db_session.commit()

    flash(f"Unidad «{numero}» añadida.", "success")
    return redirect(url_for("productos.series", producto_id=producto.id))


@bp.post("/<int:producto_id>/series/<int:serie_id>/estado")
@login_required
def series_estado(producto_id: int, serie_id: int):
    producto = db_session.get(Producto, producto_id)
    serie = db_session.get(Serie, serie_id)
    if producto is None or serie is None or serie.producto_id != producto.id:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida: recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("productos.series", producto_id=producto.id))

    estado = (request.form.get("estado") or "").strip()
    if estado not in ESTADOS_SERIE:
        flash("Estado no válido.", "error")
        return redirect(url_for("productos.series", producto_id=producto.id))

    serie.estado = estado
    db_session.commit()
    flash(f"Unidad «{serie.numero_serie}»: {ESTADO_ETIQUETAS[estado]}.", "success")
    return redirect(url_for("productos.series", producto_id=producto.id))


@bp.post("/<int:producto_id>/series/<int:serie_id>/eliminar")
@login_required
def series_eliminar(producto_id: int, serie_id: int):
    producto = db_session.get(Producto, producto_id)
    serie = db_session.get(Serie, serie_id)
    if producto is None or serie is None or serie.producto_id != producto.id:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida: recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("productos.series", producto_id=producto.id))

    numero = serie.numero_serie
    db_session.delete(serie)
    db_session.commit()
    flash(f"Unidad «{numero}» eliminada.", "info")
    return redirect(url_for("productos.series", producto_id=producto.id))
