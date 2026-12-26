"""Datos públicos de la empresa, configurables por variables de entorno."""

from __future__ import annotations

from pathlib import Path

from flask import current_app


def empresa_actual(cfg=None) -> dict:
    """Devuelve los datos de la empresa que se muestran en la app.

    Los valores salen de las variables EMPRESA_* del entorno (con valores
    genéricos de ejemplo si no están definidas).
    """
    if cfg is None:
        cfg = current_app.config

    def valor(clave: str, defecto: str = "") -> str:
        return (cfg.get(clave) or "").strip() or defecto

    telefono = valor("EMPRESA_TELEFONO", "+34 000 000 000")
    return {
        "nombre": valor("EMPRESA_NOMBRE", "Mi Empresa S.L."),
        "marca": valor("EMPRESA_MARCA", "Mi Empresa"),
        "nif": valor("EMPRESA_NIF", "B00000000"),
        "direccion": valor("EMPRESA_DIRECCION", "Dirección"),
        "ciudad": valor("EMPRESA_CIUDAD", "00000 Ciudad"),
        "provincia": valor("EMPRESA_PROVINCIA", "Provincia"),
        "lema": valor("EMPRESA_LEMA", "Soluciones tecnológicas"),
        "email": valor("EMPRESA_EMAIL", "contacto@example.com"),
        "telefono": telefono,
        "telefono_whatsapp": valor("EMPRESA_TELEFONO_WHATSAPP", telefono),
        "logo": valor("EMPRESA_LOGO", "img/logo-empresa.png").lstrip("/"),
    }


def ruta_logo() -> Path | None:
    """Ruta absoluta del logo dentro de static/, o None si no existe."""
    if not current_app.static_folder:
        return None
    base = Path(current_app.static_folder).resolve()
    rel = empresa_actual()["logo"]
    candidato = (base / rel).resolve()
    try:
        candidato.relative_to(base)
    except ValueError:
        return None
    return candidato if candidato.is_file() else None
