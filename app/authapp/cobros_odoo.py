"""Registro de cobros de reparaciones en Odoo (a través del servicio de cobros).

El interruptor COBROS_EN_ODOO decide dónde queda registrado el cobro de una
reparación: en Odoo (este módulo) o en el POS del propio ERP.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from decimal import Decimal

from flask import current_app


class CobroOdooError(Exception):
    """Error al registrar el cobro en Odoo."""


def configurado() -> bool:
    """True si el envío al servicio de cobros está activo y configurado."""
    cfg = current_app.config
    return bool(
        cfg.get("COBROS_EN_ODOO") and cfg.get("COBROS_URL") and cfg.get("COBROS_PASSWORD")
    )


def registrar_cobro(rep, metodo: str, entregado=None, lleva_protector: bool = False) -> dict:
    """Envía el cobro al servicio de cobros y devuelve su respuesta."""
    cfg = current_app.config
    url = (cfg.get("COBROS_URL") or "").strip()
    clave = (cfg.get("COBROS_PASSWORD") or "").strip()
    if not url or not clave:
        raise CobroOdooError(
            "el servicio de cobros no está configurado (COBROS_URL / COBROS_PASSWORD)."
        )

    cliente = rep.cliente.nombre if rep.cliente else ""
    referencia = " · ".join(parte for parte in (rep.numero, cliente) if parte)

    datos = {
        "password": clave,
        "referencia": referencia,
        # El servicio de cobros suma el protector aparte: el ajuste manual va
        # incluido en el precio base para que el total coincida.
        "precio": f"{(Decimal(rep.precio or 0) + Decimal(rep.ajuste or 0)):.2f}",
        "lleva_protector": bool(lleva_protector),
        "metodo": "Tarjeta" if metodo == "tarjeta" else "Efectivo",
        "entregado": f"{Decimal(entregado):.2f}" if entregado is not None else None,
    }

    peticion = urllib.request.Request(
        url,
        data=json.dumps(datos).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )

    try:
        with urllib.request.urlopen(peticion, timeout=60) as respuesta:
            bruto = respuesta.read().decode("utf-8", "replace")
            resultado = json.loads(bruto) if bruto else {}
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise CobroOdooError("el servicio rechazó la clave (401).") from exc
        raise CobroOdooError(f"el servicio respondió con error {exc.code}.") from exc
    except urllib.error.URLError as exc:
        raise CobroOdooError(f"no se pudo conectar con el servicio ({exc.reason}).") from exc
    except ValueError as exc:
        raise CobroOdooError("el servicio devolvió una respuesta no válida.") from exc

    if not isinstance(resultado, dict) or resultado.get("status") != "ok":
        detalle = resultado.get("detail") if isinstance(resultado, dict) else None
        raise CobroOdooError(detalle or "el servicio no confirmó el cobro.")
    return resultado
