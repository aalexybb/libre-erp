"""Módulo Reparaciones: fichas de reparación de dispositivos."""

import base64
import json
import re
import secrets
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, urlencode

from datetime import date, datetime, timedelta, timezone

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
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import String, cast, func, or_, select

from .correo import enviar_correo_reparacion, enviar_presupuesto_reparacion
from .db import db_session
from .decorators import login_required
from . import filtros as af
from . import opciones_reparacion as opciones
from . import archivo, cobros_odoo, whatsapp
from .filters import money
from .models import (
    Agente,
    Cliente,
    CorreoReparacion,
    Dispositivo,
    Encargo,
    HistorialReparacion,
    LineaTicket,
    MetodoPago,
    Producto,
    REPARACION_ESTADO_ETIQUETAS,
    REPARACION_ESTADOS,
    Reparacion,
    Solucion,
    Tecnico,
    Ticket,
    utcnow,
)
from .pos import caja_abierta, cajero_actual
from .qr_util import qr_data_uri, url_qr_ficha
from .reparacion_pdf import generar_orden_pdf
from .session import csrf_ok, new_csrf, safe_next
from .validators import (
    aviso_imei,
    error_dni_nie,
    error_imei,
    normalizar_documento,
    normalizar_imei,
)

bp = Blueprint("reparaciones", __name__, url_prefix="/reparaciones")

# Transiciones permitidas: estado_actual -> (accion, estado_nuevo, etiqueta_boton)
TRANSICIONES = {
    "nuevo": [("confirmar", "confirmado", "Confirmar")],
    "confirmado": [("iniciar", "en_reparacion", "Iniciar reparación")],
    "en_reparacion": [("finalizar", "reparado", "Finalizar reparación")],
    "reparado": [("entregar", "entregado", "Entregar")],
}

# Estados desde los que se puede cancelar (no terminales salvo cancelado/entregado).
CANCELABLES = {"nuevo", "confirmado", "en_reparacion", "reparado"}


def _presupuesto_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="dev-auth/presupuesto")


def _presupuesto_form_token(token: str) -> str:
    return _presupuesto_serializer().dumps({"t": token})


def _presupuesto_form_token_ok(token: str, form_token: str | None) -> bool:
    if not form_token:
        return False
    try:
        data = _presupuesto_serializer().loads(form_token, max_age=60 * 60 * 24)
        return data.get("t") == token
    except BadSignature:
        return False


