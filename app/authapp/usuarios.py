"""Gestión de usuarios, roles y permisos."""

from __future__ import annotations

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy import select

from .db import db_session
from .decorators import login_required
from .models import PERMISO_RECURSOS, PERMISO_RECURSOS_KEYS, Rol, RolPermiso, User, utcnow
from .security import hash_password
from .session import csrf_ok, new_csrf

bp = Blueprint("usuarios", __name__, url_prefix="/usuarios")


@bp.get("/")
@login_required
def lista():
    usuarios = db_session.scalars(select(User).order_by(User.username.asc())).all()
    roles = db_session.scalars(select(Rol).order_by(Rol.nombre.asc())).all()
    return render_template("usuarios/lista.html", usuarios=usuarios, roles=roles, csrf_token=new_csrf())


@bp.route("/nuevo", methods=["GET", "POST"])
@login_required
def nuevo():
    roles = db_session.scalars(select(Rol).order_by(Rol.nombre.asc())).all()
    if request.method == "GET":
        return render_template("usuarios/formulario.html", usuario=None, roles=roles, datos={}, errores={}, csrf_token=new_csrf())
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Formulario caducado. Recarga e inténtalo de nuevo.", "error")
        return redirect(url_for("usuarios.nuevo"))
    datos = _leer_form()
    errores = _validar(datos, None)
    if errores:
        return render_template("usuarios/formulario.html", usuario=None, roles=roles, datos=datos, errores=errores, csrf_token=new_csrf()), 422
    rol = db_session.get(Rol, int(datos["rol_id"])) if datos.get("rol_id") else None
    u = User(
        username=datos["username"],
        password_hash=hash_password(datos["password"]),
        is_active=bool(datos.get("is_active")),
        rol_id=rol.id if rol else None,
        created_at=utcnow(),
    )
    db_session.add(u)
    db_session.commit()
    flash(f"Usuario «{u.username}» creado.", "success")
    return redirect(url_for("usuarios.lista"))


@bp.route("/<int:user_id>/editar", methods=["GET", "POST"])
@login_required
def editar(user_id: int):
    u = db_session.get(User, user_id)
    if u is None:
        abort(404)
    roles = db_session.scalars(select(Rol).order_by(Rol.nombre.asc())).all()
    if request.method == "GET":
        datos = {"username": u.username, "rol_id": str(u.rol_id or ""), "is_active": u.is_active}
        return render_template("usuarios/formulario.html", usuario=u, roles=roles, datos=datos, errores={}, csrf_token=new_csrf())
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Formulario caducado. Recarga e inténtalo de nuevo.", "error")
        return redirect(url_for("usuarios.editar", user_id=u.id))
    datos = _leer_form()
    errores = _validar(datos, u)
    if errores:
        return render_template("usuarios/formulario.html", usuario=u, roles=roles, datos=datos, errores=errores, csrf_token=new_csrf()), 422
    u.username = datos["username"]
    if datos.get("password"):
        u.password_hash = hash_password(datos["password"])
    u.is_active = bool(datos.get("is_active"))
    rol = db_session.get(Rol, int(datos["rol_id"])) if datos.get("rol_id") else None
    u.rol_id = rol.id if rol else None
    db_session.commit()
    flash(f"Usuario «{u.username}» actualizado.", "success")
    return redirect(url_for("usuarios.lista"))


