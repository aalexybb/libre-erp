"""Lee por IMAP las respuestas de los clientes y las engancha a su reparación.

Los correos que envía el ERP llevan un Message-ID propio; cuando el cliente
responde, su mensaje cita ese id (In-Reply-To / References) y así se enlaza
solo con la reparación. Si el cliente escribe un correo nuevo (sin citar
nada), se busca por su dirección en la ficha del cliente y se asigna a su
reparación más reciente.

Cada respuesta se guarda como `CorreoReparacion` con `direccion='entrante'`
para que aparezca en el chatter de la ficha. Es idempotente: se deduplica por
Message-ID y se recuerda el último UID procesado en la tabla `ajustes`.
"""

from __future__ import annotations

import email
import imaplib
import logging
import re
from email import policy
from email.utils import parseaddr, parsedate_to_datetime
from html import unescape
from typing import Any

from flask import current_app
from sqlalchemy import func, select

log = logging.getLogger("authapp.correo_entrante")

MAX_CUERPO = 20000


def _cfg(nombre: str, defecto: str = "") -> str:
    valor = current_app.config.get(nombre)
    if valor in (None, ""):
        return (defecto or "").strip()
    return str(valor).strip()


def _host() -> str:
    return _cfg("IMAP_HOST", _cfg("MAIL_HOST"))


def _usuario() -> str:
    return _cfg("IMAP_USER", _cfg("MAIL_USER"))


def _clave() -> str:
    return _cfg("IMAP_PASSWORD", _cfg("MAIL_PASSWORD"))


def configurado() -> bool:
    """True si hay datos para conectarse al buzón de correo entrante."""
    return bool(_host() and _usuario() and _clave())


def _conectar() -> imaplib.IMAP4:
    host = _host()
    puerto = int(_cfg("IMAP_PORT") or 993)
    usar_ssl = _cfg("IMAP_SSL", "true").lower() not in ("false", "0", "no")
    if usar_ssl:
        conexion = imaplib.IMAP4_SSL(host, puerto, timeout=30)
    else:
        conexion = imaplib.IMAP4(host, puerto, timeout=30)
    conexion.login(_usuario(), _clave())
    return conexion


# ---------------------------------------------------------------------------
# Memoria del último UID leído
# ---------------------------------------------------------------------------


def _uid_clave() -> str:
    return f"imap_uid:{_usuario()}"[:80]


def _ultimo_uid() -> int:
    from .db import db_session
    from .models import Ajuste

    fila = db_session.get(Ajuste, _uid_clave())
    try:
        return int(fila.valor or 0) if fila else 0
    except (TypeError, ValueError):
        return 0


def _guardar_uid(uid: int) -> None:
    from .db import db_session
    from .models import Ajuste, utcnow

    fila = db_session.get(Ajuste, _uid_clave())
    if fila is None:
        db_session.add(Ajuste(clave=_uid_clave(), valor=str(uid), updated_at=utcnow()))
    else:
        fila.valor = str(uid)
    db_session.commit()


# ---------------------------------------------------------------------------
# Lectura y limpieza del mensaje
# ---------------------------------------------------------------------------


def _limpiar_html(texto: str) -> str:
    texto = re.sub(r"(?is)<(script|style).*?</\1>", " ", texto)
    texto = re.sub(r"(?i)<br\s*/?>", "\n", texto)
    texto = re.sub(r"(?i)</(p|div|tr|li|h\d)>", "\n", texto)
    texto = re.sub(r"(?s)<[^>]+>", " ", texto)
    texto = unescape(texto)
    texto = re.sub(r"[ \t]+", " ", texto)
    return re.sub(r"\n{3,}", "\n\n", texto).strip()


def _cuerpo(msg) -> str:
    try:
        parte = msg.get_body(preferencelist=("plain", "html"))
    except Exception:  # noqa: BLE001 - correos mal formados
        parte = None
    if parte is None:
        return ""
    try:
        contenido = parte.get_content()
    except Exception:  # noqa: BLE001
        return ""
    if not isinstance(contenido, str):
        return ""
    if parte.get_content_subtype() == "html":
        contenido = _limpiar_html(contenido)
    # Quita la cita del correo original para no duplicar el hilo.
    corte = re.split(
        r"(?mi)^\s*(el .{0,120} escribi[oó]|----- ?mensaje original|de: .+|from: .+)$",
        contenido,
        maxsplit=1,
    )
    return (corte[0] or "").strip()[:MAX_CUERPO]


def _ids_citados(msg) -> list[str]:
    """Message-IDs citados (In-Reply-To y References), sin <>."""
    bruto = f"{msg.get('In-Reply-To') or ''} {msg.get('References') or ''}"
    ids = re.findall(r"<([^<>]+)>", bruto)
    vistos: list[str] = []
    for i in ids:
        limpio = i.strip()
        if limpio and limpio not in vistos:
            vistos.append(limpio)
    return vistos