def _url_presupuesto(rep: Reparacion) -> str:
    base = (current_app.config.get("PORTAL_BASE_URL") or "").rstrip("/")
    if base:
        return f"{base}/presupuesto/{rep.presupuesto_token}"
    url = url_for("reparaciones.presupuesto_publico", token=rep.presupuesto_token, _external=True)
    # Asegurar https si la URL pública configurada es HTTPS y el proxy no propagó el esquema
    base_publica = (current_app.config.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    if base_publica.startswith("https://") and url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url


def _url_seguimiento(rep: Reparacion) -> str:
    base = (current_app.config.get("PORTAL_BASE_URL") or "").rstrip("/")
    if base and rep.seguimiento_token:
        return f"{base}/seguimiento/{rep.seguimiento_token}"
    return ""


def _cliente_actual(cliente_id):
    """Datos mínimos del cliente seleccionado (para el selector AJAX)."""
    if not cliente_id:
        return None
    try:
        cliente = db_session.get(Cliente, int(cliente_id))
    except (TypeError, ValueError):
        return None
    if cliente is None:
        return None
    return {
        "id": cliente.id,
        "nombre": cliente.nombre,
        "detalle": " · ".join(v for v in (cliente.telefono, cliente.correo) if v),
    }


def _orden_modelo_apple(nombre: str):
    """Clave de orden para modelos Apple: más nuevo/alto primero."""
    n = (nombre or "").strip()
    nl = n.lower()
    # iPhone primero, luego iPad, luego Watch, luego otros
    if nl.startswith("iphone"):
        tipo = 0
    elif nl.startswith("ipad"):
        tipo = 1
    elif nl.startswith("apple watch") or nl.startswith("watch"):
        tipo = 2
    else:
        tipo = 3
    # número de generación
    m = re.search(r"(\d+)", nl)
    gen = int(m.group(1)) if m else 0
    # tier dentro de generación (mayor = más arriba)
    tier = 0
    if "pro max" in nl:
        tier = 5
    elif "pro" in nl:
        tier = 4
    elif "air" in nl:
        tier = 3
    elif "plus" in nl or "max" in nl:
        tier = 2
    elif "mini" in nl:
        tier = 1
    elif "e" in re.sub(r"iphone\s*\d+", "", nl):  # 16e, 17e
        tier = -1
    # iPhone Air (sin número) = generación 17
    if nl == "iphone air":
        gen = 17
        tier = 3
    # SE trata especial: ubicar por generación aproximada
    if nl.startswith("iphone se"):
        tipo = 0
        y = re.search(r"(20\d{2})", nl)
        se_year = int(y.group(1)) if y else 2016
        se_gen_map = {2016: 6, 2020: 9, 2022: 11, 2024: 14}
        gen = se_gen_map.get(se_year, 8)
        tier = 0
        return (tipo, -gen, -tier, -se_year, nl)
    # Queremos desc por gen, desc por tier
    return (tipo, -gen, -tier, 0, nl)


@bp.get("/api/catalogo-modelos")
@login_required
def api_catalogo_modelos():
    """Devuelve modelos del catálogo local (GSMArena) para una marca."""
    marca = (request.args.get("marca") or "").strip()
    if not marca:
        return jsonify({"ok": True, "models": []})
    nombres = []
    # 1) SQLite local (montado en el contenedor o ruta del host)
    for db_path in ("/data/gsmarena-catalog/catalog.sqlite3",):
        try:
            import sqlite3
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                rows = con.execute(
                    "SELECT name FROM models WHERE brand_name = ? COLLATE NOCASE ORDER BY name COLLATE NOCASE",
                    (marca,),
                ).fetchall()
                nombres = [r[0] for r in rows if r and r[0]]
            finally:
                con.close()
            if nombres:
                break
        except Exception:
            continue
    # 2) Fallback: API local del sincronizador
    if not nombres:
        try:
            import urllib.parse
            import urllib.request as _ur
            url = "http://127.0.0.1:8099/models?brand=" + urllib.parse.quote(marca) + "&limit=2000"
            req = _ur.Request(url, headers={"Accept": "application/json"})
            with _ur.urlopen(req, timeout=5) as r:
                data = json.loads(r.read().decode("utf-8"))
            nombres = [m.get("name") for m in (data.get("models") or []) if m.get("name")]
        except Exception:
            nombres = []
    seen = set()
    out = []
    for name in nombres:
        key = name.strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(name.strip())

    # Uso real: cuenta cuántas veces se ha seleccionado cada modelo para esta marca
    uso = {}
    try:
        from .models import Dispositivo
        from sqlalchemy import func
        filas = db_session.execute(
            select(Dispositivo.nombre, func.count())
            .where(func.lower(Dispositivo.marca) == marca.lower())
            .where(Dispositivo.nombre.isnot(None))
            .group_by(Dispositivo.nombre)
        ).all()
        for nombre, cuenta in filas:
            if nombre:
                uso[nombre.strip().lower()] = int(cuenta or 0)
    except Exception:
        uso = {}

    def clave_orden(nombre):
        n = (nombre or "").strip()
        freq = uso.get(n.lower(), 0)
        # más usado primero; luego orden "natural" Apple
        if marca.lower() == "apple":
            return (-freq, _orden_modelo_apple(n))
        return (-freq, n.lower())

    out.sort(key=clave_orden)
    return jsonify({"ok": True, "models": out})


def _garantia_por_defecto() -> date:
    """12 meses de garantía desde hoy (29 de febrero incluido)."""
    hoy = utcnow().date()
    try:
        return hoy.replace(year=hoy.year + 1)
    except ValueError:
        return hoy.replace(year=hoy.year + 1, day=28)


def _tecnicos(activos_solo: bool = False):
    stmt = select(Tecnico).order_by(Tecnico.nombre.asc())
    if activos_solo:
        stmt = stmt.where(Tecnico.activo.is_(True))
    return db_session.scalars(stmt).all()


def _soluciones(activas_solo: bool = True):
    stmt = select(Solucion).order_by(Solucion.nombre.asc())
    if activas_solo:
        stmt = stmt.where(Solucion.activo.is_(True))
    return db_session.scalars(stmt).all()


def _resolver_solucion(form) -> str | None:
    """Solución(es) elegida(s) en la ficha.

    La ficha manda `solucion` como lista separada por comas (multi-selección,
    mismo patrón que las fallas). Por compatibilidad también acepta el formato
    antiguo `solucion_id` + `solucion_nueva`.
    """
    # Formato nuevo: campo oculto con valores separados por comas.
    if "solucion" in form and "solucion_id" not in form and "solucion_nueva" not in form:
        raw = (form.get("solucion") or "")
        if not raw.strip():
            return None
        partes = [re.sub(r"\s+", " ", p).strip() for p in raw.split(",")]
        partes = [p for p in partes if p]
        # dedupe preservando orden
        vistas: set[str] = set()
        nombres: list[str] = []
        for p in partes:
            k = p.lower()
            if k in vistas:
                continue
            vistas.add(k)
            nombres.append(p[:255])
        return ", ".join(nombres) if nombres else None

    # Compatibilidad: selector simple anterior (id + nueva).
    nueva = re.sub(r"\s+", " ", (form.get("solucion_nueva") or "").strip())
    if nueva:
        nombre = nueva[:255]
        existente = db_session.scalar(
            select(Solucion).where(func.lower(Solucion.nombre) == nombre.lower())
        )
        if existente is None:
            existente = Solucion(nombre=nombre, activo=True, created_at=utcnow())
            db_session.add(existente)
            db_session.flush()
        elif not existente.activo:
            existente.activo = True
        return existente.nombre

    solucion_id = (form.get("solucion_id") or "").strip()
    if solucion_id.isdigit():
        elegida = db_session.get(Solucion, int(solucion_id))
        if elegida is not None and elegida.activo:
            return elegida.nombre
        return None

    raw = (form.get("solucion") or "").strip()
    return raw or None


def _parse_precio(valor: str):
    """Devuelve Decimal o None (pendiente). Lanza ValueError si no es válido."""
    valor = (valor or "").strip()
    if not valor:
        return None
    # Acepta coma decimal.
    valor = valor.replace(",", ".")
    try:
        numero = Decimal(valor)
    except InvalidOperation:
        raise ValueError("El precio no es un número válido.")
    if numero < 0:
        raise ValueError("El precio no puede ser negativo.")
    return numero.quantize(Decimal("0.01"))


def _parse_ajuste(valor: str) -> Decimal:
    """Ajuste del cobro: positivo suma y negativo resta.

    Acepta «10», «+10», «-10» y «_10» (la barra baja también resta), con coma
    decimal. Vacío = 0,00.
    """
    valor = (valor or "").strip()
    if not valor:
        return Decimal("0.00")
    # '_' y el signo menos tipográfico cuentan como negativo.
    valor = valor.replace("_", "-").replace("−", "-").replace("–", "-").replace(",", ".")
    signo = Decimal("1")
    if valor.startswith("-"):
        signo = Decimal("-1")
        valor = valor[1:]
    elif valor.startswith("+"):
        valor = valor[1:]
    valor = valor.replace(" ", "")
    try:
        numero = Decimal(valor)
    except InvalidOperation:
        raise ValueError("El ajuste no es un importe válido.")
    if not numero.is_finite():
        raise ValueError("El ajuste no es un importe válido.")
    return (numero * signo).quantize(Decimal("0.01"))


def _leer_dispositivo_form():
    imei = normalizar_imei(request.form.get("disp_imei") or "")
    # Marca, color y falla son desplegables con opción «Otro»: en ese caso el
    # valor bueno es el del campo de texto auxiliar.
    return {
        "nombre": (request.form.get("disp_nombre") or "").strip(),
        "marca": opciones.resolver(
            request.form.get("disp_marca"), request.form.get("disp_marca_otro")
        ),
        "imei": imei,
        "color": opciones.resolver(
            request.form.get("disp_color"), request.form.get("disp_color_otro")
        ),
        "falla": opciones.resolver(
            request.form.get("disp_falla"), request.form.get("disp_falla_otro")
        ),
        "estado_estetico": (request.form.get("disp_estado_estetico") or "").strip(),
    }


def _validar_dispositivo(disp):
    errores = {}
    if not disp.get("nombre"):
        errores["disp_nombre"] = "El nombre del dispositivo es obligatorio."
    err = error_imei(disp.get("imei", ""))
    if err:
        errores["disp_imei"] = err
    return errores


# ------------------------------------------------------------------ daños

# Lados del dibujo del móvil donde se pueden marcar daños.
LADOS_DANO = ("front", "back")
MAX_DANOS = 60


def _normalizar_danos(texto: str | None) -> list[dict]:
    """Valida el JSON de marcas de daño: [{"lado": "front|back", "x": 0..1, "y": 0..1}]."""
    if not texto:
        return []
    try:
        datos = json.loads(texto)
    except (TypeError, ValueError):
        return []
    if not isinstance(datos, list):
        return []
    limpios = []
    for item in datos:
        if not isinstance(item, dict):
            continue
        lado = item.get("lado")
        if lado not in LADOS_DANO:
            continue
        try:
            x = float(item.get("x"))
            y = float(item.get("y"))
        except (TypeError, ValueError):
            continue
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            continue
        limpios.append({"lado": lado, "x": round(x, 4), "y": round(y, 4)})
        if len(limpios) >= MAX_DANOS:
            break
    return limpios


def _danos_rep(rep) -> list[dict]:
    """Marcas de daño guardadas en el dispositivo de la reparación."""
    disp = getattr(rep, "dispositivo", None)
    return _normalizar_danos(getattr(disp, "danos", None)) if disp is not None else []


def _validar_nueva(datos, disp):
    errores = _validar_dispositivo(disp)
    if not datos.get("cliente_id"):
        errores["cliente_id"] = "Selecciona un cliente."
    if datos.get("precio_error"):
        errores["precio"] = datos["precio_error"]
    return errores


def _af_config_ui():
    estado_choices = [[e, REPARACION_ESTADO_ETIQUETAS.get(e, e)] for e in REPARACION_ESTADOS]
    return [
        {"key": "cliente_nombre", "label": "Cliente (nombre)", "type": "text"},
        {"key": "cliente_dni", "label": "Cliente (DNI/NIF)", "type": "text"},
        {"key": "cliente_telefono", "label": "Cliente (teléfono)", "type": "text"},
        {"key": "cliente_correo", "label": "Cliente (correo)", "type": "text"},
        {"key": "dispositivo_nombre", "label": "Dispositivo (nombre/modelo)", "type": "text"},
        {"key": "dispositivo_marca", "label": "Dispositivo (marca)", "type": "text"},
        {"key": "dispositivo_imei", "label": "Dispositivo (IMEI)", "type": "text"},
        {"key": "dispositivo_color", "label": "Dispositivo (color)", "type": "text"},
        {"key": "falla", "label": "Falla", "type": "text"},
        {"key": "estado_estetico", "label": "Estado estético", "type": "text"},
        {"key": "descripcion", "label": "Descripción reparación", "type": "text"},
        {"key": "solucion", "label": "Solución", "type": "text"},
        {"key": "notas_internas", "label": "Notas internas", "type": "text"},
        {"key": "estado", "label": "Estado", "type": "choice", "choices": estado_choices},
        {"key": "tecnico", "label": "Técnico", "type": "text"},
        {"key": "precio", "label": "Precio (€)", "type": "number"},
        {"key": "fecha_creacion", "label": "Fecha de creación", "type": "date"},
        {"key": "garantia_hasta", "label": "Garantía hasta", "type": "date"},
    ]


AF_CAMPOS = {
    "cliente_nombre": {"expr": Cliente.nombre, "type": "text"},
    "cliente_dni": {"expr": Cliente.dni, "type": "text"},
    "cliente_telefono": {"expr": Cliente.telefono, "type": "text"},
    "cliente_correo": {"expr": Cliente.correo, "type": "text"},
    "dispositivo_nombre": {"expr": Dispositivo.nombre, "type": "text"},
    "dispositivo_marca": {"expr": Dispositivo.marca, "type": "text"},
    "dispositivo_imei": {"expr": Dispositivo.imei, "type": "text"},
    "dispositivo_color": {"expr": Dispositivo.color, "type": "text"},
    "falla": {"expr": Dispositivo.falla, "type": "text"},
    "estado_estetico": {"expr": Dispositivo.estado_estetico, "type": "text"},
    "descripcion": {"expr": Reparacion.descripcion, "type": "text"},
    "solucion": {"expr": Reparacion.solucion, "type": "text"},
    "notas_internas": {"expr": Reparacion.notas_internas, "type": "text"},
    "estado": {"expr": Reparacion.estado, "type": "choice"},
    "tecnico": {"expr": Tecnico.nombre, "type": "text"},
    "precio": {"expr": Reparacion.precio, "type": "number"},
    "fecha_creacion": {"expr": Reparacion.created_at, "type": "date"},
    "garantia_hasta": {"expr": Reparacion.garantia_hasta, "type": "date"},
}


# Buscador inteligente del listado: campos por los que se puede filtrar.
CRITERIOS_BUSQUEDA = {
    "cliente": "Cliente",
    "nrep": "Nº reparación",
    "telefono": "Teléfono",
    "imei": "IMEI",
}


def _url_sin_af() -> str:
    """URL del listado quitando los filtros avanzados (conserva los criterios)."""
    pares = [
        (clave, v)
        for clave, v in request.args.items(multi=True)
        if clave not in ("af_match", "af_filters")
    ]
    base = url_for("reparaciones.lista")
    return f"{base}?{urlencode(pares)}" if pares else base


def _url_sin(campo: str, valor: str) -> str:
    """URL del listado quitando un criterio concreto y conservando el resto."""
    pares = [
        (clave, v)
        for clave, v in request.args.items(multi=True)
        if not (clave == campo and v == valor)
    ]
    base = url_for("reparaciones.lista")
    return f"{base}?{urlencode(pares)}" if pares else base


# ------------------------------------------------------------------ agentes
#
# Al entrar al módulo de reparaciones se elige un agente (igual que el cajero
# del POS de Odoo). El PIN de 4 dígitos es opcional por agente.

RUTAS_SIN_AGENTE = {
    "reparaciones.entrar",
    "reparaciones.agentes",
    "reparaciones.agente_crear",
    "reparaciones.agente_guardar",
    "reparaciones.agente_salir",
}

# Minutos de inactividad dentro de reparaciones antes de pedir el agente otra vez.
AGENTE_MINUTOS_INACTIVIDAD = 5


@bp.before_request
def _exigir_agente():
    """No deja entrar al módulo de reparaciones sin agente y caduca a los 5 min."""
    if request.endpoint in RUTAS_SIN_AGENTE:
        return None
    if not session.get("agente_id"):
        destino = request.full_path if request.query_string else request.path
        return redirect(url_for("reparaciones.entrar", next=destino))
    ahora = time.time()
    ultimo = session.get("agente_ultimo") or 0
    if ahora - ultimo > AGENTE_MINUTOS_INACTIVIDAD * 60:
        session.pop("agente_id", None)
        session.pop("agente_nombre", None)
        session.pop("agente_ultimo", None)
        flash("La sessió de l'agent ha caducat per inactivitat. Torna a triar agent.", "info")
        destino = request.full_path if request.query_string else request.path
        return redirect(url_for("reparaciones.entrar", next=destino))
    session["agente_ultimo"] = ahora
    return None


def _agente_valido(pin: str) -> bool:
    """PIN vacío (sin PIN) o exactamente 4 dígitos."""
    return not pin or (pin.isdigit() and len(pin) == 4)


@bp.route("/entrar", methods=["GET", "POST"])
@login_required
def entrar():
    """Selección de agente (con PIN si lo tiene)."""
    if request.method == "POST":
        crudo = (request.form.get("agente_id") or "").strip()
        agente = db_session.get(Agente, int(crudo)) if crudo.isdigit() else None
        if agente is None or not agente.activo:
            flash("Ese agente no está disponible.", "error")
            return redirect(url_for("reparaciones.entrar"))
        pin = (request.form.get("pin") or "").strip()
        next_url = (request.form.get("next") or request.args.get("next") or "").strip()
        if agente.pin and pin != agente.pin:
            if pin:
                flash("PIN incorrecto.", "error")
            return redirect(url_for("reparaciones.entrar", agente_id=agente.id, next=next_url or None))
        session["agente_id"] = agente.id
        session["agente_nombre"] = agente.nombre
        session["agente_ultimo"] = time.time()
        destino = (request.form.get("next") or request.args.get("next") or "").strip()
        # Solo permitir rutas internas de reparaciones (evita volver a inicio u otras zonas).
        if (not destino.startswith("/reparaciones") or destino.startswith("//")
                or destino.startswith("/reparaciones/entrar")):
            destino = url_for("reparaciones.lista")
        return redirect(destino)

    agente = None
    crudo = (request.args.get("agente_id") or "").strip()
    if crudo.isdigit():
        agente = db_session.get(Agente, int(crudo))
        if agente is not None and not agente.activo:
            agente = None
    agentes = db_session.scalars(
        select(Agente).where(Agente.activo.is_(True)).order_by(Agente.nombre.asc())
    ).all()
    return render_template(
        "reparaciones/entrar.html",
        agentes=agentes,
        agente=agente,
        next_url=(request.args.get("next") or "").strip(),
    )


@bp.post("/agente/salir")
@login_required
def agente_salir():
    session.pop("agente_id", None)
    session.pop("agente_nombre", None)
    session.pop("agente_ultimo", None)
    return redirect(url_for("reparaciones.entrar"))


@bp.get("/agentes")
@login_required
def agentes():
    lista_agentes = db_session.scalars(select(Agente).order_by(Agente.nombre.asc())).all()
    return render_template(
        "reparaciones/agentes.html", agentes=lista_agentes, csrf_token=new_csrf()
    )


@bp.post("/agentes")
@login_required
def agente_crear():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("La petición ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("reparaciones.agentes"))
    nombre = (request.form.get("nombre") or "").strip()
    pin = (request.form.get("pin") or "").strip()
    if not nombre:
        flash("El nombre del agente es obligatorio.", "error")
    elif not _agente_valido(pin):
        flash("El PIN debe ser de 4 dígitos (o dejarse vacío).", "error")
    elif db_session.scalar(select(Agente).where(Agente.nombre == nombre)) is not None:
        flash("Ya existe un agente con ese nombre.", "error")
    else:
        db_session.add(
            Agente(nombre=nombre, pin=pin or None, activo=True,
                   created_at=utcnow(), updated_at=utcnow())
        )
        db_session.commit()
        flash(f"Agente «{nombre}» creado.", "success")
    return redirect(url_for("reparaciones.agentes"))


@bp.post("/agentes/<int:agente_id>")
@login_required
def agente_guardar(agente_id: int):
    agente = db_session.get(Agente, agente_id)
    if agente is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("La petición ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("reparaciones.agentes"))
    nombre = (request.form.get("nombre") or "").strip()
    pin = (request.form.get("pin") or "").strip()
    activo = request.form.get("activo") == "1"
    if not nombre:
        flash("El nombre del agente es obligatorio.", "error")
    elif not _agente_valido(pin):
        flash("El PIN debe ser de 4 dígitos (o dejarse vacío).", "error")
    elif db_session.scalar(
        select(Agente).where(Agente.nombre == nombre, Agente.id != agente.id)
    ) is not None:
        flash("Ya existe otro agente con ese nombre.", "error")
    else:
        agente.nombre = nombre
        agente.pin = pin or None
        agente.activo = activo
        agente.updated_at = utcnow()
        db_session.commit()
        flash(f"Agente «{nombre}» actualizado.", "success")
    return redirect(url_for("reparaciones.agentes"))


@bp.get("/")
@login_required
def lista():
    match, reglas = af.parsear(request.args)
    # Búsqueda rápida: cliente, modelo/marca del dispositivo y nº de reparación.
    q = (request.args.get("q") or "").strip()
    stmt = (
        select(Reparacion)
        .join(Cliente, Reparacion.cliente_id == Cliente.id)
        .outerjoin(Dispositivo, Dispositivo.reparacion_id == Reparacion.id)
        .outerjoin(Tecnico, Reparacion.tecnico_id == Tecnico.id)
        .order_by(Reparacion.id.desc())
    )
    stmt, n_aplicados = af.aplicar(stmt, AF_CAMPOS, match, reglas)
    numero = func.concat("REP-", cast(Reparacion.id, String))

    if q:
        # Búsqueda rápida antigua (se mantiene por enlaces guardados):
        # cliente, modelo/marca del dispositivo y nº de reparación.
        for token in q.split():
            like = f"%{token}%"
            stmt = stmt.where(
                or_(
                    Cliente.nombre.ilike(like),
                    Dispositivo.nombre.ilike(like),
                    Dispositivo.marca.ilike(like),
                    numero.ilike(like),
                )
            )

    # Buscador inteligente: un criterio por campo, acumulables.
    # Dentro de un mismo campo basta con uno (O); entre campos, todos (Y).
    criterios = {
        campo: [v.strip() for v in request.args.getlist(campo) if v.strip()]
        for campo in CRITERIOS_BUSQUEDA
    }
    for campo, valores in criterios.items():
        if not valores:
            continue
        condiciones = []
        for valor in valores:
            like = f"%{valor}%"
            if campo == "cliente":
                condiciones.append(Cliente.nombre.ilike(like))
            elif campo == "nrep":
                # REP-10: se busca sobre el número ya formateado, así «10»
                # o «REP-10» encuentran la misma ficha.
                condiciones.append(numero.ilike(like))
                digitos = re.sub(r"\D", "", valor)
                if digitos.isdigit() and len(digitos) <= 9:
                    condiciones.append(Reparacion.id == int(digitos))
            elif campo == "telefono":
                condiciones.append(Cliente.telefono.ilike(like))
                digitos = re.sub(r"\D", "", valor)
                if digitos and digitos != valor:
                    condiciones.append(
                        func.replace(func.replace(Cliente.telefono, " ", ""), "-", "").ilike(
                            f"%{digitos}%"
                        )
                    )
            elif campo == "imei":
                condiciones.append(Dispositivo.imei.ilike(like))
                digitos = re.sub(r"\D", "", valor)
                if digitos and digitos != valor:
                    # El IMEI se puede escribir con espacios o guiones.
                    condiciones.append(
                        func.replace(
                            func.replace(func.replace(Dispositivo.imei, " ", ""), "-", ""),
                            ".",
                            "",
                        ).ilike(f"%{digitos}%")
                    )
        if condiciones:
            stmt = stmt.where(or_(*condiciones))

    criterios_activos = [
        {
            "campo": campo,
            "valor": valor,
            "etiqueta": CRITERIOS_BUSQUEDA[campo],
            "quitar": _url_sin(campo, valor),
        }
        for campo, valores in criterios.items()
        for valor in valores
    ]

    # Paginación: el listado crece con los años y no conviene cargarlo entero.
    POR_PAGINA = 100
    try:
        pagina = max(1, int(request.args.get("pagina") or 1))
    except ValueError:
        pagina = 1
    total = db_session.scalar(
        stmt.order_by(None).with_only_columns(
            func.count(func.distinct(Reparacion.id)), maintain_column_froms=True
        )
    ) or 0
    total_paginas = max(1, (total + POR_PAGINA - 1) // POR_PAGINA)
    pagina = min(pagina, total_paginas)
    reparaciones = db_session.scalars(
        stmt.limit(POR_PAGINA).offset((pagina - 1) * POR_PAGINA)
    ).unique().all()

    # Contadores de pendientes (confirmadas y en taller): al pulsarlos se filtra.
    conteo_estados = dict(
        db_session.execute(
            select(Reparacion.estado, func.count(Reparacion.id))
            .where(Reparacion.estado.in_(("confirmado", "en_reparacion")))
            .group_by(Reparacion.estado)
        ).all()
    )

    def _url_estado(estado: str) -> str:
        regla = json.dumps(
            [{"field": "estado", "op": "eq", "value": estado}],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return url_for("reparaciones.lista", af_match="all", af_filters=regla)

    pares = [(k, v) for k, v in request.args.items(multi=True) if k != "pagina"]

    def _url_pagina(numero: int) -> str:
        return (
            f"{url_for('reparaciones.lista')}?"
            f"{urlencode(pares + [('pagina', str(numero))])}"
        )

    return render_template(
        "reparaciones/lista.html",
        reparaciones=reparaciones,
        q=q,
        criterios_activos=criterios_activos,
        quitar_af=_url_sin_af(),
        af_match=match,
        af_rules=af.serializar(reglas),
        af_rules_count=n_aplicados,
        af_config_json=json.dumps(_af_config_ui(), ensure_ascii=False),
        estados=REPARACION_ESTADOS,
        estado_etiquetas=REPARACION_ESTADO_ETIQUETAS,
        csrf_token=new_csrf(),
        pagina=pagina,
        total_paginas=total_paginas,
        total_reparaciones=total,
        hoy=utcnow().date(),
        url_pagina_anterior=_url_pagina(pagina - 1) if pagina > 1 else None,
        url_pagina_siguiente=_url_pagina(pagina + 1) if pagina < total_paginas else None,
        n_confirmadas=conteo_estados.get("confirmado", 0),
        n_en_reparacion=conteo_estados.get("en_reparacion", 0),
        url_estado_confirmado=_url_estado("confirmado"),
        url_estado_en_reparacion=_url_estado("en_reparacion"),
        volver_url=request.full_path.rstrip("?"),
    )


@bp.route("/nueva", methods=["GET", "POST"])
@login_required
def nueva():
    if request.method == "GET":
        datos = {"cliente_id": "", "descripcion": "", "precio": ""}
        disp = {k: "" for k in ("nombre", "marca", "imei", "color", "falla", "estado_estetico")}
        return render_template(
            "reparaciones/nueva.html",
            datos=datos,
            disp=disp,
            errores={},
            cliente_actual=None,
            csrf_token=new_csrf(),
        )

    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("reparaciones.nueva"))

    datos = {
        "cliente_id": (request.form.get("cliente_id") or "").strip(),
        "descripcion": (request.form.get("descripcion") or "").strip(),
        "precio": (request.form.get("precio") or "").strip(),
    }
    disp = _leer_dispositivo_form()

    # Precio: vacío = pendiente (None)
    precio_error = None
    precio = None
    try:
        precio = _parse_precio(datos["precio"])
    except ValueError as exc:
        precio_error = str(exc)
    datos["precio_error"] = precio_error

    errores = _validar_nueva(datos, disp)
    if errores:
        return render_template(
            "reparaciones/nueva.html",
            datos=datos,
            disp=disp,
            errores=errores,
            cliente_actual=_cliente_actual(datos["cliente_id"]),
            csrf_token=new_csrf(),
        ), 422

    cliente = db_session.get(Cliente, int(datos["cliente_id"]))
    if cliente is None:
        flash("El cliente seleccionado no existe.", "error")
        return redirect(url_for("reparaciones.nueva"))

    rep = Reparacion(
        cliente_id=cliente.id,
        descripcion=datos["descripcion"] or None,
        precio=precio,
        estado="nuevo",
        agente_nombre=session.get("agente_nombre") or None,
        seguimiento_token=secrets.token_urlsafe(24),
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db_session.add(rep)
    db_session.flush()  # para tener rep.id

    rep.dispositivo = Dispositivo(
        reparacion_id=rep.id,
        nombre=disp["nombre"],
        marca=disp["marca"] or None,
        imei=disp["imei"] or None,
        color=disp["color"] or None,
        falla=disp["falla"] or None,
        estado_estetico=disp["estado_estetico"] or None,
    )
    db_session.commit()
    flash(f"Reparación {rep.numero} creada.", "success")
    aviso = aviso_imei(disp.get("imei"))
    if aviso:
        flash(aviso, "warning")
    return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))


@bp.get("/<int:reparacion_id>")
@login_required
def ficha(reparacion_id: int):
    rep = db_session.get(Reparacion, reparacion_id)
    if rep is None:
        abort(404)
    return _render_ficha(rep)


CAMPOS_HISTORIAL = {
    "estado": "Estado",
    "precio": "Precio",
    "ajuste": "Ajuste",
    "descripcion": "Descripción",
    "solucion": "Solución",
    "tecnico_id": "Técnico",
    "cliente_id": "Cliente",
    "notas_internas": "Notas internas",
    "detalles": "Detalles",
    "pago_metodo": "Método de pago",
    "pago_entregado": "Pago entregado",
    "lleva_protector": "Protector",
    "garantia_hasta": "Garantía hasta",
    "ticket_id": "Ticket",
    "presupuesto_estado": "Presupuesto",
    "presupuesto_token": "Presupuesto",
    "presupuesto_dni": "DNI del presupuesto",
    "presupuesto_firma": "Firma del presupuesto",
    "presupuesto_firmado_at": "Presupuesto firmado",
    "presupuesto_firmado_ip": "IP de la firma",
    "presupuesto_firmado_ua": "Navegador de la firma",
    "presupuesto_enviado_at": "Presupuesto enviado",
    "seguimiento_token": "Seguimiento",
    "agente_nombre": "Agente",
    "dispositivo.nombre": "Dispositivo",
    "dispositivo.marca": "Marca",
    "dispositivo.imei": "IMEI",
    "dispositivo.color": "Color",
    "dispositivo.falla": "Falla",
    "dispositivo.estado_estetico": "Estado estético",
    "dispositivo.danos": "Daños",
}

HISTORIAL_LIMITE = 300


def _historial_rep(rep) -> list[dict]:
    """Entradas del historial de la reparación, ya listas para pintar."""
    filas = db_session.scalars(
        select(HistorialReparacion)
        .where(HistorialReparacion.reparacion_id == rep.id)
        .order_by(HistorialReparacion.id.desc())
        .limit(HISTORIAL_LIMITE)
    ).all()
    tecnicos = {t.id: t.nombre for t in db_session.scalars(select(Tecnico)).all()}
    nombres_cliente: dict[int, str] = {}

    def nombre_cliente(valor):
        try:
            cid = int(valor)
        except (TypeError, ValueError):
            return valor
        if cid not in nombres_cliente:
            cliente = db_session.get(Cliente, cid)
            nombres_cliente[cid] = cliente.nombre if cliente else f"cliente #{cid}"
        return nombres_cliente[cid]

    def legible(campo, valor):
        if valor is None:
            return None
        if campo == "estado":
            return REPARACION_ESTADO_ETIQUETAS.get(valor, valor)
        if campo == "tecnico_id":
            try:
                return tecnicos.get(int(valor), f"#{valor}")
            except (TypeError, ValueError):
                return valor
        if campo == "cliente_id":
            return nombre_cliente(valor)
        texto = str(valor)
        if len(texto) > 120:
            texto = texto[:120].rstrip() + "…"
        return texto

    entradas = []
    for h in filas:
        try:
            cambios = json.loads(h.detalles) if h.detalles else []
        except (TypeError, ValueError):
            cambios = []
        partes = []
        for c in cambios:
            campo = c.get("campo") or ""
            etiqueta = CAMPOS_HISTORIAL.get(campo, campo)
            antes = legible(campo, c.get("antes"))
            despues = legible(campo, c.get("despues"))
            if antes and despues:
                partes.append(f"{etiqueta}: {antes} → {despues}")
            elif despues:
                partes.append(f"{etiqueta}: {despues}")
            elif antes:
                partes.append(f"{etiqueta}: {antes} → (vacío)")
        entradas.append({
            "fecha": h.created_at,
            "quien": h.agente or h.usuario or "Sistema",
            "accion": {"creada": "Alta", "modificada": "Cambios", "eliminada": "Baja"}.get(
                h.accion, h.accion
            ),
            "partes": partes,
        })
    return entradas


def _render_ficha(rep, errores=None, status=200, solucion_nueva=None):
    danos = _danos_rep(rep)
    # Historial de WhatsApp del cliente (lo guarda el archivador).
    telefono = (rep.cliente.telefono or "").strip() if rep.cliente else ""
    chat = None
    chat_error = None
    if telefono and archivo.configurado():
        try:
            chat = archivo.chat(telefono, limite=120)
        except archivo.ArchivoError as exc:
            chat_error = str(exc)
    return render_template(
        "reparaciones/ficha.html",
        rep=rep,
        errores=errores or {},
        volver_lista=safe_next(request.args.get("volver")),
        historial=_historial_rep(rep),
        cliente_actual=_cliente_actual(rep.cliente_id),
        hoy=utcnow().date(),
        tecnicos=_tecnicos(activos_solo=True),
        soluciones=_soluciones(),
        transiciones=TRANSICIONES.get(rep.estado, []),
        cancelable=rep.estado in CANCELABLES,
        estados=REPARACION_ESTADOS,
        estado_etiquetas=REPARACION_ESTADO_ETIQUETAS,
        correos=rep.correos,
        danos=danos,
        danos_json=json.dumps(danos, ensure_ascii=False),
        telefono=telefono,
        chat=chat,
        chat_error=chat_error,
        solucion_nueva=solucion_nueva,
        url_presupuesto=_url_presupuesto(rep) if rep.presupuesto_token else "",
        csrf_token=new_csrf(),
    ), status


@bp.post("/<int:reparacion_id>/guardar")
@login_required
def guardar(reparacion_id: int):
    rep = db_session.get(Reparacion, reparacion_id)
    if rep is None:
        abort(404)
    # Autoguardado: la ficha guarda en segundo plano al salir de cada campo y
    # espera JSON en vez de una redirección (no se recarga la página).
    es_ajax = request.headers.get("X-Requested-With") == "fetch"
    if not csrf_ok(request.form.get("csrf_token", "")):
        if es_ajax:
            return jsonify(ok=False, error="Formulario caducado"), 400
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    errores = {}
    # Cliente: se puede reasignar la reparación a otro cliente desde la ficha.
    cliente_raw = (request.form.get("cliente_id") or "").strip()
    cliente_nuevo = None
    if cliente_raw:
        try:
            cliente_nuevo = db_session.get(Cliente, int(cliente_raw))
        except ValueError:
            cliente_nuevo = None
        if cliente_nuevo is None:
            errores["cliente_id"] = "El cliente seleccionado no existe."

    # Descripción y precio
    descripcion = (request.form.get("descripcion") or "").strip()
    precio_raw = (request.form.get("precio") or "").strip()
    try:
        precio = _parse_precio(precio_raw)
    except ValueError as exc:
        precio = rep.precio
        errores["precio"] = str(exc)

    # Ajuste del cobro: «10» o «+10» suma, «-10» o «_10» resta.
    ajuste = rep.ajuste or Decimal("0.00")
    if "ajuste" in request.form:
        try:
            ajuste = _parse_ajuste(request.form.get("ajuste"))
        except ValueError as exc:
            errores["ajuste"] = str(exc)
    if "precio" not in errores and "ajuste" not in errores and precio is not None:
        if (precio + ajuste) < 0:
            errores["ajuste"] = "El ajuste deja el total por debajo de 0,00 €."

    # Dispositivo
    disp = _leer_dispositivo_form()
    errores.update(_validar_dispositivo(disp))

    # Trabajo
    solucion = _resolver_solucion(request.form)
    detalles = (request.form.get("detalles") or "").strip()
    notas_internas = (request.form.get("notas_internas") or "").strip()
    tecnico_id = (request.form.get("tecnico_id") or "").strip()

    # Garantía (uso interno): fecha editable desde la ficha.
    garantia_enviada = "garantia_hasta" in request.form
    garantia = None
    if garantia_enviada:
        garantia_raw = (request.form.get("garantia_hasta") or "").strip()
        if garantia_raw:
            try:
                garantia = date.fromisoformat(garantia_raw)
            except ValueError:
                errores["garantia_hasta"] = "La fecha de garantía no es válida."

    if errores:
        if es_ajax:
            db_session.rollback()
            return jsonify(ok=False, errores=errores), 422
        # Devolvemos la ficha con errores; aplicamos valores en memoria para re-render.
        rep.descripcion = descripcion or None
        if "precio" not in errores:
            rep.precio = precio
        if "ajuste" not in errores:
            rep.ajuste = ajuste
        if rep.dispositivo:
            rep.dispositivo.nombre = disp["nombre"] or rep.dispositivo.nombre
            rep.dispositivo.marca = disp["marca"] or None
            rep.dispositivo.imei = disp["imei"] or None
            rep.dispositivo.color = disp["color"] or None
            rep.dispositivo.falla = disp["falla"] or None
            rep.dispositivo.estado_estetico = disp["estado_estetico"] or None
        rep.solucion = solucion or None
        rep.detalles = detalles or None
        rep.notas_internas = notas_internas or None
        if garantia_enviada and "garantia_hasta" not in errores:
            rep.garantia_hasta = garantia
        db_session.rollback()        # Recargar limpio y reaplicar para mostrar
        rep = db_session.get(Reparacion, reparacion_id)
        rep.descripcion = descripcion or None
        if "precio" not in errores:
            rep.precio = precio
        if "ajuste" not in errores:
            rep.ajuste = ajuste
        if rep.dispositivo is None:
            rep.dispositivo = Dispositivo(
                reparacion_id=rep.id, nombre=disp["nombre"] or "Dispositivo"
            )
        else:
            rep.dispositivo.nombre = disp["nombre"] or rep.dispositivo.nombre
        rep.dispositivo.marca = disp["marca"] or None
        rep.dispositivo.imei = disp["imei"] or None
        rep.dispositivo.color = disp["color"] or None
        rep.dispositivo.falla = disp["falla"] or None
        rep.dispositivo.estado_estetico = disp["estado_estetico"] or None
        rep.solucion = solucion or None
        rep.detalles = detalles or None
        rep.notas_internas = notas_internas or None
        if garantia_enviada and "garantia_hasta" not in errores:
            rep.garantia_hasta = garantia
        if cliente_nuevo is not None:
            rep.cliente = cliente_nuevo
        return _render_ficha(
            rep,
            errores=errores,
            status=422,
            solucion_nueva=(request.form.get("solucion_nueva") or "").strip() or None,
        )

    rep.descripcion = descripcion or None
    rep.precio = precio
    rep.ajuste = ajuste
    if cliente_nuevo is not None:
        rep.cliente = cliente_nuevo
    if rep.dispositivo is None:
        rep.dispositivo = Dispositivo(reparacion_id=rep.id, nombre=disp["nombre"] or "Dispositivo")
    else:
        rep.dispositivo.nombre = disp["nombre"]
    rep.dispositivo.marca = disp["marca"] or None
    rep.dispositivo.imei = disp["imei"] or None
    rep.dispositivo.color = disp["color"] or None
    rep.dispositivo.falla = disp["falla"] or None
    rep.dispositivo.estado_estetico = disp["estado_estetico"] or None

    rep.solucion = solucion or None
    rep.detalles = detalles or None
    rep.notas_internas = notas_internas or None
    if garantia_enviada:
        rep.garantia_hasta = garantia
    if tecnico_id:
        tec = db_session.get(Tecnico, int(tecnico_id))
        rep.tecnico_id = tec.id if tec and tec.activo else None
    else:
        rep.tecnico_id = None

    # Si el técnico ya ha trabajado (solución o detalles), la reparación pasa
    # a «en reparación» aunque no haya pulsado el botón «Iniciar».
    if rep.estado == "confirmado" and (solucion or detalles):
        rep.estado = "en_reparacion"

    rep.updated_at = utcnow()
    db_session.commit()
    if es_ajax:
        # Devolvemos el estado para que la ficha pueda actualizar la barra de
        # acciones si el autoguardado ha cambiado «confirmado» a «en_reparacion».
        return jsonify(
            ok=True,
            estado=rep.estado,
            estado_etiqueta=REPARACION_ESTADO_ETIQUETAS.get(rep.estado, rep.estado),
            transiciones=TRANSICIONES.get(rep.estado, []),
            cancelable=rep.estado in CANCELABLES,
        )
    flash("Cambios guardados.", "success")
    aviso = aviso_imei(disp.get("imei"))
    if aviso:
        flash(aviso, "warning")
    return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))


@bp.post("/<int:reparacion_id>/eliminar")
@login_required
def eliminar(reparacion_id: int):
    """Elimina una reparación (con su dispositivo y comunicaciones en cascada)."""
    rep = db_session.get(Reparacion, reparacion_id)
    if rep is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida: recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    numero = rep.numero
    db_session.delete(rep)
    db_session.commit()
    flash(f"Reparación {numero} eliminada.", "info")
    return redirect(safe_next(request.form.get("volver")) or url_for("reparaciones.lista"))


@bp.post("/<int:reparacion_id>/danos")
@login_required
def guardar_danos(reparacion_id: int):
    """Guarda las marcas de daño (X) de los móviles de la orden."""
    rep = db_session.get(Reparacion, reparacion_id)
    if rep is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        return jsonify({"ok": False, "error": "csrf"}), 400

    marcas = _normalizar_danos(request.form.get("danos") or "[]")
    if rep.dispositivo is None:
        rep.dispositivo = Dispositivo(reparacion_id=rep.id, nombre="Dispositivo")
    rep.dispositivo.danos = json.dumps(marcas, ensure_ascii=False) if marcas else None
    rep.updated_at = utcnow()
    db_session.commit()
    return jsonify({"ok": True, "danos": marcas})


def _notificar_reparacion(rep, tipo: str) -> None:
    """Encola el correo de la transición si aplica; nunca rompe la respuesta."""
    try:
        registro = enviar_correo_reparacion(rep, tipo)
        if registro is not None:
            flash(f"Correo en cola de envío a {registro.destinatario}.", "success")
    except Exception:
        # El estado ya se guardó: avisar sin tumbar la petición.
        flash("El estado se actualizó, pero no se pudo preparar el correo.", "warning")

def _confirmar_si_nuevo(rep) -> bool:
    """Confirma una reparación nueva (idempotente). Devuelve True si la cambió."""
    if rep.estado != "nuevo":
        return False
    rep.estado = "confirmado"
    rep.updated_at = utcnow()
    db_session.commit()
    flash(f"Reparación {rep.numero}: estado actualizado a «{REPARACION_ESTADO_ETIQUETAS.get('confirmado', 'confirmado')}».", "success")
    _notificar_reparacion(rep, rep.estado)
    return True


def _borrar_encargos_vinculados(rep_id: int) -> None:
    """Elimina encargos vinculados a una reparación (al entregarla)."""
    for enc in db_session.scalars(select(Encargo).where(Encargo.reparacion_id == rep_id)).all():
        db_session.delete(enc)

def _registrar_en_preus(rep) -> None:
    """Registra la reparación entregada en el dashboard de PREUS (best-effort)."""
    url = (current_app.config.get("PREUS_STATS_URL") or "").strip()
    token = (current_app.config.get("PREUS_STATS_TOKEN") or "").strip()
    if not url or not token:
        return
    tecnico = rep.tecnico.nombre if rep.tecnico else None
    if not tecnico:
        return
    try:
        import urllib.request
        modelo = ""
        if rep.dispositivo:
            marca = (rep.dispositivo.marca or "").strip()
            nombre = (rep.dispositivo.nombre or "").strip()
            modelo = f"{marca} {nombre}".strip()
        from decimal import Decimal
        base = rep.precio if rep.precio is not None else Decimal("0.00")
        ajuste = rep.ajuste if rep.ajuste is not None else Decimal("0.00")
        extra = Decimal("9.95") if rep.lleva_protector else Decimal("0.00")
        total = (Decimal(str(base)) + Decimal(str(ajuste)) + extra)
        payload = {
            "tecnico": tecnico,
            "repair_id": rep.id,
            "display_name": rep.numero,
            "model": modelo,
            "state": "done",
            "cliente_id": rep.cliente_id,
            "metodo_cobro": (rep.pago_metodo or "").capitalize(),
            "cantidad_entregada": float(rep.pago_entregado) if rep.pago_entregado is not None else None,
            "precio_reparacion": float(total) if total is not None else None,
            "lleva_protector": bool(rep.lleva_protector),
            "odoo_order_id": None,
            "fecha_registro": (rep.updated_at or utcnow()).strftime("%Y-%m-%d %H:%M:%S"),
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST", headers={
            "Content-Type": "application/json",
            "X-Preus-Token": token,
        })
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
    except Exception:
        current_app.logger.exception("No se pudo registrar la reparación %s en PREUS", getattr(rep, "numero", rep.id))




