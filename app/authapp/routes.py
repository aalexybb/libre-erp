"""Rutas: index (protegido), login, logout y salud del servicio."""

import base64
from datetime import timedelta

from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    abort,
    send_file,
    session,
    url_for,
)
from sqlalchemy import delete, or_, select, text

from .crm import alta_rapida_cliente
from .db import db_session
from .empresa import ruta_logo
from .decorators import login_required
from .models import (
    Antivirus,
    Cliente,
    CorreoReparacion,
    Encargo,
    Producto,
    Reparacion,
    Serie,
    SessionToken,
    Ticket,
    User,
    utcnow,
)
from .security import (
    DUMMY_HASH,
    hash_token,
    new_session_token,
    verify_password,
)
from .session import (
    cfg,
    client_ip,
    cookie_name,
    csrf_ok,
    current_url,
    load_session,
    new_csrf,
    safe_next,
)

bp = Blueprint("main", __name__)

# Aplicaciones del ERP que se muestran en el índice (lanzador).
# "endpoint": None -> todavía no existe; el tile sale como "en desarrollo".
APPS = [
    {"slug": "crm", "name": "CRM", "icon": "🗂️",
     "color": "#0ea5e9", "desc": "Clientes, reparaciones, ventas y antivirus",
     "endpoint": "crm.lista", "recurso": "crm"},
    {"slug": "pos", "name": "POS", "icon": "🧾",
     "color": "#16a34a", "desc": "Venta en mostrador", "endpoint": "pos.entrada", "recurso": "pos"},
    {"slug": "productos", "name": "Productos", "icon": "📦",
     "color": "#d97706", "desc": "Catálogo, stock y precios",
     "endpoint": "productos.lista", "recurso": "productos"},
    {"slug": "reparaciones", "name": "Reparaciones", "icon": "🔧",
     "color": "#7c3aed", "desc": "Taller y partes de trabajo", "endpoint": "reparaciones.lista", "recurso": "reparaciones"},
    {"slug": "antivirus", "name": "Antivirus", "icon": "🛡️",
     "color": "#dc2626", "desc": "Licencias y renovaciones", "endpoint": "antivirus.lista", "recurso": "antivirus"},
    {"slug": "pedidos", "name": "Encargos", "icon": "📝",
     "color": "#0891b2", "desc": "Solicitudes para clientes", "endpoint": "pedidos.tablero", "recurso": "pedidos"},
    {"slug": "informes", "name": "Informes", "icon": "📊",
     "color": "#4f46e5", "desc": "Dashboard, ventas, reparaciones y caja",
     "endpoint": "informes.dashboard", "recurso": "informes"},
    {"slug": "precios", "name": "Precios", "icon": "🏷️",
     "color": "#0f766e", "desc": "Buscador de pantallas, tarifas e importación",
     "endpoint": "precios.buscador", "recurso": "precios"},
    {"slug": "stock", "name": "Stock", "icon": "🧰",
     "color": "#ea580c", "desc": "Repuestos, entradas, salidas y disponibilidad",
     "endpoint": "stock.index", "recurso": "stock"},
    {"slug": "usuarios", "name": "Usuarios", "icon": "👤",
     "color": "#334155", "desc": "Usuarios, roles y permisos",
     "endpoint": "usuarios.lista", "recurso": "usuarios"},
]


# ------------------------------------------------------------------ rutas


# GIF transparente de 1x1 (pixel de apertura de correos).
_GIF_1X1 = base64.b64decode(
    "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
)


@bp.get("/r/correo/<token>.gif")
def correo_abierto(token: str):
    """Marca un correo como abierto cuando el cliente carga el pixel y devuelve el GIF.

    Es público (los clientes de correo no tienen sesión). Si el token no
    existe se devuelve el GIF igualmente, sin revelar nada.
    """
    registro = db_session.scalar(
        select(CorreoReparacion).where(CorreoReparacion.tracking_token == token)
    )
    if registro is not None:
        registro.abierto_veces = (registro.abierto_veces or 0) + 1
        if registro.abierto_at is None:
            registro.abierto_at = utcnow()
        db_session.commit()
    resp = current_app.response_class(_GIF_1X1, mimetype="image/gif")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    return resp


