"""Aplicación Flask de demostración: login con base de datos y cookies de 7 días."""

import logging

from flask import Flask
from sqlalchemy import func, select

from decimal import Decimal

from .config import Config
from .empresa import empresa_actual
from .crm import bp as crm_bp
from .db import db_session, init_db
from . import filters
from . import historial  # noqa: F401  (registra el historial de reparaciones)
from . import permissions
from .antivirus import bp as antivirus_bp
from .impuestos import bp as impuestos_bp
from .informes import bp as informes_bp
from .models import (
    Impuesto, Producto, RASTREO_CANTIDAD, TIPO_BIEN, TIPO_SERVICIO, User, utcnow,
    Rol, RolPermiso, PERMISO_RECURSOS_KEYS,
)
from .opciones_reparacion import instalar as instalar_opciones_reparacion
from .pedidos import bp as pedidos_bp
from .pos import bp as pos_bp
from .precios import bp as precios_bp
from .productos import bp as productos_bp
from .reparaciones import bp as reparaciones_bp
from .routes import bp as main_bp
from .security import SlidingWindowRateLimiter, hash_password
from .stock import bp as stock_bp
from .api_precios import bp as api_precios_bp
from .api_encargos import bp as api_encargos_bp
from .variantes import bp as variantes_bp
from .usuarios import bp as usuarios_bp

__all__ = ["create_app"]


def _static_version(app: Flask) -> str:
    """Marca de tiempo de los estáticos (para cache-busting de CSS/JS)."""
    from pathlib import Path

    carpeta = Path(app.static_folder or "")
    marcas = []
    for nombre in ("style.css", "pos.js", "precios.js", "orden.css"):
        try:
            marcas.append(int((carpeta / nombre).stat().st_mtime))
        except OSError:
            continue
    return str(max(marcas)) if marcas else "0"


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)

    # Versionado de estáticos: si cambia style.css o pos.js, la URL cambia y
    # el navegador deja de servir la copia vieja (si no, el CSS nuevo no se
    # ve aunque se reconstruya el contenedor).
    app.jinja_env.globals["static_v"] = _static_version(app)

    _setup_logging()

    # La cookie propia de Flask solo transporta mensajes flash: misma política que la de sesión.
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = app.config["COOKIE_SECURE"]

    init_db(app.config["SQLALCHEMY_DATABASE_URI"])

    app.extensions["login_limiter"] = SlidingWindowRateLimiter(
        max_events=app.config["LOGIN_RATE_LIMIT"],
        window_seconds=app.config["LOGIN_RATE_WINDOW"],
    )

    filters.install(app)
    instalar_opciones_reparacion(app)

    _register_hooks(app)
    _register_pos_context(app)
    _register_empresa_context(app)
    _register_permissions(app)
    app.register_blueprint(main_bp)
    app.register_blueprint(crm_bp)
    app.register_blueprint(productos_bp)
    app.register_blueprint(impuestos_bp)
    app.register_blueprint(variantes_bp)
    app.register_blueprint(pos_bp)
    app.register_blueprint(pedidos_bp)
    app.register_blueprint(precios_bp)
    app.register_blueprint(reparaciones_bp)
    app.register_blueprint(antivirus_bp)
    app.register_blueprint(informes_bp)
    app.register_blueprint(stock_bp)
    app.register_blueprint(usuarios_bp)
    app.register_blueprint(api_precios_bp)
    app.register_blueprint(api_encargos_bp)
    _seed_admin(app)
    _seed_roles(app)
    _seed_impuestos(app)
    _seed_metodos_pago(app)
    _seed_productos_reparacion(app)
    _seed_agentes(app)
    _seed_soluciones(app)

    app.logger.info(
        "LIBRE-ERP listo en http://0.0.0.0:8000 — usuario=%s, caducidad de sesión=%d días",
        app.config["ADMIN_USER"],
        app.config["SESSION_TTL_DAYS"],
    )
    return app


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )


def _register_hooks(app: Flask) -> None:
    @app.teardown_appcontext
    def _close_db_session(_exception=None):
        db_session.remove()

    @app.after_request
    def _security_headers(response):
        if request_is_public_asset():
            return response
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response


def request_is_public_asset() -> bool:
    from flask import request

    return request.path.startswith("/static/") or request.path == "/healthz"


def _register_pos_context(app: Flask) -> None:
    """Expone la caja abierta y el cajero identificado en todas las plantillas."""

    @app.context_processor
    def _pos_contexto():
        # Import perezoso: evita un import circular al arrancar.
        from .pos import caja_abierta, cajero_actual

        try:
            return {"pos_caja": caja_abierta(), "pos_cajero": cajero_actual()}
        except Exception:  # noqa: BLE001 - nunca romper el resto de páginas
            return {"pos_caja": None, "pos_cajero": None}


