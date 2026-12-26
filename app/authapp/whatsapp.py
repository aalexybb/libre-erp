"""Envío de avisos por WhatsApp.

El backend preferido es el archivador (Evolution): el mensaje sale del número
real configurado y queda guardado en el historial. Meta Cloud API se mantiene
como alternativa configurable (WHATSAPP_BACKEND=meta) y como fallback cuando el
archivador no está configurado.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any

from flask import current_app

from . import archivo


class WhatsAppError(Exception):
    """Error al enviar un mensaje de WhatsApp."""


def _cfg(name: str) -> str:
    return (current_app.config.get(name) or "").strip()


def _backend() -> str:
    preferido = (_cfg("WHATSAPP_BACKEND") or "auto").lower()
    if preferido in {"archive", "archivador", "evolution"}:
        return "archive"
    if preferido == "meta":
        return "meta"
    return "archive" if archivo.configurado() else "meta"


def configurado() -> bool:
    if _backend() == "archive":
        return archivo.configurado()
    return bool(_cfg("WHATSAPP_TOKEN") and _cfg("WHATSAPP_PHONE_NUMBER_ID"))


def normalizar_telefono(valor: str | None) -> str | None:
    """Devuelve el teléfono en formato internacional (solo dígitos, con prefijo 34 para ES).

    Acepta entradas con espacios, guiones, '+' o prefijo 34 ya incluido.
    """
    if valor is None:
        return None
    digitos = re.sub(r"\D+", "", str(valor))
    if not digitos:
        return None
    # Si viene con prefijo internacional 34 y número nacional de 9 dígitos
    if digitos.startswith("34") and len(digitos) == 11:
        return digitos
    # Si es un número nacional español (9 dígitos), añadir 34
    if len(digitos) == 9:
        return "34" + digitos
    # Si ya parece internacional (>=11) lo dejamos tal cual
    if len(digitos) >= 11:
        return digitos
    # Otros casos: intentar igualmente con prefijo 34
    return "34" + digitos


def _post(payload: dict[str, Any]) -> dict[str, Any]:
    token = _cfg("WHATSAPP_TOKEN")
    phone_id = _cfg("WHATSAPP_PHONE_NUMBER_ID")
    version = _cfg("WHATSAPP_API_VERSION") or "v19.0"
    if not token or not phone_id:
        raise WhatsAppError("WhatsApp no está configurado (faltan credenciales).")

    url = f"https://graph.facebook.com/{version}/{phone_id}/messages"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(body) if body else {}
            except Exception:
                parsed = {"raw": body}
            if 200 <= resp.status < 300:
                return parsed
            raise WhatsAppError(f"Error API WhatsApp ({resp.status}): {body}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise WhatsAppError(f"Error API WhatsApp ({exc.code}): {body}") from exc
    except Exception as exc:  # noqa: BLE001
        raise WhatsAppError(f"No se pudo enviar el WhatsApp: {exc}") from exc


def _enviar_template(telefono: str, nombre_template: str, idioma: str, parametros: list[str]) -> dict[str, Any]:
    destino = normalizar_telefono(telefono)
    if not destino:
        raise WhatsAppError("El encargo/cliente no tiene un teléfono válido.")

    payload = {
        "messaging_product": "whatsapp",
        "to": destino,
        "type": "template",
        "template": {
            "name": nombre_template,
            "language": {"code": idioma},
            "components": [
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": str(p)} for p in parametros],
                }
            ],
        },
    }
    return _post(payload)


# --- Textos de los avisos (equivalentes a las plantillas aprobadas) ---------

def _texto_aviso_repuesto(nombre: str, numero: str) -> str:
    cita_url = _cfg("CITA_URL")
    bloque_cita = (
        f"Pots agafar cita prèvia en el següent botó:\n{cita_url}\n\n"
        if cita_url
        else "Pots agafar cita prèvia contactant amb nosaltres.\n\n"
    )
    return (
        f"Bones  {nombre}, {_cfg('EMPRESA_EMAIL')}:\n"
        "Esperem que estigui bé, ens ha entrat una nova comanda amb el recanvi "
        "que ens havies demanat. \n"
        f"El teu codi de comanda es: {numero}\n"
        + bloque_cita
        + "Fins aviat i gràcies per la confiança"
    )


def _texto_aviso_accesorio(nombre: str, mensaje: str) -> str:
    telefono = _cfg("EMPRESA_TELEFONO_WHATSAPP") or _cfg("EMPRESA_TELEFONO")
    return (
        f"Bones {nombre}, {_cfg('EMPRESA_EMAIL')}:\n"
        f"Esperem que estigui bé, {mensaje}\n"
        f"Per a qualsevol consulta: {telefono}\n"
        "Fins aviat i gràcies per la confiança."
    )


def _texto_id(encargo) -> str:
    """Texto de código de reserva como en la plantilla de accesorios."""
    codigo = getattr(encargo, "numero", "") or ""
    if not codigo:
        return ""
    return f" Codi de reserva: {codigo}. Gracies per la confiança"


def telefono_de_encargo(encargo) -> str | None:
    tel = (getattr(encargo, "telefono", None) or "").strip() or None
    if tel:
        return tel
    cliente = getattr(encargo, "cliente", None)
    if cliente and (cliente.telefono or "").strip():
        return cliente.telefono.strip()
    return None


def enviar_aviso_repuesto(encargo) -> dict[str, Any]:
    """Repuesto recibido: avisa al cliente (aviso_repuesto_disponible, ca)."""
    nombre = (encargo.cliente.nombre if encargo.cliente else "") or "client"
    numero = getattr(encargo, "numero", "") or ""
    telefono = telefono_de_encargo(encargo)

    if _backend() == "archive":
        return archivo.enviar(telefono, _texto_aviso_repuesto(nombre, numero))

    return _enviar_template(
        telefono, "aviso_repuesto_disponible", "ca", [nombre, numero or nombre]
    )


def enviar_aviso_accesorio(encargo, resultado: str) -> dict[str, Any]:
    """Accesorio/repuesto: resultado en {recibido, recibido_diferente, no_encontrado}.

    Usa plantilla mensajes_accesorios (ca) con (nombre, mensajeTexto).
    """
    nombre = (encargo.cliente.nombre if encargo.cliente else "") or "client"
    telefono = telefono_de_encargo(encargo)
    texto_id = _texto_id(encargo)
    es_repuesto = getattr(encargo, "tipo", "") == "repuesto"
    cosa_dem = "el recanvi que ens havies demanat" if es_repuesto else "l'accesori que ens vas demanar"

    if resultado == "recibido":
        mensaje = f"ja tenim {cosa_dem}. Passa quan vulguis, sense compromís." + texto_id
    elif resultado == "recibido_diferente":
        cosa_diferent = "un recanvi diferent" if es_repuesto else "un accessori diferent"
        mensaje = (
            f"Comentar-te que ens ha entrat una nova comanda amb {cosa_diferent} del que ens havia demanat, "
            "pot passar per la botiga i veure'l sense cap compromís." + texto_id
        )
    elif resultado == "no_encontrado":
        mensaje = f"Comentar-te que no hem pogut aconseguir {cosa_dem}."
    else:
        raise WhatsAppError("Resultado de accesorio no válido.")

    if _backend() == "archive":
        return archivo.enviar(telefono, _texto_aviso_accesorio(nombre, mensaje))

    return _enviar_template(telefono, "mensajes_accesorios", "ca", [nombre, mensaje])


# --- Plantilla «teléfono reparado con éxito» (clon de la aprobada en Meta) ---

PLANTILLA_REPARADO = "telefono_reparado_con_exito"
PLANTILLA_REPARADO_IDIOMA = "en"


def _texto_reparado(nombre: str, precio: str) -> str:
    """Cuerpo de la plantilla telefono_reparado_con_exito.

    {{1}} = nombre del cliente, {{2}} = precio de la reparación.
    """
    return (
        f"Bon dia  {nombre} !\n"
        "El teu dispositiu ja està llest.\n"
        f"El preu es {precio}.\n"
        "Si pots portar en efectiu, millor (evitem comissions).\n"
        "Tens descompte en funda i protector.\n"
        "Gràcies i fins aviat!"
    )


def enviar_reparado(telefono: str | None, nombre: str, precio: str) -> dict[str, Any]:
    """Avisa al cliente de que su dispositivo ya está reparado.

    Con el archivador (Evolution) sale el texto equivalente a la plantilla;
    con Meta se manda la plantilla aprobada con los mismos parámetros.
    """
    if _backend() == "archive":
        return archivo.enviar(telefono, _texto_reparado(nombre, precio))

    return _enviar_template(
        telefono, PLANTILLA_REPARADO, PLANTILLA_REPARADO_IDIOMA, [nombre, precio]
    )