@bp.post("/<int:user_id>/eliminar")
@login_required
def eliminar(user_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida.", "error")
        return redirect(url_for("usuarios.lista"))
    u = db_session.get(User, user_id)
    if u is None:
        abort(404)
    # evitar borrarse a uno mismo por accidente simple
    from .permissions import get_current_user
    me = get_current_user()
    if me and me.id == u.id:
        flash("No puedes eliminar tu propio usuario.", "error")
        return redirect(url_for("usuarios.lista"))
    db_session.delete(u)
    db_session.commit()
    flash("Usuario eliminado.", "success")
    return redirect(url_for("usuarios.lista"))


# ---- Roles ----

@bp.get("/roles")
@login_required
def roles_lista():
    roles = db_session.scalars(select(Rol).order_by(Rol.nombre.asc())).all()
    return render_template("usuarios/roles_lista.html", roles=roles, recursos=PERMISO_RECURSOS, csrf_token=new_csrf())


@bp.route("/roles/nuevo", methods=["GET", "POST"])
@login_required
def rol_nuevo():
    if request.method == "GET":
        return render_template("usuarios/rol_formulario.html", rol=None, datos=_datos_rol_vacios(), recursos=PERMISO_RECURSOS, errores={}, csrf_token=new_csrf())
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Formulario caducado.", "error")
        return redirect(url_for("usuarios.rol_nuevo"))
    datos = _leer_rol_form()
    errores = _validar_rol(datos, None)
    if errores:
        return render_template("usuarios/rol_formulario.html", rol=None, datos=datos, recursos=PERMISO_RECURSOS, errores=errores, csrf_token=new_csrf()), 422
    rol = Rol(nombre=datos["nombre"], descripcion=datos.get("descripcion") or None, es_admin=bool(datos.get("es_admin")), created_at=utcnow())
    db_session.add(rol)
    db_session.flush()
    _aplicar_permisos(rol, datos)
    db_session.commit()
    flash(f"Rol «{rol.nombre}» creado.", "success")
    return redirect(url_for("usuarios.roles_lista"))


@bp.route("/roles/<int:rol_id>/editar", methods=["GET", "POST"])
@login_required
def rol_editar(rol_id: int):
    rol = db_session.get(Rol, rol_id)
    if rol is None:
        abort(404)
    if request.method == "GET":
        datos = _datos_rol_desde(rol)
        return render_template("usuarios/rol_formulario.html", rol=rol, datos=datos, recursos=PERMISO_RECURSOS, errores={}, csrf_token=new_csrf())
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Formulario caducado.", "error")
        return redirect(url_for("usuarios.rol_editar", rol_id=rol.id))
    datos = _leer_rol_form()
    errores = _validar_rol(datos, rol)
    if errores:
        return render_template("usuarios/rol_formulario.html", rol=rol, datos=datos, recursos=PERMISO_RECURSOS, errores=errores, csrf_token=new_csrf()), 422
    rol.nombre = datos["nombre"]
    rol.descripcion = datos.get("descripcion") or None
    rol.es_admin = bool(datos.get("es_admin"))
    _aplicar_permisos(rol, datos)
    db_session.commit()
    flash(f"Rol «{rol.nombre}» actualizado.", "success")
    return redirect(url_for("usuarios.roles_lista"))


@bp.post("/roles/<int:rol_id>/eliminar")
@login_required
def rol_eliminar(rol_id: int):
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("Petición no válida.", "error")
        return redirect(url_for("usuarios.roles_lista"))
    rol = db_session.get(Rol, rol_id)
    if rol is None:
        abort(404)
    if rol.es_admin:
        # evitar dejar sistema sin admin fácilmente; permitir solo si hay otro admin
        otros = db_session.scalars(select(Rol).where(Rol.es_admin.is_(True), Rol.id != rol.id)).all()
        if not otros:
            flash("No se puede eliminar el único rol administrador.", "error")
            return redirect(url_for("usuarios.roles_lista"))
    db_session.delete(rol)
    db_session.commit()
    flash("Rol eliminado.", "success")
    return redirect(url_for("usuarios.roles_lista"))


# ---- helpers ----

def _leer_form():
    return {
        "username": (request.form.get("username") or "").strip(),
        "password": request.form.get("password") or "",
        "password2": request.form.get("password2") or "",
        "rol_id": (request.form.get("rol_id") or "").strip(),
        "is_active": request.form.get("is_active") == "1",
    }


def _validar(datos, usuario_actual):
    errores = {}
    username = datos.get("username", "")
    if not username:
        errores["username"] = "El nombre de usuario es obligatorio."
    elif len(username) < 3:
        errores["username"] = "Mínimo 3 caracteres."
    else:
        existing = db_session.scalar(select(User).where(User.username == username))
        if existing and (usuario_actual is None or existing.id != usuario_actual.id):
            errores["username"] = "Ese nombre de usuario ya existe."

    if usuario_actual is None and not datos.get("password"):
        errores["password"] = "La contraseña es obligatoria."
    if datos.get("password") and len(datos["password"]) < 8:
        errores["password"] = "La contraseña debe tener al menos 8 caracteres."
    if datos.get("password") and datos.get("password") != datos.get("password2"):
        errores["password2"] = "Las contraseñas no coinciden."

    rol_id = datos.get("rol_id")
    if rol_id:
        if not rol_id.isdigit() or db_session.get(Rol, int(rol_id)) is None:
            errores["rol_id"] = "Rol no válido."
    return errores


def _datos_rol_vacios():
    d = {"nombre": "", "descripcion": "", "es_admin": False, "permisos": {}}
    for rec, _ in PERMISO_RECURSOS:
        d["permisos"][rec] = {"leer": True, "escribir": False}
    return d


def _datos_rol_desde(rol):
    d = {"nombre": rol.nombre, "descripcion": rol.descripcion or "", "es_admin": rol.es_admin, "permisos": {}}
    by_rec = {p.recurso: p for p in rol.permisos}
    for rec, _ in PERMISO_RECURSOS:
        p = by_rec.get(rec)
        d["permisos"][rec] = {"leer": bool(p.puede_leer) if p else False, "escribir": bool(p.puede_escribir) if p else False}
    return d


def _leer_rol_form():
    datos = {
        "nombre": (request.form.get("nombre") or "").strip(),
        "descripcion": (request.form.get("descripcion") or "").strip(),
        "es_admin": request.form.get("es_admin") == "1",
        "permisos": {},
    }
    for rec, _ in PERMISO_RECURSOS:
        datos["permisos"][rec] = {
            "leer": request.form.get(f"perm_{rec}_leer") == "1",
            "escribir": request.form.get(f"perm_{rec}_escribir") == "1",
        }
        if datos["permisos"][rec]["escribir"]:
            datos["permisos"][rec]["leer"] = True
    return datos


def _validar_rol(datos, rol_actual):
    errores = {}
    nombre = datos.get("nombre", "")
    if not nombre:
        errores["nombre"] = "El nombre del rol es obligatorio."
    else:
        existing = db_session.scalar(select(Rol).where(Rol.nombre == nombre))
        if existing and (rol_actual is None or existing.id != rol_actual.id):
            errores["nombre"] = "Ya existe un rol con ese nombre."
    return errores


def _aplicar_permisos(rol, datos):
    by_rec = {p.recurso: p for p in rol.permisos}
    for rec, _ in PERMISO_RECURSOS:
        vals = datos["permisos"].get(rec, {"leer": False, "escribir": False})
        p = by_rec.get(rec)
        if p is None:
            p = RolPermiso(rol_id=rol.id, recurso=rec, puede_leer=bool(vals["leer"]), puede_escribir=bool(vals["escribir"]))
            db_session.add(p)
        else:
            p.puede_leer = bool(vals["leer"])
            p.puede_escribir = bool(vals["escribir"])