def _register_empresa_context(app: Flask) -> None:
    """Expone los datos configurables de la empresa en todas las plantillas."""

    @app.context_processor
    def _empresa_contexto():
        return {"empresa": empresa_actual(app.config)}


def _seed_roles(app: Flask) -> None:
    """Crea roles por defecto y asigna rol admin al usuario ADMIN_USER."""
    db = db_session()
    try:
        # Asegurar rol Administrador
        admin_rol = db.scalar(select(Rol).where(Rol.nombre == "Administrador"))
        if admin_rol is None:
            admin_rol = Rol(nombre="Administrador", descripcion="Acceso total al sistema", es_admin=True, created_at=utcnow())
            db.add(admin_rol)
            db.flush()
        else:
            admin_rol.es_admin = True

        # Permisos explícitos para admin (bypass por es_admin, pero los guardamos completos)
        existing = {p.recurso for p in admin_rol.permisos}
        for rec in PERMISO_RECURSOS_KEYS:
            if rec not in existing:
                db.add(RolPermiso(rol_id=admin_rol.id, recurso=rec, puede_leer=True, puede_escribir=True))
        for p in admin_rol.permisos:
            p.puede_leer = True
            p.puede_escribir = True

        # Rol Empleado por defecto
        emp_rol = db.scalar(select(Rol).where(Rol.nombre == "Empleado"))
        if emp_rol is None:
            emp_rol = Rol(nombre="Empleado", descripcion="Acceso operativo estándar", es_admin=False, created_at=utcnow())
            db.add(emp_rol)
            db.flush()
        existing_emp = {p.recurso for p in emp_rol.permisos}
        for rec in PERMISO_RECURSOS_KEYS:
            if rec not in existing_emp:
                # por defecto: leer/escribir todo excepto usuarios
                can_write = rec != "usuarios"
                db.add(RolPermiso(rol_id=emp_rol.id, recurso=rec, puede_leer=True, puede_escribir=can_write))

        # Asignar admin al usuario ADMIN_USER si no tiene rol
        admin_user = db.scalar(select(User).where(User.username == app.config["ADMIN_USER"]))
        if admin_user is not None and admin_user.rol_id is None:
            admin_user.rol_id = admin_rol.id

        # Usuarios existentes sin rol -> Empleado (no al admin env)
        sin_rol = db.scalars(select(User).where(User.rol_id.is_(None))).all()
        for u in sin_rol:
            if u.username == app.config["ADMIN_USER"]:
                u.rol_id = admin_rol.id
            else:
                u.rol_id = emp_rol.id

        db.commit()
    finally:
        db_session.remove()


def _register_permissions(app: Flask) -> None:
    @app.before_request
    def _enforce_permissions():
        return permissions.enforce_blueprint_permissions()

    @app.context_processor
    def _permissions_context():
        try:
            user = permissions.get_current_user()
        except Exception:  # noqa: BLE001
            user = None
        return {
            "current_user": user,
            "can": lambda recurso, accion="leer": permissions.can(user, recurso, accion),
        }


def _seed_impuestos(app: Flask) -> None:
    """Si la tabla de impuestos está vacía, crea los habituales de España.

    Solo puebla la tabla al principio: a partir de ahí se gestiona desde
    /impuestos/ y nunca se toca lo que ya hay.
    """
    try:
        if db_session.scalar(select(func.count()).select_from(Impuesto)):
            return
        for nombre, porcentaje, normativa in (
            ("IVA general", 21, "General"),
            ("IVA reducido", 10, "General"),
            ("IVA superreducido", 4, "General"),
            ("REBU", 10, "REBU"),
            ("Exento", 0, "Exento"),
        ):
            db_session.add(
                Impuesto(nombre=nombre, porcentaje=porcentaje, normativa=normativa,
                         activo=True, created_at=utcnow())
            )
        db_session.commit()
        app.logger.info("Creados los impuestos por defecto (IVA 21/10/4, REBU, Exento).")
    finally:
        db_session.remove()


def _seed_metodos_pago(app: Flask) -> None:
    """Si la tabla de métodos de pago está vacía, crea Efectivo y Tarjeta.

    Solo puebla la tabla al principio: después se gestiona desde /pos/metodos.
    """
    from .models import MetodoPago

    try:
        if db_session.scalar(select(func.count()).select_from(MetodoPago)):
            return
        db_session.add(MetodoPago(nombre="Efectivo", es_efectivo=True, activo=True,
                                  created_at=utcnow()))
        db_session.add(MetodoPago(nombre="Tarjeta", es_efectivo=False, activo=True,
                                  created_at=utcnow()))
        db_session.commit()
        app.logger.info("Creados los métodos de pago por defecto (Efectivo, Tarjeta).")
    finally:
        db_session.remove()


