"""Sesiones de usuario, cookies y tokens CSRF.

Todo lo compartido entre módulos (index, login, clientes...) vive aquí para
evitar imports circulares con el blueprint principal.
"""

from flask import current_app, request
from sqlalchemy import select

from .db import db_session
from .models import SessionToken, User, as_utc, utcnow
from .security import generate_csrf, hash_token, validate_csrf


def cfg(key: str):
    return current_app.config[key]


def cookie_name() -> str:
    return cfg("AUTH_COOKIE_NAME")


def client_ip() -> str:
    if cfg("TRUST_PROXY"):
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.remote_addr or "desconocida"


def load_session():
    """Devuelve (usuario, fila_sesión, había_cookie)."""
    token = request.cookies.get(cookie_name())
    if not token:
        return None, None, False

    row = db_session.scalar(
        select(SessionToken).where(SessionToken.token_hash == hash_token(token))
    )
    if row is None:
        return None, None, True
    if as_utc(row.expires_at) <= utcnow():
        db_session.delete(row)
        db_session.commit()
        return None, None, True

    user = row.user
    if user is None or not user.is_active:
        return None, None, True
    return user, row, True


def current_url() -> str:
    query = request.query_string.decode("utf-8", "replace")
    return f"{request.path}?{query}" if query else request.path


def safe_next(target: str | None) -> str | None:
    """Solo rutas relativas internas: evita redirigir a dominios externos."""
    if not target:
        return None
    target = target.strip()
    if target.startswith("/") and not target.startswith("//") and not target.startswith("/\\"):
        if "\\" not in target and "\n" not in target and "\r" not in target:
            return target
    return None


def new_csrf() -> str:
    return generate_csrf(cfg("SECRET_KEY"))


def csrf_ok(token: str | None) -> bool:
    return validate_csrf(cfg("SECRET_KEY"), token, cfg("CSRF_TTL_SECONDS"))
