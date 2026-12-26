"""Roles y permisos por recurso con lectura/escritura."""

from __future__ import annotations

from functools import wraps

from flask import abort, g, redirect, request, url_for

from .session import current_url, load_session, cookie_name

# Mapa blueprint_name -> recurso de permiso
BLUEPRINT_RECURSO = {
    "crm": "crm",
    "pos": "pos",
    "productos": "productos",
    "reparaciones": "reparaciones",
    "antivirus": "antivirus",
    "pedidos": "pedidos",
    "informes": "informes",
    "precios": "precios",
    "stock": "stock",
    "impuestos": "impuestos",
    "ajustes": "ajustes",
    "usuarios": "usuarios",
}

# Blueprints que no usan permisos de sesión de usuario (API keys propias)
SKIP_BLUEPRINTS = {"api_precios", "api_encargos", "static"}


def get_current_user():
    if hasattr(g, "_current_user_loaded"):
        return g.current_user
    user, row, had_cookie = load_session()
    g._current_user_loaded = True
    g.current_user = user
    g.current_session = row
    g._had_cookie = had_cookie
    return user


def is_write_method() -> bool:
    return request.method not in ("GET", "HEAD", "OPTIONS")


def can(user, recurso: str, accion: str = "leer") -> bool:
    if user is None:
        return False
    return user.puede(recurso, accion)


def require_permission(recurso: str, accion: str = "leer"):
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            user = get_current_user()
            if user is None:
                resp = redirect(url_for("main.login", next=current_url()))
                if getattr(g, "_had_cookie", False):
                    resp.delete_cookie(cookie_name(), path="/")
                return resp
            if not can(user, recurso, accion):
                if request.headers.get("X-Requested-With") == "fetch" or request.is_json or request.path.startswith("/api/"):
                    from flask import jsonify
                    return jsonify({"ok": False, "error": "Sin permisos"}), 403
                return redirect(url_for("main.index"))
            return view(*args, **kwargs)
        return wrapper
    return decorator


def enforce_blueprint_permissions():
    bp = request.blueprint
    if not bp or bp in SKIP_BLUEPRINTS:
        return None
    # main tiene rutas mixtas; las protegemos individualmente donde haga falta
    if bp == "main":
        return None
    recurso = BLUEPRINT_RECURSO.get(bp)
    if not recurso:
        return None
    user = get_current_user()
    if user is None:
        resp = redirect(url_for("main.login", next=current_url()))
        if getattr(g, "_had_cookie", False):
            resp.delete_cookie(cookie_name(), path="/")
        return resp
    # Seleccionar/cambiar de agente dentro de reparaciones es una acción de
    # sesión, no una escritura de datos: no debe devolver al inicio aunque el
    # usuario tenga permiso solo de lectura.
    rutas_solo_lectura = {
        "/reparaciones/entrar",
        "/reparaciones/agente/salir",
    }
    accion = "escribir" if (is_write_method() and request.path not in rutas_solo_lectura) else "leer"
    if not can(user, recurso, accion):
        if request.headers.get("X-Requested-With") == "fetch" or request.is_json:
            from flask import jsonify
            return jsonify({"ok": False, "error": "Sin permisos"}), 403
        return redirect(url_for("main.index"))
    return None