@bp.post("/<int:reparacion_id>/transicion/<accion>")
@login_required
def transicion(reparacion_id: int, accion: str):
    rep = db_session.get(Reparacion, reparacion_id)
    if rep is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    # «Confirmar» es idempotente: puede venir concomitantemente del atajo
    # Ctrl+P y de la hoja impresa, sin duplicar avisos ni estados.
    if accion == "confirmar" and rep.estado != "nuevo":
        flash(f"Reparación {rep.numero}: ya estaba {REPARACION_ESTADO_ETIQUETAS.get(rep.estado, rep.estado)}.", "info")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    # «Iniciar» es idempotente: si el autoguardado ya pasó la ficha a
    # «en_reparacion» al guardar solución o detalles, no es un error.
    if accion == "iniciar" and rep.estado == "en_reparacion":
        flash(f"Reparación {rep.numero}: ya está en reparación.", "info")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    # Cancelar
    if accion == "cancelar":
        if rep.estado not in CANCELABLES:
            flash("No se puede cancelar una reparación en este estado.", "error")
            return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))
        rep.estado = "cancelado"
        rep.updated_at = utcnow()
        db_session.commit()
        flash(f"Reparación {rep.numero} cancelada.", "info")
        _notificar_reparacion(rep, "cancelado")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    # Entregar: registra cobro automático en POS y pasa a entregado
    if accion == "entregar":
        if rep.estado != "reparado":
            flash("Solo se puede entregar una reparación que esté reparada.", "error")
            return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

        # Guardar también los campos editables de la ficha (si vienen en el form)
        # para no perder cambios al entregar.
        if (
            "descripcion" in request.form
            or "solucion" in request.form
            or "solucion_id" in request.form
            or "solucion_nueva" in request.form
            or "disp_nombre" in request.form
        ):
            descripcion = (request.form.get("descripcion") or "").strip()
            precio_raw = (request.form.get("precio") or "").strip()
            try:
                if precio_raw != "" or "precio" in request.form:
                    rep.precio = _parse_precio(precio_raw)
            except ValueError:
                flash("El precio no es válido.", "error")
                return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))
            rep.descripcion = descripcion or None
            disp = _leer_dispositivo_form()
            err_imei = error_imei(disp.get("imei", ""))
            if err_imei:
                flash(err_imei, "error")
                return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))
            if disp["nombre"]:
                if rep.dispositivo is None:
                    rep.dispositivo = Dispositivo(reparacion_id=rep.id, nombre=disp["nombre"])
                else:
                    rep.dispositivo.nombre = disp["nombre"]
                rep.dispositivo.marca = disp["marca"] or None
                rep.dispositivo.imei = disp["imei"] or None
                rep.dispositivo.color = disp["color"] or None
                rep.dispositivo.falla = disp["falla"] or None
                rep.dispositivo.estado_estetico = disp["estado_estetico"] or None
            aviso = aviso_imei(disp.get("imei"))
            if aviso:
                flash(aviso, "warning")
            rep.solucion = _resolver_solucion(request.form)
            rep.notas_internas = (request.form.get("notas_internas") or "").strip() or None
            garantia_raw = (request.form.get("garantia_hasta") or "").strip()
            if garantia_raw:
                try:
                    rep.garantia_hasta = date.fromisoformat(garantia_raw)
                except ValueError:
                    flash("La fecha de garantía no es válida.", "error")
                    return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))
            tecnico_id = (request.form.get("tecnico_id") or "").strip()
            if tecnico_id:
                tec = db_session.get(Tecnico, int(tecnico_id))
                rep.tecnico_id = tec.id if tec and tec.activo else None
            else:
                rep.tecnico_id = None

        # El ajuste viaja con el formulario aunque solo se pulse «Entregar».
        if "ajuste" in request.form:
            try:
                rep.ajuste = _parse_ajuste(request.form.get("ajuste"))
            except ValueError:
                flash("El ajuste del cobro no es un importe válido.", "error")
                return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

        if rep.precio is None:
            flash("Indica el precio de la reparación antes de entregar (se usa para el cobro).", "error")
            return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

        pago_metodo = (request.form.get("pago_metodo") or "").strip()
        if pago_metodo not in ("tarjeta", "efectivo"):
            flash("Selecciona el método de pago (tarjeta o efectivo).", "error")
            return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

        incluir_hydrogel = "1" in request.form.getlist("incluir_hydrogel")
        extra_hydrogel = Decimal("9.95") if incluir_hydrogel else Decimal("0.00")
        total_cobro = (
            rep.precio + (rep.ajuste or Decimal("0.00")) + extra_hydrogel
        ).quantize(Decimal("0.01"))
        if total_cobro < 0:
            flash("El ajuste deja el total a cobrar por debajo de 0,00 €. Corrígelo antes de entregar.", "error")
            return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

        pago_entregado = None
        cambio = None
        if pago_metodo == "efectivo":
            raw = (request.form.get("pago_entregado") or "").strip().replace(",", ".")
            if not raw:
                flash("Indica cuánto entrega el cliente en efectivo.", "error")
                return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))
            try:
                pago_entregado = Decimal(raw).quantize(Decimal("0.01"))
            except InvalidOperation:
                flash("El importe entregado no es válido.", "error")
                return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))
            if pago_entregado < total_cobro:
                flash("El importe entregado es inferior al total a cobrar.", "error")
                return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))
            cambio = (pago_entregado - total_cobro).quantize(Decimal("0.01"))

        # Interruptor: si está activo, el cobro se registra en Odoo a través del
        # servicio de cobros y no se crea ningún ticket en el POS del ERP.
        if current_app.config.get("COBROS_EN_ODOO"):
            try:
                resultado = cobros_odoo.registrar_cobro(
                    rep,
                    metodo=pago_metodo,
                    entregado=pago_entregado,
                    lleva_protector=bool(incluir_hydrogel),
                )
            except cobros_odoo.CobroOdooError as exc:
                flash(f"No se pudo registrar el cobro en Odoo: {exc}", "error")
                return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

            rep.pago_metodo = pago_metodo
            rep.pago_entregado = pago_entregado
            rep.lleva_protector = bool(incluir_hydrogel)
            rep.estado = "entregado"
            if rep.garantia_hasta is None:
                rep.garantia_hasta = _garantia_por_defecto()
            rep.updated_at = utcnow()
            _borrar_encargos_vinculados(rep.id)
            db_session.commit()
            _registrar_en_preus(rep)
            flash(
                f"Reparación {rep.numero} entregada. Cobro registrado en Odoo: "
                f"pedido {resultado.get('name') or resultado.get('order_id')} ({total_cobro} €).",
                "success",
            )
            _notificar_reparacion(rep, "entregado")
            return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

        caja = caja_abierta()
        cajero = cajero_actual()
        if caja is None or cajero is None:
            flash(
                "Para registrar el cobro automático debes tener la caja abierta y un cajero identificado en el POS.",
                "error",
            )
            return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

        nombre_metodo = "Efectivo" if pago_metodo == "efectivo" else "Tarjeta"
        metodo = db_session.scalar(select(MetodoPago).where(MetodoPago.nombre == nombre_metodo, MetodoPago.activo.is_(True)))
        if metodo is None:
            metodo = db_session.scalar(select(MetodoPago).where(MetodoPago.nombre == nombre_metodo))
        if metodo is None:
            flash(f"No existe el método de pago «{nombre_metodo}» en el POS.", "error")
            return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

        prod_servicio = db_session.scalar(select(Producto).where(Producto.nombre == "Servei tecnic de reparacio"))
        prod_hydrogel = db_session.scalar(select(Producto).where(Producto.nombre == "hydrogel"))
        if prod_servicio is None or (incluir_hydrogel and prod_hydrogel is None):
            flash("Faltan los productos de reparación (Servei tecnic de reparacio / hydrogel). Reinicia el servicio.", "error")
            return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

        # El extra de hydrogel equivale a llevar protector/hydrogel.
        lleva_protector = bool(incluir_hydrogel)

        # Ticket POS cobrado automáticamente
        ticket = Ticket(
            caja_id=caja.id,
            cajero_id=cajero.id,
            cliente_id=rep.cliente_id,
            estado="cobrado",
            metodo_pago_id=metodo.id,
            entregado=pago_entregado,
            cambio=cambio,
            subtotal=Decimal("0"),
            descuento_total=Decimal("0"),
            impuesto_total=Decimal("0"),
            total=Decimal("0"),
            created_at=utcnow(),
            cobrado_at=utcnow(),
        )
        db_session.add(ticket)
        db_session.flush()

        # Línea: servicio técnico (precio de la reparación)
        linea_srv = LineaTicket(
            ticket_id=ticket.id,
            producto_id=prod_servicio.id,
            descripcion=prod_servicio.nombre,
            cantidad=Decimal("1.000"),
            precio_original=rep.precio.quantize(Decimal("0.01")),
            precio_unitario=rep.precio.quantize(Decimal("0.01")),
            descuento_pct=Decimal("0.00"),
            impuesto_pct=prod_servicio.impuesto.porcentaje if prod_servicio.impuesto else Decimal("21.00"),
            total=Decimal("0.00"),
        )
        linea_srv.recalcular()
        db_session.add(linea_srv)

        # Línea: hydrogel extra (19,95 € con descuento -> 9,95 €)
        if incluir_hydrogel and prod_hydrogel is not None:
            linea_h = LineaTicket(
                ticket_id=ticket.id,
                producto_id=prod_hydrogel.id,
                descripcion=prod_hydrogel.nombre,
                cantidad=Decimal("1.000"),
                precio_original=Decimal("19.95"),
                precio_unitario=Decimal("19.95"),
                descuento_pct=Decimal("50.13"),
                impuesto_pct=prod_hydrogel.impuesto.porcentaje if prod_hydrogel.impuesto else Decimal("21.00"),
                total=Decimal("0.00"),
            )
            linea_h.recalcular()
            db_session.add(linea_h)

        # Línea: ajuste manual del cobro (positivo o negativo)
        if rep.ajuste:
            linea_aj = LineaTicket(
                ticket_id=ticket.id,
                producto_id=None,
                descripcion="Ajuste del cobro",
                cantidad=Decimal("1.000"),
                precio_original=rep.ajuste.quantize(Decimal("0.01")),
                precio_unitario=rep.ajuste.quantize(Decimal("0.01")),
                descuento_pct=Decimal("0.00"),
                impuesto_pct=prod_servicio.impuesto.porcentaje if prod_servicio.impuesto else Decimal("21.00"),
                total=Decimal("0.00"),
            )
            linea_aj.recalcular()
            db_session.add(linea_aj)

        db_session.flush()
        db_session.expire(ticket, ["lineas"])

        # Ajuste de stock como en el cobro del POS
        for linea in ticket.lineas:
            producto = linea.producto
            if producto is not None and linea.serie_id is None:
                producto.stock = Decimal(producto.stock or 0) - linea.cantidad

        ticket.recalcular()

        rep.pago_metodo = pago_metodo
        rep.pago_entregado = pago_entregado
        rep.lleva_protector = lleva_protector
        rep.estado = "entregado"
        rep.ticket_id = ticket.id
        if rep.garantia_hasta is None:
            rep.garantia_hasta = _garantia_por_defecto()
        rep.updated_at = utcnow()
        _borrar_encargos_vinculados(rep.id)
        db_session.commit()
        _registrar_en_preus(rep)
        flash(f"Reparación {rep.numero} entregada. Ticket {ticket.numero} cobrado ({total_cobro} €).", "success")
        _notificar_reparacion(rep, "entregado")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    # Transiciones simples
    trans = {a: nuevo for a, nuevo, _ in TRANSICIONES.get(rep.estado, [])}
    if accion not in trans:
        flash("Transición no permitida desde el estado actual.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    rep.estado = trans[accion]
    rep.updated_at = utcnow()
    db_session.commit()
    flash(f"Reparación {rep.numero}: estado actualizado a «{REPARACION_ESTADO_ETIQUETAS.get(rep.estado, rep.estado)}».", "success")
    _notificar_reparacion(rep, rep.estado)
    return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))