def _seed_productos_reparacion(app: Flask) -> None:
    """Crea los productos usados por el cobro automático de reparaciones.

    - "Servei tecnic de reparacio" (servicio, IVA 21): su precio en ticket se
      toma del precio de la reparación.
    - "hydrogel" (bien, IVA 21, 19,95 €): como extra en reparación se cobra a
      9,95 € aplicando descuento en la línea.
    Solo se crean si no existen (idempotente).
    """
    try:
        iva21 = db_session.scalar(
            select(Impuesto).where(Impuesto.porcentaje == Decimal("21.00"))
        ) or db_session.scalar(select(Impuesto).where(Impuesto.nombre == "IVA general"))
        if iva21 is None:
            return

        creados = []
        if db_session.scalar(select(Producto).where(Producto.nombre == "Servei tecnic de reparacio")) is None:
            db_session.add(
                Producto(
                    nombre="Servei tecnic de reparacio",
                    tipo=TIPO_SERVICIO,
                    disponible_pos=True,
                    precio=Decimal("0.00"),
                    impuesto_id=iva21.id,
                    descripcion_ticket="Servicio técnico de reparación",
                    rastreo=RASTREO_CANTIDAD,
                    stock=Decimal("999999"),
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
            )
            creados.append("Servei tecnic de reparacio")

        if db_session.scalar(select(Producto).where(Producto.nombre == "hydrogel")) is None:
            db_session.add(
                Producto(
                    nombre="hydrogel",
                    tipo=TIPO_BIEN,
                    disponible_pos=True,
                    precio=Decimal("19.95"),
                    impuesto_id=iva21.id,
                    descripcion_ticket="Hydrogel",
                    rastreo=RASTREO_CANTIDAD,
                    stock=Decimal("999999"),
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
            )
            creados.append("hydrogel")

        if creados:
            db_session.commit()
            app.logger.info("Creados productos de reparación: %s", ", ".join(creados))
    finally:
        db_session.remove()


def _seed_soluciones(app: Flask) -> None:
    """Rellena el catálogo de soluciones con las escritas en fichas antiguas.

    Solo actúa la primera vez (catálogo vacío). Después se gestiona desde la
    ficha: elegir una existente o crear una nueva al guardar.
    """
    from .models import Reparacion, Solucion

    try:
        if db_session.scalar(select(func.count()).select_from(Solucion)):
            return
        historicas = db_session.scalars(
            select(Reparacion.solucion).where(Reparacion.solucion.is_not(None)).distinct()
        ).all()
        vistas: set[str] = set()
        creadas = 0
        for bruto in historicas:
            nombre = " ".join((bruto or "").split())[:120]
            if not nombre or nombre.lower() in vistas:
                continue
            vistas.add(nombre.lower())
            db_session.add(Solucion(nombre=nombre, activo=True, created_at=utcnow()))
            creadas += 1
        if creadas:
            db_session.commit()
            app.logger.info("Creadas %d soluciones desde el histórico.", creadas)
    finally:
        db_session.remove()


def _seed_agentes(app: Flask) -> None:
    """Si no hay agentes, crea el del equipo para que el módulo no quede cerrado."""
    from .models import Agente

    try:
        if db_session.scalar(select(func.count()).select_from(Agente)):
            return
        marca = empresa_actual(app.config)["marca"]
        nombre_agente = f"Equip {marca}"
        db_session.add(
            Agente(
                nombre=nombre_agente,
                activo=True,
                created_at=utcnow(),
                updated_at=utcnow(),
            )
        )
        db_session.commit()
        app.logger.info("Creado el agente por defecto (%s).", nombre_agente)
    finally:
        db_session.remove()


def _seed_admin(app: Flask) -> None:
    """Crea (o resincroniza) el usuario indicado por ADMIN_USER/ADMIN_PASSWORD.
    La contraseña del .env es la fuente de verdad: se vuelve a hashear en cada
    arranque, de modo que cambiarla y reiniciar es suficiente.
    """
    db = db_session()
    try:
        username = app.config["ADMIN_USER"]
        password = app.config["ADMIN_PASSWORD"]
        password_hash = hash_password(password)

        user = db.scalar(select(User).where(User.username == username))
        if user is None:
            db.add(User(username=username, password_hash=password_hash))
            app.logger.info("Creado el usuario administrador %r.", username)
        else:
            user.password_hash = password_hash
            user.is_active = True
            app.logger.info("Contraseña de %r sincronizada desde el entorno.", username)
        db.commit()
    finally:
        db_session.remove()
