"""Ajustes simples clave/valor (configuración ERP)."""
from __future__ import annotations

from .db import db_session
from .models import Ajuste, utcnow

DEFAULTS = {
    "factura_serie": "INV",
    "rectificativa_serie": "RECT",
    "factura_formato": "{serie}/{year}/{id:05d}",
    "rectificativa_formato": "{serie}/{year}/{id:05d}",
    "mano_obra_defecto": "39",
}


def get_ajuste(clave: str, default: str | None = None) -> str:
    if default is None:
        default = DEFAULTS.get(clave, "")
    row = db_session.get(Ajuste, clave)
    if row is None or row.valor is None or row.valor == "":
        return str(default)
    return str(row.valor)


def set_ajuste(clave: str, valor: str | None) -> None:
    row = db_session.get(Ajuste, clave)
    if row is None:
        row = Ajuste(clave=clave, valor=valor, updated_at=utcnow())
        db_session.add(row)
    else:
        row.valor = valor
        row.updated_at = utcnow()


def get_all() -> dict[str, str]:
    from sqlalchemy import select
    vals = dict(DEFAULTS)
    for row in db_session.scalars(select(Ajuste)).all():
        if row.valor is not None and row.valor != "":
            vals[row.clave] = row.valor
    return vals
