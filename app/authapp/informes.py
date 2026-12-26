"""Módulo Informes y gestión: dashboard y reportes básicos."""
import csv
import io
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from flask import Blueprint, Response, flash, redirect, render_template, request, url_for
from sqlalchemy import func, select

def _aware(dt):
    """Normaliza datetime a UTC aware para comparaciones seguras."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)

from . import ajustes
from .db import db_session
from .decorators import login_required
from .session import csrf_ok, new_csrf
from .models import (
    Caja,
    Cliente,
    Encargo,
    LineaTicket,
    MetodoPago,
    PagoTicket,
    Producto,
    Reparacion,
    REPARACION_ESTADO_ETIQUETAS,
    Tecnico,
    Ticket,
    utcnow,
)

bp = Blueprint("informes", __name__, url_prefix="/informes")


def _parse_fecha(val, default=None):
    val = (val or "").strip()
    if not val:
        return default
    try:
        d = datetime.strptime(val, "%Y-%m-%d").date()
        return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    except Exception:
        return default


@bp.get("/")
@login_required
def dashboard():
    hoy = utcnow().date()
    desde_def = datetime(hoy.year, hoy.month, 1, tzinfo=timezone.utc)
    hasta_def = datetime(hoy.year, hoy.month, hoy.day, 23, 59, 59, tzinfo=timezone.utc)
    desde = _parse_fecha(request.args.get("desde"), desde_def)
    hasta_raw = _parse_fecha(request.args.get("hasta"), datetime(hoy.year, hoy.month, hoy.day, tzinfo=timezone.utc))
    # incluir día completo
    hasta = datetime(hasta_raw.year, hasta_raw.month, hasta_raw.day, 23, 59, 59, tzinfo=timezone.utc)

    # --- Ventas / tickets ---
    tickets_cobrados = db_session.scalars(
        select(Ticket).where(
            Ticket.estado == "cobrado",
            Ticket.cobrado_at >= desde,
            Ticket.cobrado_at <= hasta,
        ).order_by(Ticket.cobrado_at.desc())
    ).all()

    ventas_total = sum((t.total or Decimal("0")) for t in tickets_cobrados)
    n_ventas = sum(1 for t in tickets_cobrados if t.tipo != "devolucion")
    n_devoluciones = sum(1 for t in tickets_cobrados if t.tipo == "devolucion")
    devol_total = sum((t.total or Decimal("0")) for t in tickets_cobrados if t.tipo == "devolucion")
    ticket_medio = (ventas_total / n_ventas) if n_ventas else Decimal("0")

    # Ventas por método (usa pagos_ticket si existe, si no metodo_pago del ticket)
    por_metodo = {}
    for t in tickets_cobrados:
        if t.pagos:
            for p in t.pagos:
                nombre = p.metodo_pago.nombre if p.metodo_pago else "—"
                por_metodo.setdefault(nombre, Decimal("0"))
                por_metodo[nombre] += (p.importe or Decimal("0"))
        else:
            nombre = t.metodo_pago.nombre if t.metodo_pago else "—"
            por_metodo.setdefault(nombre, Decimal("0"))
            por_metodo[nombre] += (t.total or Decimal("0"))
    ventas_por_metodo = sorted(por_metodo.items(), key=lambda x: -abs(x[1]))

    # --- Reparaciones ---
    reps = db_session.scalars(select(Reparacion)).all()
    reps_por_estado = {}
    for r in reps:
        et = REPARACION_ESTADO_ETIQUETAS.get(r.estado, r.estado)
        reps_por_estado[et] = reps_por_estado.get(et, 0) + 1
    reps_por_estado = sorted(reps_por_estado.items(), key=lambda x: -x[1])

    reps_periodo = [r for r in reps if _aware(r.created_at) and desde <= _aware(r.created_at) <= hasta]
    reps_entregadas_periodo = [r for r in reps if r.estado == "entregado" and _aware(r.updated_at) and desde <= _aware(r.updated_at) <= hasta]
    ingresos_reparaciones = sum((r.precio or Decimal("0")) for r in reps_entregadas_periodo)

    # Por técnico
    por_tecnico = {}
    for r in reps_periodo:
        nombre = r.tecnico.nombre if r.tecnico else "Sin técnico"
        por_tecnico.setdefault(nombre, 0)
        por_tecnico[nombre] += 1
    reps_por_tecnico = sorted(por_tecnico.items(), key=lambda x: -x[1])

    # --- Encargos ---
    encargos = db_session.scalars(select(Encargo)).all()
    encargos_pendientes = [e for e in encargos if e.estado == "pendiente"]
    encargos_cobrados = [e for e in encargos if e.estado == "cobrado"]
    encargos_por_estado = {}
    for e in encargos:
        encargos_por_estado[e.estado] = encargos_por_estado.get(e.estado, 0) + 1
    encargos_por_estado = sorted(encargos_por_estado.items(), key=lambda x: -x[1])

    # --- Productos top vendidos ---
    top_lineas = db_session.execute(
        select(
            LineaTicket.descripcion,
            func.coalesce(func.sum(LineaTicket.cantidad), 0),
            func.coalesce(func.sum(LineaTicket.total), 0),
        )
        .join(Ticket, LineaTicket.ticket_id == Ticket.id)
        .where(
            Ticket.estado == "cobrado",
            Ticket.tipo != "devolucion",
            Ticket.cobrado_at >= desde,
            Ticket.cobrado_at <= hasta,
        )
        .group_by(LineaTicket.descripcion)
        .order_by(func.sum(LineaTicket.total).desc())
        .limit(10)
    ).all()
    top_productos = [(d, c, t) for d, c, t in top_lineas]

    # --- Cajas cerradas en periodo ---
    cajas = db_session.scalars(
        select(Caja).where(Caja.abierta.is_(False), Caja.cerrada_at >= desde, Caja.cerrada_at <= hasta)
        .order_by(Caja.cerrada_at.desc())
    ).all()

    total_clientes = db_session.scalar(select(func.count(Cliente.id))) or 0

    # Rectificativas periodo
    rectificativas = [t for t in tickets_cobrados if t.rectifica_ticket_id or (t.tipo == "devolucion" and t.ticket_original_id)]
    total_rectificado = sum((t.total or Decimal("0")) for t in rectificativas)

    return render_template(
        "informes/dashboard.html",
        desde=desde.strftime("%Y-%m-%d"),
        hasta=hasta.strftime("%Y-%m-%d"),
        ventas_total=ventas_total,
        n_ventas=n_ventas,
        n_devoluciones=n_devoluciones,
        devol_total=devol_total,
        ticket_medio=ticket_medio,
        ventas_por_metodo=ventas_por_metodo,
        reps_por_estado=reps_por_estado,
        n_reps_periodo=len(reps_periodo),
        n_reps_entregadas=len(reps_entregadas_periodo),
        ingresos_reparaciones=ingresos_reparaciones,
        reps_por_tecnico=reps_por_tecnico,
        encargos_pendientes=len(encargos_pendientes),
        encargos_cobrados=len(encargos_cobrados),
        encargos_por_estado=encargos_por_estado,
        top_productos=top_productos,
        cajas=cajas,
        total_clientes=total_clientes,
        rectificativas=rectificativas,
        total_rectificado=total_rectificado,
        ajustes=ajustes.get_all(),
        csrf_token=new_csrf(),
    )


@bp.post("/ajustes/facturas")
@login_required
def guardar_ajustes_facturas():
    if not csrf_ok(request.form.get("csrf_token", "")):
        flash("La sesión ha caducado. Recarga la página.", "error")
        return redirect(url_for("informes.dashboard"))
    for clave in ("factura_serie", "rectificativa_serie", "factura_formato", "rectificativa_formato"):
        val = (request.form.get(clave) or "").strip()
        if val:
            ajustes.set_ajuste(clave, val)
    db_session.commit()
    flash("Ajustes de facturación guardados.", "success")
    return redirect(url_for("informes.dashboard"))


def _tickets_factura(desde, hasta):
    return db_session.scalars(
        select(Ticket)
        .where(Ticket.estado == "cobrado", Ticket.cobrado_at >= desde, Ticket.cobrado_at <= hasta)
        .order_by(Ticket.cobrado_at.asc(), Ticket.id.asc())
    ).all()


def _factura_row(t):
    from .pos import _factura_numero, _es_rectificativa, _ticket_rectificado
    rect = _es_rectificativa(t)
    orig = _ticket_rectificado(t) if rect else None
    return {
        "numero": _factura_numero(t),
        "fecha": (t.cobrado_at or t.created_at).strftime("%d/%m/%Y %H:%M") if (t.cobrado_at or t.created_at) else "",
        "tipo": "RECTIFICATIVA" if rect else "FACTURA",
        "ticket": t.numero,
        "cliente": t.cliente.nombre if t.cliente else "",
        "cliente_nif": t.cliente.dni if t.cliente and t.cliente.dni else "",
        "base": f"{(t.total - t.impuesto_total):.2f}",
        "iva": f"{(t.impuesto_total or 0):.2f}",
        "total": f"{(t.total or 0):.2f}",
        "metodo": t.metodo_pago.nombre if t.metodo_pago else "",
        "rectifica_a": _factura_numero(orig) if orig else "",
        "fecha_rectificada": (orig.cobrado_at or orig.created_at).strftime("%d/%m/%Y") if orig and (orig.cobrado_at or orig.created_at) else "",
        "tipo_rectificativa": t.tipo_rectificativa or ("I" if rect else ""),
        "causa_rectificativa": t.causa_rectificativa or t.motivo_rectificativa or "",
        "estado": t.estado,
    }


def _periodo():
    hoy = utcnow().date()
    desde_def = datetime(hoy.year, hoy.month, 1, tzinfo=timezone.utc)
    desde = _parse_fecha(request.args.get("desde"), desde_def)
    hasta_raw = _parse_fecha(request.args.get("hasta"), datetime(hoy.year, hoy.month, hoy.day, tzinfo=timezone.utc))
    hasta = datetime(hasta_raw.year, hasta_raw.month, hasta_raw.day, 23, 59, 59, tzinfo=timezone.utc)
    return desde, hasta


@bp.get("/export/facturas.csv")
@login_required
def export_facturas_csv():
    desde, hasta = _periodo()
    rows = [_factura_row(t) for t in _tickets_factura(desde, hasta)]
    out = io.StringIO()
    cols = ["numero","fecha","tipo","ticket","cliente","cliente_nif","base","iva","total","metodo","rectifica_a","fecha_rectificada","tipo_rectificativa","causa_rectificativa","estado"]
    w = csv.DictWriter(out, fieldnames=cols)
    w.writeheader()
    for r in rows: w.writerow(r)
    return Response(out.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="facturas-{desde.date()}-{hasta.date()}.csv"'})


@bp.get("/export/facturas.xlsx")
@login_required
def export_facturas_xlsx():
    from openpyxl import Workbook
    desde, hasta = _periodo()
    rows = [_factura_row(t) for t in _tickets_factura(desde, hasta)]
    wb = Workbook()
    ws = wb.active
    ws.title = "Facturas"
    cols = ["numero","fecha","tipo","ticket","cliente","cliente_nif","base","iva","total","metodo","rectifica_a","fecha_rectificada","tipo_rectificativa","causa_rectificativa","estado"]
    ws.append(cols)
    for r in rows:
        ws.append([r[c] for c in cols])
    bio = io.BytesIO()
    wb.save(bio)
    bio.seek(0)
    return Response(bio.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="facturas-{desde.date()}-{hasta.date()}.xlsx"'})


@bp.get("/export/facturas.pdf")
@login_required
def export_facturas_pdf():
    from fpdf import FPDF
    desde, hasta = _periodo()
    rows = [_factura_row(t) for t in _tickets_factura(desde, hasta)]
    pdf = FPDF(orientation="L", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=10)
    pdf.set_margins(10,10,10)
    pdf.add_page()
    pdf.set_font("Helvetica","B",14)
    pdf.cell(0,8,f"Libro de facturas {desde.date()} a {hasta.date()}",ln=1)
    pdf.set_font("Helvetica","",8)
    cols = [("numero",28),("fecha",28),("tipo",22),("cliente",45),("nif",22),("base",18),("iva",16),("total",18),("rectifica_a",28),("causa",40)]
    for k,w in cols: pdf.cell(w,6,k,1,0,"L")
    pdf.ln()
    for r in rows:
        vals=[r["numero"],r["fecha"],r["tipo"],r["cliente"][:24],r["cliente_nif"],r["base"],r["iva"],r["total"],r["rectifica_a"],(r["causa_rectificativa"] or "")[:22]]
        for (k,w),v in zip(cols,vals): pdf.cell(w,6,str(v),1,0,"L")
        pdf.ln()
    return Response(bytes(pdf.output()), mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="facturas-{desde.date()}-{hasta.date()}.pdf"'})
