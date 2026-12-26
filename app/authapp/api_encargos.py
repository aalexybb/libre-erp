"""API REST para crear y consultar encargos (fundas/dispositivos/repuestos)."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import or_, select

from .db import db_session
from .models import (
    Cliente,
    Encargo,
    ENCARGO_CATEGORIAS_ACCESORIO,
    ENCARGO_CATEGORIA_ACCESORIO_ETIQUETAS,
    ENCARGO_EDADES,
    ENCARGO_EDAD_ETIQUETAS,
    ENCARGO_ESTADO_ETIQUETAS,
    ENCARGO_ESTADOS,
    ENCARGO_TIPO_ETIQUETAS,
    ENCARGO_TIPOS,
    utcnow,
)

bp = Blueprint("api_encargos", __name__, url_prefix="/api/v1")


def _check_api_key() -> tuple[bool, object]:
    expected = (current_app.config.get("ENCARGOS_API_KEY") or "").strip()
    if not expected:
        return False, (jsonify({"ok": False, "error": "API no configurada"}), 503)
    got = request.headers.get("X-API-Key", "").strip()
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        got = got or auth[7:].strip()
    if not got or got != expected:
        return False, (jsonify({"ok": False, "error": "No autorizado"}), 401)
    return True, None


def _s(v) -> str:
    return str(v or "").strip()


def _norm_dni(v: str) -> str:
    return re.sub(r"\s+", "", _s(v)).upper()


def _norm_email(v: str) -> str:
    return _s(v).lower()


def _norm_phone(v: str) -> str:
    return re.sub(r"[^\d+]", "", _s(v))


def _parse_decimal(v, field: str) -> Decimal | None:
    if v is None or v == "":
        return None
    raw = str(v).strip().replace(",", ".")
    try:
        n = Decimal(raw)
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field} no es un número válido")
    if n < 0:
        raise ValueError(f"{field} no puede ser negativo")
    return n.quantize(Decimal("0.01"))


def _parse_fecha(v, field: str) -> datetime | None:
    if v is None or v == "":
        return None
    raw = str(v).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(raw, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            pass
    try:
        # ISO 8601 with Z
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        raise ValueError(f"{field} debe tener formato YYYY-MM-DD")


def _cliente_payload(c: Cliente) -> dict:
    return {
        "id": c.id,
        "nombre_completo": c.nombre,
        "dni": c.dni,
        "correo": c.correo,
        "telefono": c.telefono,
    }


def _encargo_payload(e: Encargo) -> dict:
    c = e.cliente
    data = {
        "id": e.id,
        "numero": e.numero,
        "tipo": e.tipo,
        "tipo_etiqueta": ENCARGO_TIPO_ETIQUETAS.get(e.tipo, e.tipo),
        "estado": e.estado,
        "estado_etiqueta": ENCARGO_ESTADO_ETIQUETAS.get(e.estado, e.estado),
        "cliente": _cliente_payload(c) if c else None,
        "telefono_contacto": e.telefono,
        "notas": e.notas,
        "created_at": e.created_at.isoformat() if e.created_at else None,
        "updated_at": e.updated_at.isoformat() if e.updated_at else None,
    }
    if e.tipo == "dispositivo":
        data["pedido"] = {
            "movil_actual": e.movil_actual,
            "movil_interes": e.movil_interes,
            "presupuesto": float(e.presupuesto) if e.presupuesto is not None else None,
            "fecha_deseada": e.fecha_deseada.date().isoformat() if e.fecha_deseada else None,
            "edad_rango": e.edad_rango,
            "edad_rango_etiqueta": ENCARGO_EDAD_ETIQUETAS.get(e.edad_rango, e.edad_rango),
        }
    elif e.tipo == "repuesto":
        data["pedido"] = {
            "movil_repuesto": e.movil_repuesto,
            "repuesto_desc": e.repuesto_desc,
            "precio": float(e.precio) if e.precio is not None else None,
            "urgente": bool(e.urgente),
        }
    else:
        data["pedido"] = {
            "categoria_accesorio": e.categoria_accesorio,
            "categoria_accesorio_etiqueta": ENCARGO_CATEGORIA_ACCESORIO_ETIQUETAS.get(e.categoria_accesorio, e.categoria_accesorio),
        }
    return data


def _find_or_create_cliente(data: dict) -> Cliente:
    nombre = _s(data.get("nombre_completo") or data.get("nombre"))
    dni = _norm_dni(data.get("dni"))
    correo = _norm_email(data.get("correo") or data.get("email"))
    telefono = _s(data.get("telefono"))

    cliente = None
    if dni:
        clientes = db_session.scalars(select(Cliente).where(Cliente.dni.is_not(None))).all()
        for c in clientes:
            if _norm_dni(c.dni) == dni:
                cliente = c
                break
    if cliente is None and correo:
        clientes = db_session.scalars(select(Cliente).where(Cliente.correo.is_not(None))).all()
        for c in clientes:
            if _norm_email(c.correo) == correo:
                cliente = c
                break

    if cliente is None:
        cliente = Cliente(
            nombre=nombre,
            direccion=None,
            dni=dni or None,
            telefono=telefono or None,
            correo=correo or None,
            acepta_comunicaciones=True,
            notas_internas=None,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        db_session.add(cliente)
        db_session.flush()
        return cliente

    # Actualizar datos faltantes, sin tocar dirección
    changed = False
    if nombre and not _s(cliente.nombre):
        cliente.nombre = nombre; changed = True
    if dni and not _norm_dni(cliente.dni):
        cliente.dni = dni; changed = True
    if correo and not _norm_email(cliente.correo):
        cliente.correo = correo; changed = True
    if telefono and not _s(cliente.telefono):
        cliente.telefono = telefono; changed = True
    if changed:
        cliente.updated_at = utcnow()
    return cliente


@bp.post("/encargos")
def crear_encargo():
    ok, err = _check_api_key()
    if not ok:
        return err

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"ok": False, "error": "JSON inválido o ausente"}), 400

    errores = []

    tipo = _s(data.get("tipo")).lower()
    if tipo not in ENCARGO_TIPOS:
        errores.append(f"tipo debe ser uno de: {', '.join(ENCARGO_TIPOS)}")

    # cliente
    cli = data.get("cliente") if isinstance(data.get("cliente"), dict) else {}
    nombre = _s(cli.get("nombre_completo") or cli.get("nombre") or data.get("nombre_completo") or data.get("nombre"))
    dni = _norm_dni(cli.get("dni") or data.get("dni"))
    correo = _norm_email(cli.get("correo") or cli.get("email") or data.get("correo") or data.get("email"))
    telefono = _s(cli.get("telefono") or data.get("telefono"))

    if not nombre:
        errores.append("cliente.nombre_completo es obligatorio")
    if not dni:
        errores.append("cliente.dni es obligatorio")
    if not correo:
        errores.append("cliente.correo es obligatorio")
    elif "@" not in correo:
        errores.append("cliente.correo no es válido")
    if not telefono:
        errores.append("cliente.telefono es obligatorio")

    pedido = data.get("pedido") if isinstance(data.get("pedido"), dict) else {}
    notas = _s(data.get("notas") or pedido.get("notas"))

    # tipo-specific
    parsed = {}
    if tipo == "dispositivo":
        parsed["movil_actual"] = _s(pedido.get("movil_actual") or data.get("movil_actual")) or None
        parsed["movil_interes"] = _s(pedido.get("movil_interes") or data.get("movil_interes")) or None
        try:
            parsed["presupuesto"] = _parse_decimal(pedido.get("presupuesto", data.get("presupuesto")), "pedido.presupuesto")
        except ValueError as e:
            errores.append(str(e))
        try:
            parsed["fecha_deseada"] = _parse_fecha(pedido.get("fecha_deseada", data.get("fecha_deseada")), "pedido.fecha_deseada")
        except ValueError as e:
            errores.append(str(e))
        edad = _s(pedido.get("edad_rango") or data.get("edad_rango"))
        if edad and edad not in ENCARGO_EDADES:
            errores.append(f"pedido.edad_rango debe ser uno de: {', '.join(ENCARGO_EDADES)}")
        parsed["edad_rango"] = edad or None
    elif tipo == "repuesto":
        parsed["movil_repuesto"] = _s(pedido.get("movil_repuesto") or data.get("movil_repuesto")) or None
        parsed["repuesto_desc"] = _s(pedido.get("repuesto_desc") or data.get("repuesto_desc")) or None
        try:
            parsed["precio"] = _parse_decimal(pedido.get("precio", data.get("precio")), "pedido.precio")
        except ValueError as e:
            errores.append(str(e))
        urgente = pedido.get("urgente", data.get("urgente"))
        parsed["urgente"] = bool(urgente) if urgente is not None else False
        if not parsed["movil_repuesto"] and not parsed["repuesto_desc"]:
            errores.append("para tipo repuesto indica pedido.movil_repuesto o pedido.repuesto_desc")
    elif tipo == "accesorio":
        cat = _s(pedido.get("categoria_accesorio") or data.get("categoria_accesorio")).lower()
        if not cat:
            errores.append("pedido.categoria_accesorio es obligatorio para tipo accesorio")
        elif cat not in ENCARGO_CATEGORIAS_ACCESORIO:
            errores.append(f"pedido.categoria_accesorio debe ser uno de: {', '.join(ENCARGO_CATEGORIAS_ACCESORIO)}")
        parsed["categoria_accesorio"] = cat or None

    if errores:
        return jsonify({"ok": False, "error": "Validación", "detalles": errores}), 422

    cliente = _find_or_create_cliente({"nombre": nombre, "dni": dni, "correo": correo, "telefono": telefono})

    enc = Encargo(
        tipo=tipo,
        estado="pendiente",
        cliente_id=cliente.id,
        telefono=telefono or cliente.telefono,
        notas=notas or None,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    if tipo == "dispositivo":
        enc.movil_actual = parsed.get("movil_actual")
        enc.movil_interes = parsed.get("movil_interes")
        enc.presupuesto = parsed.get("presupuesto")
        enc.fecha_deseada = parsed.get("fecha_deseada")
        enc.edad_rango = parsed.get("edad_rango")
    elif tipo == "repuesto":
        enc.movil_repuesto = parsed.get("movil_repuesto")
        enc.repuesto_desc = parsed.get("repuesto_desc")
        enc.precio = parsed.get("precio")
        enc.urgente = bool(parsed.get("urgente"))
    elif tipo == "accesorio":
        enc.categoria_accesorio = parsed.get("categoria_accesorio")

    db_session.add(enc)
    db_session.commit()
    db_session.refresh(enc)
    return jsonify({"ok": True, "encargo": _encargo_payload(enc)}), 201


@bp.get("/encargos")
def listar_encargos():
    ok, err = _check_api_key()
    if not ok:
        return err

    stmt = select(Encargo).order_by(Encargo.id.desc())
    tipo = _s(request.args.get("tipo")).lower()
    if tipo:
        if tipo not in ENCARGO_TIPOS:
            return jsonify({"ok": False, "error": f"tipo debe ser uno de: {', '.join(ENCARGO_TIPOS)}"}), 400
        stmt = stmt.where(Encargo.tipo == tipo)
    estado = _s(request.args.get("estado")).lower()
    if estado:
        if estado not in ENCARGO_ESTADOS:
            return jsonify({"ok": False, "error": f"estado debe ser uno de: {', '.join(ENCARGO_ESTADOS)}"}), 400
        stmt = stmt.where(Encargo.estado == estado)
    cliente_id = _s(request.args.get("cliente_id"))
    if cliente_id.isdigit():
        stmt = stmt.where(Encargo.cliente_id == int(cliente_id))

    dni = _norm_dni(request.args.get("dni"))
    telefono = _norm_phone(request.args.get("telefono"))
    q = _s(request.args.get("q"))
    if dni or telefono or q:
        stmt = stmt.join(Cliente, Encargo.cliente_id == Cliente.id)
        if dni:
            stmt = stmt.where(Cliente.dni.is_not(None))
        if telefono:
            stmt = stmt.where(Cliente.telefono.is_not(None))

    limit = request.args.get("limit", "50")
    try:
        limit_n = max(1, min(200, int(limit)))
    except Exception:
        limit_n = 50

    rows = list(db_session.scalars(stmt.limit(500)).all())

    # post-filter for normalized dni/telefono/q
    if dni:
        rows = [e for e in rows if _norm_dni(e.cliente.dni) == dni]
    if telefono:
        rows = [e for e in rows if telefono in _norm_phone(e.cliente.telefono) or telefono in _norm_phone(e.telefono)]
    if q:
        qn = q.lower()
        def _hit(e: Encargo) -> bool:
            c = e.cliente
            blob = " ".join([
                str(e.id), e.numero, e.tipo, e.estado, _s(e.notas),
                _s(e.movil_actual), _s(e.movil_interes), _s(e.movil_repuesto), _s(e.repuesto_desc),
                _s(e.categoria_accesorio), _s(c.nombre), _s(c.dni), _s(c.correo), _s(c.telefono),
            ]).lower()
            return qn in blob
        rows = [e for e in rows if _hit(e)]

    rows = rows[:limit_n]
    return jsonify({"ok": True, "total": len(rows), "resultados": [_encargo_payload(e) for e in rows]})


@bp.get("/encargos/<int:encargo_id>")
def obtener_encargo(encargo_id: int):
    ok, err = _check_api_key()
    if not ok:
        return err
    enc = db_session.get(Encargo, encargo_id)
    if enc is None:
        return jsonify({"ok": False, "error": "Encargo no encontrado"}), 404
    return jsonify({"ok": True, "encargo": _encargo_payload(enc)})