@bp.post("/tecnicos/nuevo")
@login_required
def tecnico_nuevo():
    """Crea un técnico (solo nombre) y vuelve a la ficha indicada."""
    volver = (request.form.get("volver") or "").strip()
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(volver or url_for("reparaciones.lista"))

    nombre = (request.form.get("nombre") or "").strip()
    if not nombre:
        flash("El nombre del técnico es obligatorio.", "error")
        return redirect(volver or url_for("reparaciones.lista"))
    if len(nombre) > 80:
        flash("El nombre del técnico es demasiado largo.", "error")
        return redirect(volver or url_for("reparaciones.lista"))

    existente = db_session.scalar(select(Tecnico).where(Tecnico.nombre == nombre))
    if existente:
        if not existente.activo:
            existente.activo = True
            db_session.commit()
            flash(f"Técnico «{nombre}» reactivado.", "success")
        else:
            flash(f"Ya existe el técnico «{nombre}».", "info")
        return redirect(volver or url_for("reparaciones.lista"))

    db_session.add(Tecnico(nombre=nombre, activo=True, created_at=utcnow()))
    db_session.commit()
    flash(f"Técnico «{nombre}» añadido.", "success")
    return redirect(volver or url_for("reparaciones.lista"))


@bp.post("/<int:reparacion_id>/chat/enviar")
@login_required
def chat_enviar(reparacion_id: int):
    """Envía un texto al cliente por WhatsApp (vía archivador)."""
    rep = db_session.get(Reparacion, reparacion_id)
    if rep is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        return jsonify({"ok": False, "error": "El formulario ha caducado."}), 400

    telefono = (rep.cliente.telefono or "").strip() if rep.cliente else ""
    if not telefono:
        return jsonify({"ok": False, "error": "El cliente no tiene teléfono."}), 400
    if not archivo.configurado():
        return jsonify({"ok": False, "error": "El archivador de WhatsApp no está configurado."}), 503

    texto = (request.form.get("texto") or "").strip()
    if not texto:
        return jsonify({"ok": False, "error": "El mensaje está vacío."}), 400

    try:
        datos = archivo.enviar(telefono, texto)
    except archivo.ArchivoError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502
    return jsonify({"ok": True, "estado": datos.get("estado_etiqueta") or datos.get("estado")})


