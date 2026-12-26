"""Punto de entrada WSGI (gunicorn wsgi:app)."""

from authapp import create_app

app = create_app()
