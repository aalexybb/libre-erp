"""Historial automático de cambios en las reparaciones.

Escucha cada flush de SQLAlchemy y guarda en `reparaciones_historial` el alta,
las modificaciones (campo a campo, de la reparación y de su dispositivo) y la
baja, con el usuario y el agente que las hicieron.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal

from flask import g, has_request_context
from flask import session as flask_session
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from .models import Dispositivo, HistorialReparacion, Reparacion, utcnow

# Cambios que no aportan nada al historial.
CAMPOS_IGNORADOS = {"created_at", "updated_at"}


def _quien() -> tuple[str | None, str | None]:
    """(agente, usuario) de la petición actual, si la hay."""
    agente = usuario = None
    if has_request_context():
        agente = flask_session.get("agente_nombre")
        user = getattr(g, "current_user", None)
        if user is not None:
            usuario = getattr(user, "username", None)
    return agente, usuario


def _texto(valor):
    if valor is None:
        return None
    if isinstance(valor, bool):
        return "Sí" if valor else "No"
    if isinstance(valor, datetime):
        return valor.strftime("%Y-%m-%d %H:%M")
    if isinstance(valor, date):
        return valor.strftime("%Y-%m-%d")
    if isinstance(valor, Decimal):
        return f"{valor:.2f}"
    return str(valor)


def _cambios(obj) -> list[dict]:
    """Cambios {campo, antes, despues} de las columnas del objeto."""
    estado = inspect(obj)
    cambios = []
    for prop in estado.mapper.column_attrs:
        clave = prop.key
        if clave in CAMPOS_IGNORADOS:
            continue
        hist = estado.attrs[clave].history
        if not hist.has_changes():
            continue
        antes = hist.deleted[0] if hist.deleted else None
        despues = hist.added[0] if hist.added else None
        if antes == despues:
            continue
        cambios.append({"campo": clave, "antes": _texto(antes), "despues": _texto(despues)})
    return cambios


def _numero(rep_id: int | None) -> str | None:
    return f"REP-{rep_id:05d}" if rep_id else None


@event.listens_for(Session, "before_flush")
def _registrar_historial(sesion, flush_context, instances):
    agente, usuario = _quien()

    # Altas: el id aún no existe, así que se enlaza por relación.
    for obj in list(sesion.new):
        if isinstance(obj, Reparacion):
            entrada = HistorialReparacion(
                usuario=usuario, agente=agente, accion="creada", created_at=utcnow()
            )
            entrada.reparacion = obj
            sesion.add(entrada)

    # Bajas: se guarda el número para no perder el rastro.
    for obj in list(sesion.deleted):
        if isinstance(obj, Reparacion):
            sesion.add(
                HistorialReparacion(
                    reparacion_id=obj.id,
                    numero_reparacion=_numero(obj.id),
                    usuario=usuario,
                    agente=agente,
                    accion="eliminada",
                    created_at=utcnow(),
                )
            )

    # Modificaciones: reparación y su dispositivo, agrupadas por reparación.
    cambios_por_rep: dict[int, list[dict]] = {}
    for obj in list(sesion.dirty):
        if isinstance(obj, Reparacion):
            rep_id = obj.id
            cambios = _cambios(obj)
        elif isinstance(obj, Dispositivo) and obj.reparacion_id:
            rep_id = obj.reparacion_id
            cambios = _cambios(obj)
            for cambio in cambios:
                cambio["campo"] = "dispositivo." + cambio["campo"]
        else:
            continue
        if rep_id and cambios:
            cambios_por_rep.setdefault(rep_id, []).extend(cambios)

    for rep_id, cambios in cambios_por_rep.items():
        sesion.add(
            HistorialReparacion(
                reparacion_id=rep_id,
                numero_reparacion=_numero(rep_id),
                usuario=usuario,
                agente=agente,
                accion="modificada",
                detalles=json.dumps(cambios, ensure_ascii=False),
                created_at=utcnow(),
            )
        )