@bp.post("/<int:reparacion_id>/chat/enviar_media")
@login_required
def chat_enviar_media(reparacion_id: int):
    """Envía una foto o un audio al cliente por WhatsApp (vía archivador)."""
    rep = db_session.get(Reparacion, reparacion_id)
    if rep is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        return jsonify({"ok": False, "error": "El formulario ha caducado."}), 400

    telefono = (rep.cliente.telefono or "").strip() if rep.cliente else ""
    if not telefono:
        return jsonify({"ok": False, "error": "El cliente no tiene teléfono."}), 400
    if not archivo.configurado():
        return jsonify({"ok": False, "error": "El archivador de WhatsApp no está configurado."}), 503

    tipo = (request.form.get("tipo") or "").strip().lower()
    if tipo not in ("image", "audio", "video", "document"):
        return jsonify({"ok": False, "error": "Tipo de archivo no admitido."}), 400

    fichero = request.files.get("archivo")
    if fichero is None or not fichero.filename:
        return jsonify({"ok": False, "error": "No se ha recibido ningún archivo."}), 400
    crudo = fichero.read()
    if not crudo:
        return jsonify({"ok": False, "error": "El archivo está vacío."}), 400
    if len(crudo) > 16 * 1024 * 1024:
        return jsonify({"ok": False, "error": "El archivo supera el límite de 16 MB."}), 413

    nombre = re.sub(r"[^A-Za-z0-9._-]+", "_", fichero.filename or "archivo")[:120] or "archivo"
    mimetype = fichero.mimetype or "application/octet-stream"
    caption = (request.form.get("texto") or "").strip()

    try:
        datos = archivo.enviar_media(
            telefono,
            tipo,
            base64.b64encode(crudo).decode("ascii"),
            nombre,
            mimetype,
            caption,
        )
    except archivo.ArchivoError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502
    return jsonify({"ok": True, "estado": datos.get("estado_etiqueta") or datos.get("estado")})