def _es_propio(direccion: str) -> bool:
    """Correos del propio ERP/bot o rebotes: no son respuestas de clientes."""
    d = (direccion or "").lower()
    propias = {
        _cfg("MAIL_USER").lower(),
        _cfg("MAIL_FROM").lower(),
        _cfg("MAIL_REPLY_TO").lower(),
        _usuario().lower(),
    }
    if d in propias - {""}:
        return True
    return any(
        d.startswith(prefijo) for prefijo in ("mailer-daemon@", "postmaster@", "noreply@", "no-reply@")
    )


# ---------------------------------------------------------------------------
# Emparejamiento con la reparación
# ---------------------------------------------------------------------------


def _reparacion_por_message_id(ids: list[str]):
    from .db import db_session
    from .models import CorreoReparacion

    if not ids:
        return None
    registro = db_session.scalar(
        select(CorreoReparacion)
        .where(CorreoReparacion.message_id.in_(ids))
        .order_by(CorreoReparacion.id.desc())
        .limit(1)
    )
    return registro.reparacion_id if registro else None


def _reparacion_por_remitente(remitente: str):
    from .db import db_session
    from .models import Cliente, Reparacion

    if not remitente:
        return None
    cliente = db_session.scalar(
        select(Cliente).where(func.lower(Cliente.correo) == remitente.lower()).limit(1)
    )
    if cliente is None:
        return None
    rep = db_session.scalar(
        select(Reparacion)
        .where(Reparacion.cliente_id == cliente.id)
        .order_by(Reparacion.created_at.desc(), Reparacion.id.desc())
        .limit(1)
    )
    return rep.id if rep else None


def _ya_guardado(message_id: str) -> bool:
    from .db import db_session
    from .models import CorreoReparacion

    if not message_id:
        return False
    return bool(
        db_session.scalar(
            select(CorreoReparacion.id).where(CorreoReparacion.message_id == message_id).limit(1)
        )
    )


# ---------------------------------------------------------------------------
# Sincronización
# ---------------------------------------------------------------------------


def sincronizar(limite: int = 200) -> dict[str, Any]:
    """Procesa los correos nuevos del buzón. Devuelve un resumen."""
    from .db import db_session
    from .models import CorreoReparacion, utcnow

    if not configurado():
        return {"ok": False, "motivo": "IMAP no configurado"}

    ultimo = _ultimo_uid()
    resumen = {"ok": True, "leidos": 0, "guardados": 0, "sin_reparacion": 0, "ultimo_uid": ultimo}
    conexion = _conectar()
    try:
        conexion.select("INBOX")
        criterio = f"UID {ultimo + 1}:*" if ultimo else "ALL"
        _, datos = conexion.uid("search", None, criterio)
        uids = [u for u in (datos[0] or b"").split() if u.isdigit()]
        uids = [int(u) for u in uids][-limite:]
        maximo = ultimo
        for uid in uids:
            maximo = max(maximo, uid)
            _, bruto = conexion.uid("fetch", str(uid), "(RFC822)")
            if not bruto or not bruto[0] or not isinstance(bruto[0], tuple):
                continue
            msg = email.message_from_bytes(bruto[0][1], policy=policy.default)
            resumen["leidos"] += 1

            remitente = parseaddr(str(msg.get("From") or ""))[1].strip()
            if not remitente or _es_propio(remitente):
                continue
            if (msg.get_content_type() or "") == "multipart/report":
                continue  # rebote / informe de entrega

            message_id = (msg.get("Message-ID") or "").strip().strip("<>")
            if not message_id or _ya_guardado(message_id):
                continue

            citados = _ids_citados(msg)
            reparacion_id = _reparacion_por_message_id(citados) or _reparacion_por_remitente(
                remitente
            )
            if reparacion_id is None:
                resumen["sin_reparacion"] += 1
                continue

            fecha = None
            try:
                fecha = parsedate_to_datetime(str(msg.get("Date") or ""))
            except (TypeError, ValueError):
                fecha = None
            if fecha is None:
                fecha = utcnow()
            elif fecha.tzinfo is not None:
                fecha = fecha.astimezone().replace(tzinfo=None)

            db_session.add(
                CorreoReparacion(
                    reparacion_id=reparacion_id,
                    tipo="respuesta",
                    destinatario=remitente[:120],
                    asunto=(str(msg.get("Subject") or "(sin asunto)"))[:255],
                    cuerpo=_cuerpo(msg),
                    adjunto=False,
                    estado="recibido",
                    direccion="entrante",
                    message_id=message_id[:255],
                    en_reply_to=(citados[0][:255] if citados else None),
                    created_at=fecha,
                )
            )
            db_session.commit()
            resumen["guardados"] += 1
        if maximo > ultimo:
            _guardar_uid(maximo)
            resumen["ultimo_uid"] = maximo
    finally:
        try:
            conexion.logout()
        except Exception:  # noqa: BLE001
            pass
        db_session.remove()
    return resumen


def main() -> None:
    """Ejecutable por cron: `python -m authapp.correo_entrante`."""
    from . import create_app

    app = create_app()
    with app.app_context():
        print(sincronizar())


if __name__ == "__main__":
    main()
