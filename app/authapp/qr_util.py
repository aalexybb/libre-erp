"""Generación del QR de la ficha de reparación (PNG en memoria)."""

from __future__ import annotations

import base64
import io

import qrcode
from flask import current_app


def url_qr_ficha(rep) -> str:
    """URL pública de la ficha que se codifica en el QR de la orden."""
    base = (current_app.config.get("PUBLIC_BASE_URL") or "").rstrip("/")
    return f"{base}/reparaciones/{rep.id}"


def qr_png_bytes(datos: str) -> bytes:
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=1,
    )
    qr.add_data(datos)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def qr_data_uri(datos: str) -> str:
    return "data:image/png;base64," + base64.b64encode(qr_png_bytes(datos)).decode("ascii")