@bp.get("/<int:reparacion_id>/whatsapp/media/<mensaje_id>")
@login_required
def chat_media(reparacion_id: int, mensaje_id: str):
    """Sirve un adjunto (foto, audio, vídeo o documento) del chat archivado."""
    rep = db_session.get(Reparacion, reparacion_id)
    if rep is None:
        abort(404)

    telefono = (rep.cliente.telefono or "").strip() if rep.cliente else ""
    if not telefono or not archivo.configurado():
        abort(404)

    try:
        contenido, mimetype, nombre = archivo.media(mensaje_id, telefono)
    except archivo.ArchivoError:
        abort(404)

    respuesta = Response(contenido, mimetype=mimetype or "application/octet-stream")
    respuesta.headers["Cache-Control"] = "private, max-age=604800"
    disposicion = "attachment" if request.args.get("descargar") == "1" else "inline"
    respuesta.headers["Content-Disposition"] = (
        f"{disposicion}; filename*=UTF-8''{quote(nombre or 'adjunto')}"
    )
    return respuesta


@bp.post("/<int:reparacion_id>/whatsapp/reparado")
@login_required
def whatsapp_reparado(reparacion_id: int):
    """Envía al cliente el WhatsApp de «teléfono reparado con éxito»."""
    rep = db_session.get(Reparacion, reparacion_id)
    if rep is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    if rep.estado != "reparado":
        flash("Solo se puede enviar cuando la reparación está en estado «Reparado».", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    cliente = rep.cliente
    telefono = (cliente.telefono or "").strip() if cliente else ""
    if not telefono:
        flash("El cliente no tiene teléfono: no se puede enviar el WhatsApp.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))
    if rep.precio is None:
        flash("La ficha no tiene precio: indícalo antes de avisar al cliente.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    nombre_completo = (cliente.nombre or "").strip() or "client"
    # Al cliente se le saluda solo por su nombre principal, sin apellidos.
    nombre = nombre_completo.split()[0]
    precio = money(rep.precio)
    try:
        whatsapp.enviar_reparado(telefono, nombre, precio)
    except (whatsapp.WhatsAppError, archivo.ArchivoError) as exc:
        flash(f"No se pudo enviar el WhatsApp: {exc}", "error")
    else:
        flash(f"WhatsApp de «reparado» enviado a {nombre_completo} ({telefono}).", "success")
    return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))


@bp.get("/<int:reparacion_id>/imprimir")
@login_required
def imprimir(reparacion_id: int):
    """Hoja de la orden (idéntica al PDF) para revisar y imprimir."""
    rep = db_session.get(Reparacion, reparacion_id)
    if rep is None:
        abort(404)
    danos = _danos_rep(rep)
    # Imprimir la ficha de una reparación nueva la confirma automáticamente.
    confirmada_auto = _confirmar_si_nuevo(rep)
    mostrar_qr = bool(current_app.config.get("ORDEN_QR_ACTIVO", False))
    return render_template(
        "reparaciones/imprimir.html",
        rep=rep,
        danos=danos,
        danos_json=json.dumps(danos, ensure_ascii=False),
        confirmada_auto=confirmada_auto,
        mostrar_qr=mostrar_qr,
        qr_data_uri=qr_data_uri(url_qr_ficha(rep)) if mostrar_qr else "",
        csrf_token=new_csrf(),
    )


@bp.get("/<int:reparacion_id>/pdf")
@login_required
def reparacion_pdf(reparacion_id: int):
    """Orden de reparación en PDF (A4), lista para imprimir."""
    rep = db_session.get(Reparacion, reparacion_id)
    if rep is None:
        abort(404)
    pdf = generar_orden_pdf(rep)
    nombre = f"orden-reparacion-N{rep.id:05d}.pdf"
    return Response(
        pdf,
        mimetype="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{nombre}"'},
    )


# ------------------------------------------------------------------ presupuesto (aceptación)


@bp.post("/<int:reparacion_id>/presupuesto/enviar")
@login_required
def presupuesto_enviar(reparacion_id: int):
    rep = db_session.get(Reparacion, reparacion_id)
    if rep is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    if rep.estado != "confirmado":
        flash("El presupuesto solo se puede enviar cuando la reparación está confirmada.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    if rep.precio is None:
        flash("Debes indicar un precio/presupuesto antes de enviarlo al cliente.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    if rep.presupuesto_aceptado:
        flash("El presupuesto ya está aceptado.", "info")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    destino = (rep.cliente.correo or "").strip() if rep.cliente else ""
    from .validators import correo_valido
    if not destino or not correo_valido(destino):
        flash("El cliente no tiene un correo electrónico válido.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    if not rep.presupuesto_token:
        rep.presupuesto_token = secrets.token_urlsafe(24)

    url = _url_presupuesto(rep)

    try:
        enviar_presupuesto_reparacion(rep, url)
    except Exception as exc:  # noqa: BLE001
        flash(str(exc), "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    if not rep.presupuesto_aceptado:
        rep.presupuesto_estado = "enviado"
    rep.presupuesto_enviado_at = utcnow()
    rep.updated_at = utcnow()
    db_session.commit()
    flash(f"Presupuesto enviado por correo a {destino}.", "success")
    return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))


@bp.post("/<int:reparacion_id>/presupuesto/aceptar-manual")
@login_required
def presupuesto_aceptar_manual(reparacion_id: int):
    rep = db_session.get(Reparacion, reparacion_id)
    if rep is None:
        abort(404)
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    if rep.estado != "confirmado":
        flash("El presupuesto solo se puede confirmar cuando la reparación está confirmada.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    if rep.precio is None:
        flash("Debes indicar un precio/presupuesto antes de confirmarlo.", "error")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    if rep.presupuesto_aceptado:
        flash("El presupuesto ya está aceptado.", "info")
        return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))

    rep.presupuesto_estado = "aceptado_manual"
    rep.presupuesto_firmado_at = utcnow()
    rep.updated_at = utcnow()
    db_session.commit()
    flash(f"Presupuesto de la reparación {rep.numero} confirmado manualmente.", "success")
    return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))