@bp.get("/healthz")
def healthz():
    db_session.execute(text("SELECT 1"))
    return jsonify(status="ok", service="libre-erp")


@bp.get("/favicon.ico")
def favicon():
    """Icono de la pestaña: el logo configurable de la empresa."""
    logo = ruta_logo()
    if logo is None:
        abort(404)
    return send_file(str(logo), mimetype="image/png")


@bp.route("/api/clientes", methods=["GET", "POST"])
@login_required
def api_clientes():
    """API compartida por los selectores de cliente (ficha, antivirus, pedidos).

    GET  -> busca clientes por texto o por id (para el desplegable).
    POST -> alta rápida de cliente desde el propio formulario.
    """
    if request.method == "POST":
        return alta_rapida_cliente()

    q = (request.args.get("q") or "").strip()
    cliente_id = (request.args.get("id") or "").strip()
    stmt = select(Cliente).order_by(Cliente.nombre.asc())
    if cliente_id.isdigit():
        stmt = stmt.where(Cliente.id == int(cliente_id))
    else:
        for token in q.split():
            like = f"%{token}%"
            stmt = stmt.where(
                or_(
                    Cliente.nombre.ilike(like),
                    Cliente.dni.ilike(like),
                    Cliente.telefono.ilike(like),
                    Cliente.correo.ilike(like),
                )
            )
    clientes = db_session.scalars(stmt.limit(30)).all()
    return jsonify(
        ok=True,
        clientes=[
            {
                "id": c.id,
                "nombre": c.nombre,
                "detalle": " · ".join(v for v in (c.telefono, c.correo) if v),
            }
            for c in clientes
        ],
    )


