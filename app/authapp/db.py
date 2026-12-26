"""Conexión y sesión de SQLAlchemy."""

import time

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, scoped_session, sessionmaker


class Base(DeclarativeBase):
    """Base declarativa de todos los modelos."""


engine = None
db_session = scoped_session(sessionmaker(autoflush=False, expire_on_commit=False))


def init_db(url: str, retries: int = 30, delay: float = 2.0) -> None:
    """Abre la conexión con la BD (reintentando si aún no está lista) y crea las tablas."""
    global engine

    engine = create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)

    last_error: Exception | None = None
    for _ in range(retries):
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            break
        except Exception as exc:  # noqa: BLE001 - la BD puede estar arrancando
            last_error = exc
            time.sleep(delay)
    else:
        raise RuntimeError(f"No se pudo conectar a la base de datos: {last_error}")

    # Dos workers podrían crear las tablas a la vez: se reintenta por si acaso.
    for attempt in range(5):
        try:
            Base.metadata.create_all(engine, checkfirst=True)
            break
        except Exception:  # noqa: BLE001
            if attempt == 4:
                raise
            time.sleep(1.0)

    # Parches de esquema idempotentes para columnas añadidas tras create_all.
    # (create_all no altera tablas existentes.)
    for stmt in (
        "ALTER TABLE reparaciones ADD COLUMN ticket_id INT NULL",
        "ALTER TABLE reparaciones ADD INDEX ix_reparaciones_ticket_id (ticket_id)",
        "ALTER TABLE productos ADD COLUMN disponible_antivirus TINYINT(1) NOT NULL DEFAULT 0",
        "ALTER TABLE antivirus ADD COLUMN modelo_movil VARCHAR(120) NOT NULL DEFAULT ''",
        "ALTER TABLE antivirus ADD COLUMN imei_movil VARCHAR(40) NULL",
        # Aceptación de presupuesto en reparaciones
        "ALTER TABLE reparaciones ADD COLUMN presupuesto_token VARCHAR(64) NULL",
        "ALTER TABLE reparaciones ADD COLUMN presupuesto_estado VARCHAR(20) NULL",
        "ALTER TABLE reparaciones ADD COLUMN presupuesto_dni VARCHAR(20) NULL",
        "ALTER TABLE reparaciones ADD COLUMN presupuesto_firma TEXT NULL",
        "ALTER TABLE reparaciones ADD COLUMN presupuesto_firmado_at DATETIME NULL",
        "ALTER TABLE reparaciones ADD COLUMN presupuesto_firmado_ip VARCHAR(45) NULL",
        "ALTER TABLE reparaciones ADD COLUMN presupuesto_firmado_ua VARCHAR(255) NULL",
        "ALTER TABLE reparaciones ADD COLUMN presupuesto_enviado_at DATETIME NULL",
        "ALTER TABLE reparaciones ADD UNIQUE INDEX ix_reparaciones_presupuesto_token (presupuesto_token)",
        "ALTER TABLE reparaciones ADD INDEX ix_reparaciones_presupuesto_estado (presupuesto_estado)",
        # Cobro de encargos en POS
        "ALTER TABLE encargos ADD COLUMN ticket_id INT NULL",
        "ALTER TABLE encargos ADD COLUMN cobrado_at DATETIME NULL",
        "ALTER TABLE encargos ADD INDEX ix_encargos_ticket_id (ticket_id)",
        # Encargo convertido a reparación
        "ALTER TABLE encargos ADD COLUMN reparacion_id INT NULL",
        "ALTER TABLE encargos ADD INDEX ix_encargos_reparacion_id (reparacion_id)",
        # Cobros mixtos / devoluciones en POS
        "ALTER TABLE tickets ADD COLUMN tipo VARCHAR(12) NOT NULL DEFAULT 'venta'",
        "ALTER TABLE tickets ADD COLUMN ticket_original_id INT NULL",
        "ALTER TABLE tickets ADD INDEX ix_tickets_tipo (tipo)",
        "ALTER TABLE tickets ADD INDEX ix_tickets_ticket_original_id (ticket_original_id)",
        # Facturas rectificativas
        "ALTER TABLE tickets ADD COLUMN rectifica_ticket_id INT NULL",
        "ALTER TABLE tickets ADD COLUMN motivo_rectificativa VARCHAR(255) NULL",
        "ALTER TABLE tickets ADD INDEX ix_tickets_rectifica_ticket_id (rectifica_ticket_id)",
        "UPDATE tickets SET rectifica_ticket_id = ticket_original_id WHERE tipo = 'devolucion' AND rectifica_ticket_id IS NULL AND ticket_original_id IS NOT NULL",
        "ALTER TABLE tickets ADD COLUMN tipo_rectificativa VARCHAR(1) NULL",
        "ALTER TABLE tickets ADD COLUMN causa_rectificativa VARCHAR(120) NULL",
        # Stock / catálogo vinculado
        "ALTER TABLE catalogo_precios ADD COLUMN usa_piezas TINYINT(1) NOT NULL DEFAULT 1",
        "ALTER TABLE catalogo_precios ADD COLUMN producto_stock_id INT NULL",
        "ALTER TABLE catalogo_precios ADD INDEX ix_catalogo_precios_producto_stock_id (producto_stock_id)",
        # Roles y permisos
        "ALTER TABLE users ADD COLUMN rol_id INT NULL",
        "ALTER TABLE users ADD INDEX ix_users_rol_id (rol_id)",
        # Categorías de producto
        "ALTER TABLE productos ADD COLUMN categoria_id INT NULL",
        "ALTER TABLE productos ADD INDEX ix_productos_categoria_id (categoria_id)",
        # Seguimiento de apertura de correos de reparación (pixel)
        "ALTER TABLE correos_reparacion ADD COLUMN tracking_token VARCHAR(64) NULL",
        "ALTER TABLE correos_reparacion ADD UNIQUE INDEX ix_correos_reparacion_tracking_token (tracking_token)",
        "ALTER TABLE correos_reparacion ADD COLUMN abierto_at DATETIME NULL",
        "ALTER TABLE correos_reparacion ADD COLUMN abierto_veces INT NOT NULL DEFAULT 0",
        # Respuestas del cliente a los correos del ERP
        "ALTER TABLE correos_reparacion ADD COLUMN direccion VARCHAR(10) NOT NULL DEFAULT 'saliente'",
        "ALTER TABLE correos_reparacion ADD COLUMN message_id VARCHAR(255) NULL",
        "ALTER TABLE correos_reparacion ADD INDEX ix_correos_reparacion_message_id (message_id)",
        "ALTER TABLE correos_reparacion ADD COLUMN en_reply_to VARCHAR(255) NULL",
        # Código postal del cliente (separado de la dirección)
        "ALTER TABLE clientes ADD COLUMN codigo_postal VARCHAR(10) NULL",
        # Detalles del trabajo en reparaciones
        "ALTER TABLE reparaciones ADD COLUMN detalles TEXT NULL",
        # La firma del presupuesto puede superar los 64 KB de TEXT
        "ALTER TABLE reparaciones MODIFY presupuesto_firma MEDIUMTEXT NULL",
        # Token del portal de clientes (seguimiento público)
        "ALTER TABLE reparaciones ADD COLUMN seguimiento_token VARCHAR(64) NULL",
        "ALTER TABLE reparaciones ADD UNIQUE INDEX ix_reparaciones_seguimiento_token (seguimiento_token)",
        "UPDATE reparaciones SET seguimiento_token = REPLACE(UUID(),'-','') WHERE seguimiento_token IS NULL",
        # Garantía de la reparación (uso interno)
        "ALTER TABLE reparaciones ADD COLUMN garantia_hasta DATE NULL",
        "ALTER TABLE reparaciones ADD INDEX ix_reparaciones_garantia_hasta (garantia_hasta)",
        # Dispositivo al que corresponde un encargo de accesorio
        "ALTER TABLE encargos ADD COLUMN accesorio_dispositivo VARCHAR(120) NULL",
        # Agente que atendió la reparación (se guarda al crear la ficha)
        "ALTER TABLE reparaciones ADD COLUMN agente_nombre VARCHAR(80) NULL",
    ):
        try:
            with engine.begin() as conn:
                conn.execute(text(stmt))
        except Exception:  # noqa: BLE001 - ya existe o la tabla aún no aplica
            pass

    db_session.configure(bind=engine)