@bp.route("/presupuesto/<token>", methods=["GET", "POST"])
def presupuesto_publico(token: str):
    rep = db_session.scalar(select(Reparacion).where(Reparacion.presupuesto_token == token))
    if rep is None:
        abort(404)

    if request.method == "GET":
        # Si el cliente abre el enlace, el correo del presupuesto se da por abierto
        # (señal más fiable que el pixel, que muchos clientes de correo bloquean).
        correo_presupuesto = db_session.scalar(
            select(CorreoReparacion)
            .where(
                CorreoReparacion.reparacion_id == rep.id,
                CorreoReparacion.tipo == "presupuesto",
            )
            .order_by(CorreoReparacion.id.desc())
        )
        if correo_presupuesto is not None and correo_presupuesto.abierto_at is None:
            correo_presupuesto.abierto_at = utcnow()
            db_session.commit()
        return render_template(
            "reparaciones/presupuesto_firmar.html",
            rep=rep,
            pub_csrf=_presupuesto_form_token(token),
            errores={},
            dni_valor="",
            exito=False,
        )

    # POST
    if rep.presupuesto_aceptado:
        return render_template(
            "reparaciones/presupuesto_firmar.html",
            rep=rep,
            pub_csrf=_presupuesto_form_token(token),
            errores={},
            dni_valor=rep.presupuesto_dni or "",
            exito=False,
            ya_aceptado=True,
        )

    if not _presupuesto_form_token_ok(token, request.form.get("pub_csrf", "")):
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return render_template(
            "reparaciones/presupuesto_firmar.html",
            rep=rep,
            pub_csrf=_presupuesto_form_token(token),
            errores={},
            dni_valor=(request.form.get("dni") or "").strip(),
            exito=False,
        ), 400

    dni_raw = (request.form.get("dni") or "").strip()
    firma_data = (request.form.get("firma_data") or "").strip()

    # Aceptar base64 con o sin prefijo data URL (algunos WAF/proxies bloquean "data:")
    if firma_data and not firma_data.startswith("data:image/"):
        firma_data = "data:image/png;base64," + firma_data

    errores: dict[str, str] = {}
    err_dni = error_dni_nie(dni_raw, obligatorio=True)
    if err_dni:
        errores["dni"] = err_dni
    if not firma_data.startswith("data:image/"):
        errores["firma"] = "La firma es obligatoria. Firma con el dedo en el recuadro."
    elif len(firma_data) > 2_000_000:
        errores["firma"] = "La firma es demasiado grande. Inténtalo de nuevo."

    if errores:
        return render_template(
            "reparaciones/presupuesto_firmar.html",
            rep=rep,
            pub_csrf=_presupuesto_form_token(token),
            errores=errores,
            dni_valor=dni_raw,
            exito=False,
        ), 422

    rep.presupuesto_dni = normalizar_documento(dni_raw)
    rep.presupuesto_firma = firma_data
    rep.presupuesto_estado = "aceptado"
    rep.presupuesto_firmado_at = utcnow()
    if current_app.config.get("TRUST_PROXY"):
        fwd = request.headers.get("X-Forwarded-For", "")
        rep.presupuesto_firmado_ip = (fwd.split(",")[0].strip() if fwd else (request.remote_addr or ""))[:45]
    else:
        rep.presupuesto_firmado_ip = (request.remote_addr or "")[:45]
    rep.presupuesto_firmado_ua = (request.user_agent.string or "")[:255]
    rep.updated_at = utcnow()

    # Registrar en comunicaciones la aceptación/firmado del presupuesto por el cliente
    destino_log = (rep.cliente.correo or rep.cliente.nombre or "Cliente") if rep.cliente else "Cliente"
    precio_txt = f"{rep.precio:.2f} €".replace(".", ",") if rep.precio is not None else "—"
    cuerpo_log = (
        f"El cliente ha aceptado y firmado el presupuesto de la reparación {rep.numero}.\n\n"
        f"Importe: {precio_txt}\n"
        f"DNI/NIE: {rep.presupuesto_dni}\n"
        f"Fecha: {rep.presupuesto_firmado_at.strftime('%d/%m/%Y %H:%M') if rep.presupuesto_firmado_at else ''}\n"
    )
    db_session.add(CorreoReparacion(
        reparacion_id=rep.id,
        tipo="presupuesto_aceptado",
        destinatario=destino_log,
        asunto=f"Presupuesto aceptado y firmado por el cliente · {rep.numero}",
        cuerpo=cuerpo_log,
        adjunto=False,
        estado="enviado",
        created_at=rep.presupuesto_firmado_at or utcnow(),
        enviado_at=rep.presupuesto_firmado_at,
    ))
    db_session.commit()

    return render_template(
        "reparaciones/presupuesto_firmar.html",
        rep=rep,
        pub_csrf=_presupuesto_form_token(token),
        errores={},
        dni_valor=rep.presupuesto_dni or "",
        exito=True,
    )
