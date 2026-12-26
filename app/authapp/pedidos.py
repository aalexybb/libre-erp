"""Módulo Encargos: solicitudes de clientes (dispositivo, repuesto, accesorio)."""

from datetime import datetime, timezone
import logging
import threading
from decimal import Decimal, InvalidOperation

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import select

from . import archivo, whatsapp

log = logging.getLogger(__name__)
from .db import db_session
from .decorators import login_required
from .models import (
    Cliente,
    Dispositivo,
    Encargo,
    ENCARGO_CATEGORIA_ACCESORIO_ETIQUETAS,
    ENCARGO_CATEGORIAS_ACCESORIO,
    ENCARGO_EDAD_ETIQUETAS,
    ENCARGO_EDADES,
    ENCARGO_ESTADO_ETIQUETAS,
    ENCARGO_ESTADOS,
    ENCARGO_TIPO_ETIQUETAS,
    ENCARGO_TIPOS,
    Reparacion,
    utcnow,
)
from .session import csrf_ok, new_csrf

bp = Blueprint("pedidos", __name__, url_prefix="/pedidos")


def _clientes():
    return db_session.scalars(select(Cliente).order_by(Cliente.nombre.asc())).all()


def _enviar_aviso_fondo(app, encargo_id: int, tipo_aviso: str, resultado: str | None = None) -> None:
    """Envía en segundo plano un WhatsApp de encargo ya movido/actualizado."""
    from .db import db_session
    from .models import Encargo

    with app.app_context():
        try:
            enc = db_session.get(Encargo, encargo_id)
            if enc is None:
                return
            if tipo_aviso == "repuesto":
                whatsapp.enviar_aviso_repuesto(enc)
            elif tipo_aviso == "accesorio":
                whatsapp.enviar_aviso_accesorio(enc, resultado or "recibido")
        except Exception:  # noqa: BLE001
            log.exception("Error enviando WhatsApp de encargo %s en segundo plano", encargo_id)
        finally:
            db_session.remove()


def _encolar_aviso(encargo_id: int, tipo_aviso: str, resultado: str | None = None) -> None:
    app = current_app._get_current_object()
    hilo = threading.Thread(
        target=_enviar_aviso_fondo,
        args=(app, encargo_id, tipo_aviso, resultado),
        daemon=True,
    )
    hilo.start()


def _parse_decimal(valor: str):
    valor = (valor or "").strip().replace(",", ".")
    if not valor:
        return None
    try:
        n = Decimal(valor)
    except InvalidOperation:
        raise ValueError("no es un número válido")
    if n < 0:
        raise ValueError("no puede ser negativo")
    return n.quantize(Decimal("0.01"))


