"""Configuración de la aplicación leída del entorno."""

import os
from urllib.parse import quote_plus


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(
            f"Falta la variable de entorno '{name}'. Define {name} en el fichero .env."
        )
    return value


def _flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise RuntimeError(f"La variable de entorno '{name}' debe ser un número, no {value!r}.") from exc


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if url:
        return url
    user = os.environ.get("DB_USER") or os.environ.get("MYSQL_USER") or "devauth"
    password = os.environ.get("DB_PASSWORD") or os.environ.get("MYSQL_PASSWORD") or ""
    name = os.environ.get("DB_NAME") or os.environ.get("MYSQL_DATABASE") or "devauth"
    host = os.environ.get("DB_HOST", "db")
    port = os.environ.get("DB_PORT", "3306")
    return (
        f"mysql+pymysql://{quote_plus(user)}:{quote_plus(password)}"
        f"@{host}:{port}/{quote_plus(name)}?charset=utf8mb4"
    )


class Config:
    # Firma de cookies, flashes y tokens CSRF.
    SECRET_KEY = _require("SECRET_KEY")

    # Sesiones: caducidad de la cookie/token (días).
    SESSION_TTL_DAYS = max(1, _int("SESSION_TTL_DAYS", 7))
    # OJO: no usar el nombre SESSION_COOKIE_NAME, es una clave reservada de
    # Flask (controla la cookie de sesión propia de Flask, la de los flashes).
    AUTH_COOKIE_NAME = os.environ.get("AUTH_COOKIE_NAME", "devauth_session")
    # true solo detrás de HTTPS (o con TRUST_PROXY en un proxy con TLS).
    COOKIE_SECURE = _flag("COOKIE_SECURE", False)
    # ¿Confiamos en X-Forwarded-For? Solo detrás de un proxy de confianza.
    TRUST_PROXY = _flag("TRUST_PROXY", False)

    # Datos públicos de la empresa (facturas, correos, PDFs, textos).
    EMPRESA_NOMBRE = os.environ.get("EMPRESA_NOMBRE", "").strip() or "Mi Empresa S.L."
    EMPRESA_MARCA = os.environ.get("EMPRESA_MARCA", "").strip() or "Mi Empresa"
    EMPRESA_NIF = os.environ.get("EMPRESA_NIF", "").strip() or "B00000000"
    EMPRESA_DIRECCION = os.environ.get("EMPRESA_DIRECCION", "").strip() or "Dirección"
    EMPRESA_CIUDAD = os.environ.get("EMPRESA_CIUDAD", "").strip() or "00000 Ciudad"
    EMPRESA_PROVINCIA = os.environ.get("EMPRESA_PROVINCIA", "").strip() or "Provincia"
    EMPRESA_LEMA = os.environ.get("EMPRESA_LEMA", "").strip() or "Soluciones tecnológicas"
    EMPRESA_EMAIL = os.environ.get("EMPRESA_EMAIL", "").strip() or "contacto@example.com"
    EMPRESA_TELEFONO = os.environ.get("EMPRESA_TELEFONO", "").strip() or "+34 000 000 000"
    EMPRESA_TELEFONO_WHATSAPP = (
        os.environ.get("EMPRESA_TELEFONO_WHATSAPP", "").strip() or EMPRESA_TELEFONO
    )
    # Ruta relativa dentro de app/authapp/static/ (PNG).
    EMPRESA_LOGO = os.environ.get("EMPRESA_LOGO", "").strip() or "img/logo-empresa.png"

    # Estadísticas externas de reparaciones (opcional).
    PREUS_STATS_URL = os.environ.get("PREUS_STATS_URL", "").strip()
    PREUS_STATS_TOKEN = os.environ.get("PREUS_STATS_TOKEN", "").strip()

    # QR de la ficha en la orden impresa / PDF / correo (desactivado por defecto).
    ORDEN_QR_ACTIVO = _flag("ORDEN_QR_ACTIVO", False)

    # Vida máxima del token CSRF oculto del formulario.
    CSRF_TTL_SECONDS = _int("CSRF_TTL_SECONDS", 86400)

    # Fuerza bruta en /login: intentos fallidos permitidos por IP y ventana.
    LOGIN_RATE_LIMIT = max(1, _int("LOGIN_RATE_LIMIT", 5))
    LOGIN_RATE_WINDOW = max(10, _int("LOGIN_RATE_WINDOW", 300))

    # Usuario administrador inicial (la .env es la fuente de verdad).
    ADMIN_USER = os.environ.get("ADMIN_USER", "admin").strip() or "admin"
    ADMIN_PASSWORD = _require("ADMIN_PASSWORD")

    # Envío de tickets por correo (SMTP). Si MAIL_HOST/MAIL_USER/MAIL_PASSWORD
    # no están definidos, el botón de enviar del ticket queda inactivo.
    MAIL_HOST = os.environ.get("MAIL_HOST", "").strip()
    MAIL_PORT = _int("MAIL_PORT", 587)
    MAIL_USER = os.environ.get("MAIL_USER", "").strip()
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD", "").strip()
    MAIL_FROM = os.environ.get("MAIL_FROM", "").strip() or MAIL_USER
    # Nombre visible del remitente (cabecera From: "Nombre <direccion>").
    MAIL_FROM_NAME = os.environ.get("MAIL_FROM_NAME", "").strip() or EMPRESA_MARCA
    MAIL_REPLY_TO = os.environ.get("MAIL_REPLY_TO", "").strip()
    MAIL_STARTTLS = _flag("MAIL_STARTTLS", True)

    # Lectura IMAP de respuestas de clientes. Si no se define IMAP_*, se usa
    # la misma cuenta que el envío (MAIL_USER/MAIL_PASSWORD).
    IMAP_HOST = os.environ.get("IMAP_HOST", "").strip()
    IMAP_PORT = _int("IMAP_PORT", 993)
    IMAP_SSL = _flag("IMAP_SSL", True)
    IMAP_USER = os.environ.get("IMAP_USER", "").strip()
    IMAP_PASSWORD = os.environ.get("IMAP_PASSWORD", "").strip()

    # Cobros de reparaciones: True = se registran en Odoo a través del servicio
    # de cobros; False = se registran en el POS del propio ERP.
    COBROS_EN_ODOO = _flag("COBROS_EN_ODOO", False)
    COBROS_URL = os.environ.get("COBROS_URL", "").strip()
    COBROS_PASSWORD = os.environ.get("COBROS_PASSWORD", "").strip()

    # WhatsApp (Meta Cloud API). Si faltan, los avisos por WhatsApp quedan inactivos.
    WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN", "").strip()
    WHATSAPP_PHONE_NUMBER_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    WHATSAPP_API_VERSION = os.environ.get("WHATSAPP_API_VERSION", "v19.0").strip() or "v19.0"
    # Backend de avisos: "archive" (Evolution/archivador), "meta" o "auto".
    WHATSAPP_BACKEND = os.environ.get("WHATSAPP_BACKEND", "auto").strip().lower() or "auto"
    # URL pública de la agenda de citas (opcional, para avisos de WhatsApp).
    CITA_URL = os.environ.get("CITA_URL", "").strip()

    # Archivador interno de WhatsApp (API por token Bearer).
    ARCHIVE_URL = os.environ.get("ARCHIVE_URL", "").strip().rstrip("/")
    ARCHIVE_API_TOKEN = os.environ.get("ARCHIVE_API_TOKEN", "").strip()

    # URL pública de la app (enlaces y pixel de apertura de correos).
    PUBLIC_BASE_URL = (
        os.environ.get("PUBLIC_BASE_URL", "").strip()
        or "http://localhost:8000"
    ).rstrip("/")

    # URL pública del portal de clientes (presupuestos y seguimiento).
    # Vacía = se usan los enlaces internos de toda la vida.
    PORTAL_BASE_URL = os.environ.get("PORTAL_BASE_URL", "").strip().rstrip("/")

    # API de solo lectura para consultas externas (n8n, etc.)
    PRECIOS_API_KEY = os.environ.get("PRECIOS_API_KEY", "").strip()
    # API de encargos (crear/consultar) para integraciones externas
    ENCARGOS_API_KEY = os.environ.get("ENCARGOS_API_KEY", "").strip()

    SQLALCHEMY_DATABASE_URI = _database_url()

    @property
    def session_max_age(self) -> int:
        return self.SESSION_TTL_DAYS * 86400
