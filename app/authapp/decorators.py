"""Decorador de acceso: exige sesión iniciada."""

from functools import wraps

from flask import redirect, url_for

from .session import cookie_name, current_url, load_session


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        user, _row, had_cookie = load_session()
        if user is None:
            resp = redirect(url_for("main.login", next=current_url()))
            if had_cookie:
                resp.delete_cookie(cookie_name(), path="/")
            return resp
        return view(*args, **kwargs)

    return wrapper