@bp.get("/buscar")
@login_required
def buscar():
    q = (request.args.get("q") or "").strip()
    resultados = {
        "clientes": [],
        "reparaciones": [],
        "tickets": [],
        "encargos": [],
        "productos": [],
        "series": [],
        "antivirus": [],
    }
    total = 0
    if q:
        like = f"%{q}%"
        # Clientes
        resultados["clientes"] = db_session.scalars(
            select(Cliente).where(
                or_(
                    Cliente.nombre.ilike(like),
                    Cliente.telefono.ilike(like),
                    Cliente.correo.ilike(like),
                    Cliente.dni.ilike(like),
                )
            ).order_by(Cliente.nombre.asc()).limit(15)
        ).all()

        # Reparaciones (número, descripción, solución, notas, IMEI/nombre dispositivo vía join simple)
        from .models import Dispositivo
        rep_ids_imei = db_session.scalars(
            select(Dispositivo.reparacion_id).where(
                or_(
                    Dispositivo.imei.ilike(like),
                    Dispositivo.nombre.ilike(like),
                    Dispositivo.marca.ilike(like),
                    Dispositivo.falla.ilike(like),
                )
            )
        ).all()
        conds_rep = [
            Reparacion.descripcion.ilike(like),
            Reparacion.solucion.ilike(like),
            Reparacion.notas_internas.ilike(like),
        ]
        if q.isdigit():
            conds_rep.append(Reparacion.id == int(q))
        if rep_ids_imei:
            conds_rep.append(Reparacion.id.in_(rep_ids_imei))
        # numero tipo REP-00001
        if q.upper().startswith("REP-") and q.split("-")[-1].isdigit():
            conds_rep.append(Reparacion.id == int(q.split("-")[-1]))
        resultados["reparaciones"] = db_session.scalars(
            select(Reparacion).where(or_(*conds_rep)).order_by(Reparacion.id.desc()).limit(15)
        ).all()

        # Tickets
        conds_t = []
        if q.isdigit():
            conds_t.append(Ticket.id == int(q))
        q_clean = q.lstrip("#")
        if q_clean.isdigit():
            conds_t.append(Ticket.id == int(q_clean))
        if q.upper().startswith("INV/"):
            # buscar por id al final si coincide
            parts = q.split("/")
            if parts and parts[-1].isdigit():
                conds_t.append(Ticket.id == int(parts[-1]))
        if conds_t:
            resultados["tickets"] = db_session.scalars(
                select(Ticket).where(or_(*conds_t)).order_by(Ticket.id.desc()).limit(15)
            ).all()

        # Encargos
        conds_e = [
            Encargo.movil_actual.ilike(like),
            Encargo.movil_interes.ilike(like),
            Encargo.repuesto_desc.ilike(like),
            Encargo.movil_repuesto.ilike(like),
            Encargo.notas.ilike(like),
            Encargo.telefono.ilike(like),
        ]
        if q.isdigit():
            conds_e.append(Encargo.id == int(q))
        if q.upper().startswith("EN-") and q.split("-")[-1].isdigit():
            conds_e.append(Encargo.id == int(q.split("-")[-1]))
        resultados["encargos"] = db_session.scalars(
            select(Encargo).where(or_(*conds_e)).order_by(Encargo.id.desc()).limit(15)
        ).all()

        # Productos
        conds_p = [Producto.nombre.ilike(like)]
        if hasattr(Producto, "referencia"):
            conds_p.append(Producto.referencia.ilike(like))
        if hasattr(Producto, "codigo_barras"):
            conds_p.append(Producto.codigo_barras.ilike(like))
        resultados["productos"] = db_session.scalars(
            select(Producto).where(or_(*conds_p)).order_by(Producto.nombre.asc()).limit(15)
        ).all()

        # Series / IMEI
        resultados["series"] = db_session.scalars(
            select(Serie).where(Serie.numero_serie.ilike(like)).order_by(Serie.id.desc()).limit(15)
        ).all()

        # Antivirus
        av_ids_cli = db_session.scalars(
            select(Cliente.id).where(
                or_(Cliente.nombre.ilike(like), Cliente.telefono.ilike(like), Cliente.correo.ilike(like))
            )
        ).all()
        conds_a = [
            Antivirus.modelo_movil.ilike(like),
            Antivirus.imei_movil.ilike(like),
            Antivirus.notas.ilike(like),
        ]
        if av_ids_cli:
            conds_a.append(Antivirus.cliente_id.in_(av_ids_cli))
        resultados["antivirus"] = db_session.scalars(
            select(Antivirus).where(or_(*conds_a)).order_by(Antivirus.id.desc()).limit(15)
        ).all()

        total = sum(len(v) for v in resultados.values())

    return render_template("buscar.html", q=q, resultados=resultados, total=total)


@bp.get("/")
def index():
    user, _session_row, had_cookie = load_session()

    if user is None:
        resp = redirect(url_for("main.login", next=current_url()))
        if had_cookie:
            resp.delete_cookie(cookie_name(), path="/")
        return resp

    apps = []
    for app in APPS:
        recurso = app.get("recurso")
        if recurso and not user.puede(recurso, "leer"):
            continue
        apps.append({**app, "url": url_for(app["endpoint"]) if app["endpoint"] else None})

    return render_template(
        "index.html",
        user=user,
        apps=apps,
        csrf_token=new_csrf(),
    )