def _parse_fecha(valor: str):
    valor = (valor or "").strip()
    if not valor:
        return None
    try:
        d = datetime.strptime(valor, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("fecha no válida")
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


# ------------------------------------------------------------------ tablero
#
# Vista tipo Trello: una columna por fase y tarjetas (encargos) que se mueven
# entre columnas arrastrando o con el desplegable de cada tarjeta.

COLUMNAS_TABLERO = (
    ("pedido", "Pedido"),
    ("recibido", "Recibido"),
    ("no_encontrado", "No encontrado"),
    ("cancelado", "Archivado"),
)

# Columna del tablero que corresponde a cada estado del encargo.
COLUMNA_DE_ESTADO = {
    "pendiente": "pedido",
    "gestionado": "pedido",
    "avisado": "pedido",
    "en_tienda": "pedido",
    "recibido": "recibido",
    "recibido_diferente": "recibido",
    "cobrado": "recibido",
    "no_encontrado": "no_encontrado",
    "cancelado": "cancelado",
}

# Estado al que lleva cada columna al soltar una tarjeta.
ESTADO_DE_COLUMNA = {
    "pedido": "pendiente",
    "recibido": "recibido",
    "no_encontrado": "no_encontrado",
    "cancelado": "cancelado",
}


@bp.get("/tablero")
@bp.get("/")
@login_required
def tablero():
    tipo = (request.args.get("tipo") or "dispositivo").strip()
    if tipo not in ENCARGO_TIPOS:
        tipo = "dispositivo"
    encargos = db_session.scalars(
        select(Encargo)
        .where(Encargo.tipo == tipo)
        .order_by(Encargo.id.desc())
        .limit(500)
    ).unique().all()

    columnas_def = list(COLUMNAS_TABLERO)
    if tipo == "repuesto":
        # «En reparación»: al soltar una tarjeta aquí se crea la ficha de reparación.
        pos = [clave for clave, _ in columnas_def].index("recibido") + 1
        columnas_def.insert(pos, ("en_reparacion", "En taller"))

    columnas = [{"clave": clave, "titulo": titulo, "encargos": []}
                for clave, titulo in columnas_def]
    indice = {col["clave"]: col for col in columnas}
    for enc in encargos:
        if (
            tipo == "repuesto"
            and enc.reparacion_id
            and enc.estado not in ("cancelado", "no_encontrado")
        ):
            clave = "en_reparacion"
        else:
            clave = COLUMNA_DE_ESTADO.get(enc.estado)
        if clave in indice:
            indice[clave]["encargos"].append(enc)

    # Límite de tarjetas por columna para no cargar la vista.
    LIMITE_COLUMNA = 50
    for col in columnas:
        col["total"] = len(col["encargos"])
        col["ocultos"] = max(0, col["total"] - LIMITE_COLUMNA)
        col["encargos"] = col["encargos"][:LIMITE_COLUMNA]

    return render_template(
        "pedidos/tablero.html",
        columnas=columnas,
        tipo=tipo,
        tipos=ENCARGO_TIPOS,
        tipo_etiquetas=ENCARGO_TIPO_ETIQUETAS,
        estado_etiquetas=ENCARGO_ESTADO_ETIQUETAS,
        edad_etiquetas=ENCARGO_EDAD_ETIQUETAS,
        categoria_accesorio_etiquetas=ENCARGO_CATEGORIA_ACCESORIO_ETIQUETAS,
        csrf_token=new_csrf(),
    )


@bp.post("/<int:encargo_id>/mover")
@login_required
def mover(encargo_id: int):
    """Mueve un encargo de columna en el tablero (y avisa si pasa a recibido)."""
    ajax = (
        request.headers.get("X-Requested-With") == "fetch"
        or request.form.get("ajax") == "1"
    )
    volver = url_for("pedidos.tablero")

    def _resp_error(msg, status=400):
        if ajax:
            return jsonify(ok=False, error=msg), status
        flash(msg, "error")
        return redirect(volver)

    if not csrf_ok(request.form.get("csrf_token", "")):
        return _resp_error("La petición ha caducado. Recarga la página e inténtalo de nuevo.")

    enc = db_session.get(Encargo, encargo_id)
    if enc is None:
        abort(404)
    volver = url_for("pedidos.tablero", tipo=enc.tipo)

    columna = (request.form.get("columna") or "").strip()

    # «En reparación» (solo repuestos): crea la ficha de reparación y lleva a ella.
    if columna == "en_reparacion":
        if enc.tipo != "repuesto":
            return _resp_error("Solo los encargos de repuesto pueden pasar a reparación.")
        rep = db_session.get(Reparacion, enc.reparacion_id) if enc.reparacion_id else None
        if rep is None:
            if enc.estado in ("cancelado", "no_encontrado"):
                return _resp_error(
                    f"El encargo {enc.numero} no se puede convertir en reparación en su estado actual."
                )
            rep = _crear_reparacion_desde_encargo(enc)
        destino_url = url_for("reparaciones.ficha", reparacion_id=rep.id)
        if ajax:
            return jsonify(ok=True, redirect=destino_url)
        return redirect(destino_url)

    destino = ESTADO_DE_COLUMNA.get(columna)
    if destino is None:
        return _resp_error("Columna no válida.")

    aviso = None
    debe_avisar = False
    tipo_aviso = None
    resultado_aviso = None
    if destino == "recibido" and enc.estado not in ("recibido", "recibido_diferente", "cobrado"):
        if enc.tipo == "repuesto":
            debe_avisar = True
            tipo_aviso = "repuesto"
        elif enc.tipo == "accesorio":
            debe_avisar = True
            tipo_aviso = "accesorio"
            resultado_aviso = "recibido"
        else:
            aviso = "Dispositivo: no tiene aviso automático, avisa al cliente a mano."
    elif destino == "no_encontrado" and enc.estado != "no_encontrado" and enc.tipo in ("accesorio", "repuesto"):
        debe_avisar = True
        tipo_aviso = "accesorio"
        resultado_aviso = "no_encontrado"

    if debe_avisar and not whatsapp.telefono_de_encargo(enc):
        aviso = "El cliente no tiene teléfono: no se envió el WhatsApp."
        debe_avisar = False

    enc.estado = destino
    enc.updated_at = utcnow()
    db_session.commit()

    if debe_avisar:
        _encolar_aviso(enc.id, tipo_aviso, resultado_aviso)

    if ajax:
        return jsonify(
            ok=True,
            estado=destino,
            etiqueta=ENCARGO_ESTADO_ETIQUETAS.get(destino, destino),
            aviso=aviso,
        )
    if aviso:
        flash(aviso, "warning")
    flash(f"Encargo {enc.numero} movido a «{ENCARGO_ESTADO_ETIQUETAS.get(destino, destino)}».", "success")
    return redirect(url_for("pedidos.tablero"))


@bp.get("/<int:encargo_id>")
@login_required
def ficha(encargo_id: int):
    """Ficha del encargo con el chat de WhatsApp del cliente."""
    enc = db_session.get(Encargo, encargo_id)
    if enc is None:
        abort(404)

    telefono = whatsapp.telefono_de_encargo(enc)
    return render_template(
        "pedidos/ficha.html",
        enc=enc,
        telefono=telefono,
        telefono_norm=archivo.normalizar_telefono(telefono),
        chat_configurado=archivo.configurado(),
        estado_etiquetas=ENCARGO_ESTADO_ETIQUETAS,
        tipo_etiqueta=ENCARGO_TIPO_ETIQUETAS.get(enc.tipo, enc.tipo),
        categoria_etiquetas=ENCARGO_CATEGORIA_ACCESORIO_ETIQUETAS,
        csrf_token=new_csrf(),
    )


@bp.get("/<int:encargo_id>/chat")
@login_required
def chat(encargo_id: int):
    """Proxy autenticado al chat del archivador (JSON para el polling)."""
    enc = db_session.get(Encargo, encargo_id)
    if enc is None:
        return jsonify(ok=False, error="Encargo no encontrado."), 404

    telefono = whatsapp.telefono_de_encargo(enc)
    if not telefono:
        return jsonify(ok=False, error="El encargo no tiene teléfono."), 400
    if not archivo.configurado():
        return jsonify(ok=False, error="El archivador de WhatsApp no está configurado."), 503

    try:
        datos = archivo.chat(
            telefono,
            limite=120,
            sync=(request.args.get("sync") == "1"),
        )
    except archivo.ArchivoError as exc:
        return jsonify(ok=False, error=str(exc)), 502

    return jsonify(datos)


@bp.post("/<int:encargo_id>/chat/enviar")
@login_required
def enviar_chat(encargo_id: int):
    """Envía un mensaje de WhatsApp al cliente del encargo."""
    enc = db_session.get(Encargo, encargo_id)
    if enc is None:
        return jsonify(ok=False, error="Encargo no encontrado."), 404

    if not csrf_ok(request.form.get("csrf_token", "")):
        return jsonify(ok=False, error="La petición ha caducado. Recarga la página."), 400

    texto = (request.form.get("texto") or "").strip()
    if not texto:
        return jsonify(ok=False, error="Escribe un mensaje antes de enviar."), 400
    if len(texto) > 4096:
        return jsonify(ok=False, error="El mensaje es demasiado largo (máximo 4096)."), 400

    telefono = whatsapp.telefono_de_encargo(enc)
    if not telefono:
        return jsonify(ok=False, error="El encargo no tiene teléfono."), 400
    if not archivo.configurado():
        return jsonify(ok=False, error="El archivador de WhatsApp no está configurado."), 503

    app = current_app._get_current_object()

    def _enviar():
        with app.app_context():
            try:
                archivo.enviar(telefono, texto)
            except Exception:  # noqa: BLE001
                log.exception("Error enviando WhatsApp de encargo %s en segundo plano", enc.id)

    threading.Thread(target=_enviar, daemon=True).start()
    return jsonify(ok=True, estado="Enviándose en segundo plano")


@bp.get("/nuevo")
@login_required
def nuevo():
    return render_template("pedidos/nuevo.html", csrf_token=new_csrf())


@bp.route("/nuevo/<tipo>", methods=["GET", "POST"])
@login_required
def nuevo_tipo(tipo: str):
    if tipo not in ENCARGO_TIPOS:
        abort(404)

    if request.method == "GET":
        datos = _datos_vacios(tipo)
        return _render_form(tipo, datos, {})

    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("El formulario ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("pedidos.nuevo_tipo", tipo=tipo))

    datos = _leer_form(tipo)
    errores = _validar(tipo, datos)
    if errores:
        return _render_form(tipo, datos, errores), 422

    cliente = db_session.get(Cliente, int(datos["cliente_id"]))
    if cliente is None:
        flash("El cliente seleccionado no existe.", "error")
        return redirect(url_for("pedidos.nuevo_tipo", tipo=tipo))

    enc = Encargo(
        tipo=tipo,
        estado="pendiente",
        cliente_id=cliente.id,
        telefono=(datos.get("telefono") or "").strip() or None,
        notas=(datos.get("notas") or "").strip() or None,
        created_at=utcnow(),
        updated_at=utcnow(),
    )

    if tipo == "dispositivo":
        enc.movil_actual = (datos.get("movil_actual") or "").strip() or None
        enc.movil_interes = (datos.get("movil_interes") or "").strip() or None
        enc.presupuesto = datos.get("presupuesto_val")
        enc.fecha_deseada = datos.get("fecha_deseada_val")
        edad = (datos.get("edad_rango") or "").strip()
        enc.edad_rango = edad if edad in ENCARGO_EDADES else None
    elif tipo == "repuesto":
        enc.movil_repuesto = (datos.get("movil_repuesto") or "").strip() or None
        enc.repuesto_desc = (datos.get("repuesto_desc") or "").strip() or None
        enc.precio = datos.get("precio_val")
        enc.urgente = bool(datos.get("urgente"))
    else:  # accesorio
        cat = (datos.get("categoria_accesorio") or "").strip()
        enc.categoria_accesorio = cat if cat in ENCARGO_CATEGORIAS_ACCESORIO else None
        enc.accesorio_dispositivo = (datos.get("accesorio_dispositivo") or "").strip() or None

    db_session.add(enc)
    db_session.commit()
    flash(f"Encargo {enc.numero} ({ENCARGO_TIPO_ETIQUETAS.get(tipo, tipo)}) creado.", "success")
    return redirect(url_for("pedidos.tablero", tipo=tipo))


@bp.post("/<int:encargo_id>/accion")
@login_required
def accion(encargo_id: int):
    ajax = request.form.get("ajax") == "1" or request.headers.get("X-Requested-With") == "fetch"
    volver = url_for("pedidos.tablero")

    def _resp_error(msg, status=400):
        if ajax:
            return jsonify(ok=False, error=msg), status
        flash(msg, "error")
        return redirect(volver)

    if not csrf_ok(request.form.get("csrf_token", "")):
        msg = "La petición ha caducado. Recarga la página e inténtalo de nuevo."
        return _resp_error(msg, 400)

    enc = db_session.get(Encargo, encargo_id)
    if enc is None:
        if ajax:
            return jsonify(ok=False, error="Encargo no encontrado."), 404
        abort(404)

    tipo = enc.tipo
    volver = url_for("pedidos.tablero", tipo=tipo)
    # Las fichas mandan su propia URL para volver tras la acción.
    volver_form = (request.form.get("volver") or "").strip()
    if volver_form.startswith("/") and not volver_form.startswith("//"):
        volver = volver_form

    if enc.estado != "pendiente":
        msg = f"El encargo {enc.numero} ya estaba gestionado ({ENCARGO_ESTADO_ETIQUETAS.get(enc.estado, enc.estado)})."
        if ajax:
            return jsonify(ok=False, error=msg, estado=enc.estado, estado_etiqueta=ENCARGO_ESTADO_ETIQUETAS.get(enc.estado, enc.estado)), 409
        flash(msg, "info")
        return redirect(volver)

    accion_req = (request.form.get("accion") or "").strip()
    nuevo_estado = None
    ok_msg = None
    debe_avisar = False
    tipo_aviso = None
    resultado_aviso = None

    # Acciones válidas por tipo
    if tipo == "dispositivo":
        if accion_req != "gestionado":
            return _resp_error("Acción no válida para este encargo.")
        nuevo_estado = "gestionado"
        ok_msg = f"Encargo {enc.numero} marcado como gestionado (sin envío de WhatsApp)."

    elif tipo == "repuesto":
        if accion_req == "avisar":
            if not whatsapp.telefono_de_encargo(enc):
                return _resp_error("El cliente no tiene teléfono: no se puede enviar el WhatsApp.")
            nuevo_estado = "avisado"
            debe_avisar = True
            tipo_aviso = "repuesto"
            ok_msg = f"Encargo {enc.numero} marcado como avisado."
        elif accion_req == "gestionar_sin_avisar":
            nuevo_estado = "gestionado"
            ok_msg = f"Encargo {enc.numero} marcado como gestionado (sin envío de WhatsApp)."
        else:
            return _resp_error("Acción no válida para este encargo.")

    elif tipo == "accesorio":
        mapa = {
            "recibido": "recibido",
            "recibido_diferente": "recibido_diferente",
            "no_encontrado": "no_encontrado",
        }
        if accion_req not in mapa:
            return _resp_error("Acción no válida para este encargo.")
        if not whatsapp.telefono_de_encargo(enc):
            return _resp_error("El cliente no tiene teléfono: no se puede enviar el WhatsApp.")
        nuevo_estado = mapa[accion_req]
        debe_avisar = True
        tipo_aviso = "accesorio"
        resultado_aviso = accion_req
        etiquetas = {
            "recibido": "recibido",
            "recibido_diferente": "recibido (diferente)",
            "no_encontrado": "no encontrado",
        }
        ok_msg = f"Encargo {enc.numero} marcado como {etiquetas[accion_req]}."
    else:
        return _resp_error("Tipo de encargo no válido.")

    enc.estado = nuevo_estado
    enc.updated_at = utcnow()
    db_session.commit()

    if debe_avisar:
        _encolar_aviso(enc.id, tipo_aviso, resultado_aviso)

    if ajax:
        return jsonify(
            ok=True,
            numero=enc.numero,
            estado=enc.estado,
            estado_etiqueta=ENCARGO_ESTADO_ETIQUETAS.get(enc.estado, enc.estado),
            mensaje=ok_msg,
        )

    flash(ok_msg, "success")
    return redirect(volver)


@bp.post("/<int:encargo_id>/eliminar")
@login_required
def eliminar(encargo_id: int):
    """Elimina un encargo."""
    ajax = (
        request.headers.get("X-Requested-With") == "fetch"
        or request.form.get("ajax") == "1"
    )
    volver = url_for("pedidos.tablero")

    if not csrf_ok(request.form.get("csrf_token", "")):
        msg = "La petición ha caducado. Recarga la página e inténtalo de nuevo."
        if ajax:
            return jsonify(ok=False, error=msg), 400
        flash(msg, "error")
        return redirect(volver)

    enc = db_session.get(Encargo, encargo_id)
    if enc is None:
        if ajax:
            return jsonify(ok=False, error="Encargo no encontrado."), 404
        abort(404)

    volver = url_for("pedidos.tablero", tipo=enc.tipo)
    numero = enc.numero
    db_session.delete(enc)
    db_session.commit()

    if ajax:
        return jsonify(ok=True, numero=numero)
    flash(f"Encargo {numero} eliminado.", "success")
    return redirect(volver)


@bp.post("/<int:encargo_id>/convertir-reparacion")
@login_required
def convertir_reparacion(encargo_id: int):
    """Crea una reparación a partir del encargo y la vincula."""
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("La petición ha caducado. Recarga la página e inténtalo de nuevo.", "error")
        return redirect(url_for("pedidos.tablero"))

    enc = db_session.get(Encargo, encargo_id)
    if enc is None:
        abort(404)

    volver = url_for("pedidos.tablero", tipo=enc.tipo)

    # Si ya tiene reparación vinculada, ir a ella
    if enc.reparacion_id:
        rep_existente = db_session.get(Reparacion, enc.reparacion_id)
        if rep_existente is not None:
            return redirect(url_for("reparaciones.ficha", reparacion_id=rep_existente.id))

    if enc.estado in ("cancelado", "no_encontrado"):
        flash(f"El encargo {enc.numero} no se puede convertir en reparación en su estado actual.", "error")
        return redirect(volver)

    rep = _crear_reparacion_desde_encargo(enc)

    flash(f"Encargo {enc.numero} convertido en reparación {rep.numero}.", "success")
    return redirect(url_for("reparaciones.ficha", reparacion_id=rep.id))


def _crear_reparacion_desde_encargo(enc: Encargo) -> Reparacion:
    """Crea una reparación con los datos del encargo, la vincula y la guarda."""
    if enc.tipo == "dispositivo":
        nombre_disp = enc.movil_interes or enc.movil_actual or "Dispositivo"
        descripcion = enc.notas or ""
        if enc.movil_actual and enc.movil_interes:
            descripcion = (descripcion + "\n" if descripcion else "") + f"Equipo actual: {enc.movil_actual}. Interesado en: {enc.movil_interes}."
        falla = enc.movil_actual and f"Equipo actual: {enc.movil_actual}" or None
        precio = enc.presupuesto
    elif enc.tipo == "repuesto":
        nombre_disp = enc.movil_repuesto or "Dispositivo"
        descripcion = enc.repuesto_desc or enc.notas or ""
        falla = enc.repuesto_desc or None
        precio = enc.precio
    else:  # accesorio
        cat = ENCARGO_CATEGORIA_ACCESORIO_ETIQUETAS.get(enc.categoria_accesorio, enc.categoria_accesorio or "Accesorio")
        nombre_disp = cat
        descripcion = enc.notas or f"Encargo accesorio: {cat}"
        falla = None
        precio = None

    rep = Reparacion(
        cliente_id=enc.cliente_id,
        descripcion=(descripcion or None),
        precio=precio,
        estado="nuevo",
        agente_nombre=session.get("agente_nombre") or None,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db_session.add(rep)
    db_session.flush()

    rep.dispositivo = Dispositivo(
        reparacion_id=rep.id,
        nombre=(nombre_disp or "Dispositivo")[:120],
        marca=None,
        imei=None,
        color=None,
        falla=falla[:255] if falla else None,
        estado_estetico=None,
    )

    enc.reparacion_id = rep.id
    if enc.estado == "pendiente":
        enc.estado = "gestionado"
    enc.updated_at = utcnow()
    db_session.commit()
    return rep


def _datos_vacios(tipo: str) -> dict:
    return {
        "cliente_id": "",
        "telefono": "",
        "notas": "",
        "movil_actual": "",
        "movil_interes": "",
        "presupuesto": "",
        "fecha_deseada": "",
        "edad_rango": "",
        "movil_repuesto": "",
        "repuesto_desc": "",
        "precio": "",
        "urgente": False,
        "categoria_accesorio": "",
        "accesorio_dispositivo": "",
    }


def _leer_form(tipo: str) -> dict:
    datos = _datos_vacios(tipo)
    datos["cliente_id"] = (request.form.get("cliente_id") or "").strip()
    datos["telefono"] = (request.form.get("telefono") or "").strip()
    datos["notas"] = (request.form.get("notas") or "").strip()

    if tipo == "dispositivo":
        datos["movil_actual"] = (request.form.get("movil_actual") or "").strip()
        datos["movil_interes"] = (request.form.get("movil_interes") or "").strip()
        datos["presupuesto"] = (request.form.get("presupuesto") or "").strip()
        datos["fecha_deseada"] = (request.form.get("fecha_deseada") or "").strip()
        datos["edad_rango"] = (request.form.get("edad_rango") or "").strip()
        try:
            datos["presupuesto_val"] = _parse_decimal(datos["presupuesto"])
            datos["presupuesto_error"] = None
        except ValueError as exc:
            datos["presupuesto_val"] = None
            datos["presupuesto_error"] = str(exc)
        try:
            datos["fecha_deseada_val"] = _parse_fecha(datos["fecha_deseada"])
            datos["fecha_deseada_error"] = None
        except ValueError as exc:
            datos["fecha_deseada_val"] = None
            datos["fecha_deseada_error"] = str(exc)
    elif tipo == "repuesto":
        datos["movil_repuesto"] = (request.form.get("movil_repuesto") or "").strip()
        datos["repuesto_desc"] = (request.form.get("repuesto_desc") or "").strip()
        datos["precio"] = (request.form.get("precio") or "").strip()
        datos["urgente"] = request.form.get("urgente") == "1"
        try:
            datos["precio_val"] = _parse_decimal(datos["precio"])
            datos["precio_error"] = None
        except ValueError as exc:
            datos["precio_val"] = None
            datos["precio_error"] = str(exc)
    else:  # accesorio
        datos["categoria_accesorio"] = (request.form.get("categoria_accesorio") or "").strip()
        datos["accesorio_dispositivo"] = (request.form.get("accesorio_dispositivo") or "").strip()

    return datos


def _validar(tipo: str, datos: dict) -> dict:
    errores = {}
    if not datos.get("cliente_id"):
        errores["cliente_id"] = "Selecciona un cliente."
    elif not (datos.get("cliente_id") or "").isdigit():
        errores["cliente_id"] = "Cliente no válido."

    if tipo == "dispositivo":
        if datos.get("presupuesto_error"):
            errores["presupuesto"] = "El presupuesto " + datos["presupuesto_error"] + "."
        if datos.get("fecha_deseada_error"):
            errores["fecha_deseada"] = "La fecha indicada no es válida."
        edad = (datos.get("edad_rango") or "").strip()
        if edad and edad not in ENCARGO_EDADES:
            errores["edad_rango"] = "Selecciona un rango de edad válido."
    elif tipo == "repuesto":
        if datos.get("precio_error"):
            errores["precio"] = "El precio " + datos["precio_error"] + "."
    elif tipo == "accesorio":
        cat = (datos.get("categoria_accesorio") or "").strip()
        if cat and cat not in ENCARGO_CATEGORIAS_ACCESORIO:
            errores["categoria_accesorio"] = "Selecciona una categoría válida."
    return errores


def _render_form(tipo: str, datos: dict, errores: dict):
    return render_template(
        "pedidos/formulario.html",
        tipo=tipo,
        tipo_etiqueta=ENCARGO_TIPO_ETIQUETAS.get(tipo, tipo),
        tipos=ENCARGO_TIPOS,
        tipo_etiquetas=ENCARGO_TIPO_ETIQUETAS,
        datos=datos,
        errores=errores,
        clientes=_clientes(),
        edades=ENCARGO_EDADES,
        edad_etiquetas=ENCARGO_EDAD_ETIQUETAS,
        categorias_accesorio=ENCARGO_CATEGORIAS_ACCESORIO,
        categoria_accesorio_etiquetas=ENCARGO_CATEGORIA_ACCESORIO_ETIQUETAS,
        csrf_token=new_csrf(),
    )
