"""Filtros avanzados reutilizables para listados.

Formato (query params GET):
  - af_match: "all" (todos/AND, por defecto) o "any" (cualquiera/OR)
  - af_filters: JSON con una lista de reglas:
      [{"field": "...", "op": "...", "value": "...", "value2": "..."}]

Operadores: eq, neq, contains, ncontains, gt, lt, between
Tipos de campo: text, number, date, choice, bool
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import and_, not_, or_


OPERADORES = ("eq", "neq", "contains", "ncontains", "gt", "lt", "between")

OPS_POR_TIPO = {
    "text": {"eq", "neq", "contains", "ncontains"},
    "number": {"eq", "neq", "gt", "lt", "between"},
    "date": {"eq", "neq", "gt", "lt", "between"},
    "choice": {"eq", "neq"},
    "bool": {"eq", "neq"},
}

# Etiquetas para la UI (también útiles como referencia).
OP_ETIQUETAS = {
    "eq": "es igual a",
    "neq": "no es igual a",
    "contains": "contiene",
    "ncontains": "no contiene",
    "gt": "mayor que",
    "lt": "menor que",
    "between": "está entre",
}


def parsear(args) -> tuple[str, list[dict]]:
    """Devuelve (match, reglas_validas_sintacticamente)."""
    match = (args.get("af_match") or "all").strip().lower()
    if match not in ("all", "any"):
        match = "all"
    raw = (args.get("af_filters") or "").strip()
    if not raw:
        return match, []
    try:
        data = json.loads(raw)
    except Exception:
        return match, []
    if not isinstance(data, list):
        return match, []
    reglas = []
    for item in data:
        if not isinstance(item, dict):
            continue
        reglas.append(
            {
                "field": str(item.get("field") or "").strip(),
                "op": str(item.get("op") or "").strip(),
                "value": "" if item.get("value") is None else str(item.get("value")),
                "value2": "" if item.get("value2") is None else str(item.get("value2")),
            }
        )
    return match, reglas


def _a_decimal(valor):
    try:
        return Decimal(str(valor).strip().replace(",", "."))
    except (InvalidOperation, ValueError, AttributeError):
        return None


def _a_fecha(valor):
    try:
        return datetime.strptime(str(valor).strip(), "%Y-%m-%d").date()
    except Exception:
        return None


def _a_bool(valor):
    v = str(valor).strip().lower()
    if v in ("1", "true", "si", "sí", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    return None


def _condicion(expr, tipo, op, valor, valor2):
    """Construye una condición SQLAlchemy o None si la regla no es aplicable."""
    if op not in OPERADORES:
        return None
    permitidos = OPS_POR_TIPO.get(tipo, set())
    if op not in permitidos:
        return None

    v = (valor or "").strip()
    v2 = (valor2 or "").strip()

    if tipo == "text":
        if op == "eq":
            return expr == v
        if op == "neq":
            return expr != v
        if op == "contains":
            return expr.like(f"%{v}%")
        if op == "ncontains":
            return not_(expr.like(f"%{v}%"))
        return None

    if tipo == "number":
        n = _a_decimal(v)
        if op == "between":
            n2 = _a_decimal(v2)
            if n is None or n2 is None:
                return None
            lo, hi = (n, n2) if n <= n2 else (n2, n)
            return and_(expr >= lo, expr <= hi)
        if n is None:
            return None
        if op == "eq":
            return expr == n
        if op == "neq":
            return expr != n
        if op == "gt":
            return expr > n
        if op == "lt":
            return expr < n
        return None

    if tipo == "date":
        # expr puede ser DateTime: comparamos por rango de día.
        d = _a_fecha(v)
        if op == "between":
            d2 = _a_fecha(v2)
            if d is None or d2 is None:
                return None
            lo, hi = (d, d2) if d <= d2 else (d2, d)
            start = datetime.combine(lo, datetime.min.time(), tzinfo=timezone.utc)
            end = datetime.combine(hi + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
            return and_(expr >= start, expr < end)
        if d is None:
            return None
        start = datetime.combine(d, datetime.min.time(), tzinfo=timezone.utc)
        next_day = start + timedelta(days=1)
        if op == "eq":
            return and_(expr >= start, expr < next_day)
        if op == "neq":
            return or_(expr < start, expr >= next_day, expr.is_(None))
        if op == "gt":
            # estrictamente después del día indicado
            return expr >= next_day
        if op == "lt":
            # estrictamente antes del día indicado
            return expr < start
        return None

    if tipo == "choice":
        # igualdad exacta al valor de la opción
        if op == "eq":
            return expr == v
        if op == "neq":
            return expr != v
        return None

    if tipo == "bool":
        b = _a_bool(v)
        if b is None:
            return None
        if op == "eq":
            return expr.is_(b)
        if op == "neq":
            return expr.is_(not b)
        return None

    return None


def aplicar(stmt, campos: dict, match: str, reglas: list[dict]):
    """Aplica reglas a stmt.

    campos: {field_key: {"expr": <col/expr>, "type": "<tipo>"}} (whitelist).
    Devuelve (stmt, condiciones_aplicadas:int).
    """
    condiciones = []
    for regla in reglas or []:
        key = (regla.get("field") or "").strip()
        spec = campos.get(key)
        if not spec:
            continue
        op = (regla.get("op") or "").strip()
        cond = _condicion(
            spec["expr"],
            spec.get("type", "text"),
            op,
            regla.get("value", ""),
            regla.get("value2", ""),
        )
        if cond is not None:
            condiciones.append(cond)

    if not condiciones:
        return stmt, 0

    combinador = or_ if match == "any" else and_
    return stmt.where(combinador(*condiciones)), len(condiciones)


def serializar(reglas: list[dict]) -> str:
    """JSON compacto para reenviar al template/JS."""
    try:
        return json.dumps(reglas or [], ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return "[]"