@bp.route("/login", methods=["GET", "POST"])
def login():
    user, _row, had_cookie = load_session()
    if user is not None:
        return redirect(url_for("main.index"))

    next_url = safe_next(request.values.get("next"))
    limiter = current_app.extensions["login_limiter"]

    # ---------------------------------------------------------- GET
    if request.method == "GET":
        resp = make_login_response(
            error=None, next_url=safe_next(request.args.get("next")), status=200
        )
        if had_cookie:
            resp.delete_cookie(cookie_name(), path="/")
        return resp

    # ---------------------------------------------------------- POST
    csrf = request.form.get("csrf_token", "")
    if not csrf_ok(csrf):
        return make_login_response(
            error="El formulario ha caducado. Recarga la página e inténtalo de nuevo.",
            next_url=next_url,
            status=400,
        )

    ip = client_ip()
    if not limiter.allowed(ip):
        return make_login_response(
            error=(
                f"Demasiados intentos fallidos desde tu conexión. "
                f"Espera {cfg('LOGIN_RATE_WINDOW')} segundos y vuelve a probar."
            ),
            next_url=next_url,
            status=429,
            retry_after=cfg("LOGIN_RATE_WINDOW"),
        )

    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""

    user_row = db_session.scalar(select(User).where(User.username == username))

    if user_row is None:
        # Misma coste temporal que un usuario real (contra enumeración de usuarios).
        verify_password(DUMMY_HASH, password)
        valid = False
    else:
        valid = user_row.is_active and verify_password(user_row.password_hash, password)

    if not valid:
        limiter.record(ip)
        current_app.logger.warning("Login fallido para %r desde %s", username or "(vacío)", ip)
        return make_login_response(
            error="Usuario o contraseña incorrectos.",
            next_url=next_url,
            status=401,
        )

    limiter.clear(ip)

    token = new_session_token()
    now = utcnow()
    expires_at = now + timedelta(days=cfg("SESSION_TTL_DAYS"))

    db_session.add(
        SessionToken(
            user_id=user_row.id,
            token_hash=hash_token(token),
            created_at=now,
            expires_at=expires_at,
            ip=ip,
            user_agent=(request.user_agent.string or "")[:255],
        )
    )
    user_row.last_login_at = now
    # De paso, purgamos las sesiones ya caducadas.
    db_session.execute(delete(SessionToken).where(SessionToken.expires_at < now))
    db_session.commit()

    # Una sesión nueva nunca debe heredar el agente de taller ni el cajero
    # del turno anterior (son datos guardados en la cookie de Flask).
    for clave in ("agente_id", "agente_nombre", "agente_ultimo", "pos_cajero_id"):
        session.pop(clave, None)

    current_app.logger.info("Login correcto de %r desde %s", user_row.username, ip)
    flash(f"Has iniciado sesión correctamente. Bienvenido/a, {user_row.username}.", "success")

    resp = redirect(next_url or url_for("main.index"))
    resp.set_cookie(
        cookie_name(),
        token,
        max_age=cfg("SESSION_TTL_DAYS") * 86400,
        expires=expires_at,
        path="/",
        httponly=True,
        samesite="Lax",
        secure=cfg("COOKIE_SECURE"),
    )
    return resp


@bp.post("/logout")
def logout():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida: recarga la página y vuelve a intentarlo.", "error")
        return redirect(url_for("main.index"))

    _user, session_row, _had_cookie = load_session()
    if session_row is not None:
        db_session.delete(session_row)
        db_session.commit()

    # Al cerrar sesión del ERP se cierra también la sesión de agente de
    # reparaciones y la identificación de cajero del POS.
    for clave in ("agente_id", "agente_nombre", "agente_ultimo", "pos_cajero_id"):
        session.pop(clave, None)

    flash("Has cerrado la sesión correctamente.", "info")
    resp = redirect(url_for("main.login"))
    resp.delete_cookie(cookie_name(), path="/")
    return resp


def make_login_response(error, next_url, status=200, retry_after=None):
    resp = current_app.make_response(
        render_template(
            "login.html",
            error=error,
            next_url=next_url,
            csrf_token=new_csrf(),
            username=request.form.get("username", "") if request.method == "POST" else "",
        )
    )
    resp.status_code = status
    if retry_after is not None:
        resp.headers["Retry-After"] = str(retry_after)
    return resp
