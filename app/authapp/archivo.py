"""Cliente HTTP del archivador de WhatsApp.

El ERP nunca habla con Evolution ni con Meta directamente para el chat: pide
la conversación y los envíos al archivador, que es quien conserva el historial
y quien tiene la sesión de WhatsApp.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from flask import current_app


class ArchivoError(Exception):
    """Error al comunicarse con el archivador."""


def _cfg(name: str) -> str:
    return (current_app.config.get(name) or "").strip()


def configurado() -> bool:
    return bool(_cfg("ARCHIVE_URL") and _cfg("ARCHIVE_API_TOKEN"))


def normalizar_telefono(valor: str | None) -> str | None:
    """Devuelve solo dígitos, con prefijo 34 para números españoles de 9 cifras."""
    digitos = re.sub(r"\D+", "", str(valor or ""))
    if not digitos:
        return None
    if digitos.startswith("00"):
        digitos = digitos[2:]
    if len(digitos) == 9:
        return "34" + digitos
    return digitos


def _request(
    method: str,
    path: str,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    base = _cfg("ARCHIVE_URL").rstrip("/")
    token = _cfg("ARCHIVE_API_TOKEN")
    if not base or not token:
        raise ArchivoError("El archivador de WhatsApp no está configurado.")

    url = f"{base}{path}"
    if params:
        limpio = {k: v for k, v in params.items() if v not in (None, "")}
        if limpio:
            url += "?" + urllib.parse.urlencode(limpio)

    data = None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    peticion = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(peticion, timeout=30) as respuesta:
            bruto = respuesta.read().decode("utf-8", "replace")
            return json.loads(bruto) if bruto else {}
    except urllib.error.HTTPError as exc:
        bruto = exc.read().decode("utf-8", "replace")
        try:
            detalle = json.loads(bruto).get("detail") or bruto
        except Exception:  # noqa: BLE001
            detalle = bruto
        raise ArchivoError(
            f"El archivador respondió {exc.code}: {str(detalle)[:300]}"
        ) from exc
    except urllib.error.URLError as exc:
        raise ArchivoError(
            f"No se pudo conectar con el archivador: {exc.reason}"
        ) from exc
    except (ValueError, OSError) as exc:
        raise ArchivoError(f"Respuesta no válida del archivador: {exc}") from exc


def chat(telefono: str, limite: int = 120, sync: bool = False) -> dict[str, Any]:
    """Devuelve el chat del teléfono (mensajes en orden cronológico)."""
    return _request(
        "GET",
        "/api/erp/chat",
        {
            "telefono": telefono,
            "limite": limite,
            "sync": "1" if sync else None,
        },
    )


def enviar(telefono: str | None, texto: str) -> dict[str, Any]:
    """Envía un texto por WhatsApp a través del archivador."""
    destino = normalizar_telefono(telefono)
    if not destino:
        raise ArchivoError("El encargo/cliente no tiene un teléfono válido.")
    limpio = (texto or "").strip()
    if not limpio:
        raise ArchivoError("El mensaje está vacío.")
    return _request(
        "POST",
        "/api/erp/chat/enviar",
        payload={"telefono": destino, "texto": limpio},
    )


def enviar_media(
    telefono: str | None,
    tipo: str,
    contenido_base64: str,
    nombre: str,
    mimetype: str,
    caption: str = "",
) -> dict[str, Any]:
    """Envía una foto, audio, vídeo o documento por WhatsApp (vía archivador)."""
    destino = normalizar_telefono(telefono)
    if not destino:
        raise ArchivoError("El cliente no tiene un teléfono válido.")
    if not contenido_base64:
        raise ArchivoError("El archivo está vacío.")
    return _request(
        "POST",
        "/api/erp/chat/enviar_media",
        payload={
            "telefono": destino,
            "tipo": tipo,
            "base64": contenido_base64,
            "mimetype": mimetype or "application/octet-stream",
            "nombre": nombre or "archivo",
            "caption": caption or "",
        },
    )


def media(mensaje_id: str, telefono: str | None = None) -> tuple[bytes, str, str]:
    """Descarga un adjunto del archivador: (contenido, mimetype, nombre)."""
    base = _cfg("ARCHIVE_URL").rstrip("/")
    token = _cfg("ARCHIVE_API_TOKEN")
    if not base or not token:
        raise ArchivoError("El archivador de WhatsApp no está configurado.")

    ruta = f"/api/erp/media/{urllib.parse.quote(str(mensaje_id or ''), safe='')}"
    if telefono:
        ruta += "?" + urllib.parse.urlencode({"telefono": telefono})

    peticion = urllib.request.Request(
        f"{base}{ruta}", headers={"Authorization": f"Bearer {token}"}
    )
    try:
        with urllib.request.urlopen(peticion, timeout=150) as respuesta:
            contenido = respuesta.read()
            mimetype = respuesta.headers.get_content_type() or "application/octet-stream"
            nombre = "adjunto"
            disposicion = respuesta.headers.get("Content-Disposition") or ""
            coincidencia = re.search(r"filename\*=UTF-8''([^;]+)", disposicion)
            if coincidencia:
                nombre = urllib.parse.unquote(coincidencia.group(1))
            else:
                coincidencia = re.search(r'filename="?([^";]+)"?', disposicion)
                if coincidencia:
                    nombre = coincidencia.group(1)
    except urllib.error.HTTPError as exc:
        detalle = exc.read().decode("utf-8", "replace")[:200]
        raise ArchivoError(f"El archivador respondió {exc.code}: {detalle}") from exc
    except urllib.error.URLError as exc:
        raise ArchivoError(f"No se pudo conectar con el archivador: {exc.reason}") from exc
    except OSError as exc:
        raise ArchivoError(f"No se pudo descargar el adjunto: {exc}") from exc

    if not contenido:
        raise ArchivoError("El adjunto está vacío.")
    return contenido, mimetype, nombre
