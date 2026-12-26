"""Modelos de la base de datos."""

from datetime import date, datetime, timezone

from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

# Catálogos de valores permitidos (se validan en las vistas).
TIPO_BIEN = "bien"
TIPO_SERVICIO = "servicio"
TIPOS = (TIPO_BIEN, TIPO_SERVICIO)
TIPO_ETIQUETAS = {TIPO_BIEN: "Bien", TIPO_SERVICIO: "Servicio"}

RASTREO_CANTIDAD = "cantidad"
RASTREO_SERIE = "serie"
RASTREOS = (RASTREO_CANTIDAD, RASTREO_SERIE)
RASTREO_ETIQUETAS = {RASTREO_CANTIDAD: "Por cantidad", RASTREO_SERIE: "Por número de serie"}

ESTADOS_SERIE = ("disponible", "reservado", "vendido", "baja")
ESTADO_ETIQUETAS = {
    "disponible": "Disponible",
    "reservado": "Reservado",
    "vendido": "Vendido",
    "baja": "Baja",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime) -> datetime:
    """Normaliza a UTC (algunos motores devuelven fechas sin zona horaria)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


# Recursos/módulos del ERP para permisos (clave, etiqueta).
PERMISO_RECURSOS = [
    ("crm", "CRM"),
    ("pos", "POS"),
    ("productos", "Productos"),
    ("reparaciones", "Reparaciones"),
    ("antivirus", "Antivirus"),
    ("pedidos", "Encargos"),
    ("informes", "Informes"),
    ("precios", "Precios"),
    ("stock", "Stock"),
    ("ajustes", "Ajustes"),
    ("impuestos", "Impuestos"),
    ("usuarios", "Usuarios y roles"),
]
PERMISO_RECURSOS_KEYS = [k for k, _ in PERMISO_RECURSOS]


class Rol(Base):
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    descripcion: Mapped[str | None] = mapped_column(String(255), nullable=True)
    es_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    permisos: Mapped[list["RolPermiso"]] = relationship(
        back_populates="rol", cascade="all, delete-orphan", passive_deletes=True
    )
    usuarios: Mapped[list["User"]] = relationship(back_populates="rol")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Rol {self.nombre}>"


class RolPermiso(Base):
    __tablename__ = "rol_permisos"
    __table_args__ = (UniqueConstraint("rol_id", "recurso", name="uq_rol_permiso_recurso"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    rol_id: Mapped[int] = mapped_column(ForeignKey("roles.id", ondelete="CASCADE"), nullable=False, index=True)
    recurso: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    puede_leer: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    puede_escribir: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    rol: Mapped[Rol] = relationship(back_populates="permisos")


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    rol_id: Mapped[int | None] = mapped_column(ForeignKey("roles.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    rol: Mapped[Rol | None] = relationship(back_populates="usuarios")
    sessions: Mapped[list["SessionToken"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )

    @property
    def es_admin(self) -> bool:
        return bool(self.rol and self.rol.es_admin)

    def puede(self, recurso: str, accion: str = "leer") -> bool:
        if not self.is_active:
            return False
        if self.es_admin:
            return True
        rol = self.rol
        if rol is None:
            return False
        for p in rol.permisos:
            if p.recurso == recurso:
                if accion == "escribir":
                    return bool(p.puede_escribir)
                return bool(p.puede_leer)
        return False

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<User {self.username}>"


class SessionToken(Base):
    """Una sesión de login. En la cookie va el token; aquí solo su huella SHA-256."""

    __tablename__ = "session_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)

    user: Mapped[User] = relationship(back_populates="sessions")

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<SessionToken user={self.user_id} expires={self.expires_at}>"


class Cliente(Base):
    """Ficha de cliente del ERP."""

    __tablename__ = "clientes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    direccion: Mapped[str | None] = mapped_column(String(255), nullable=True)
    codigo_postal: Mapped[str | None] = mapped_column(String(10), nullable=True)
    dni: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    telefono: Mapped[str | None] = mapped_column(String(30), nullable=True)
    correo: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # Acepta comunicaciones (newsletter, avisos...): por defecto sí.
    acepta_comunicaciones: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notas_internas: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Cliente {self.nombre}>"


# ------------------------------------------------------------------ catálogos


class Impuesto(Base):
    """Impuesto de ventas reutilizable (%, normativa: REBU, general...)."""

    __tablename__ = "impuestos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(60), unique=True, nullable=False)
    porcentaje: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    normativa: Mapped[str] = mapped_column(String(60), nullable=False, default="General")
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    productos: Mapped[list["Producto"]] = relationship(back_populates="impuesto")

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Impuesto {self.nombre} {self.porcentaje}%>"


class Variante(Base):
    """Atributo reutilizable: Color, Talla, Capacidad..."""

    __tablename__ = "variantes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(60), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Variante {self.nombre}>"


class CategoriaProducto(Base):
    """Categoría de producto, con soporte de subcategorías (padre_id)."""

    __tablename__ = "categorias_producto"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    padre_id: Mapped[int | None] = mapped_column(
        ForeignKey("categorias_producto.id", ondelete="SET NULL"), nullable=True, index=True
    )
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    padre: Mapped["CategoriaProducto | None"] = relationship(remote_side=[id], back_populates="hijas")
    hijas: Mapped[list["CategoriaProducto"]] = relationship(back_populates="padre")

    @property
    def nombre_completo(self) -> str:
        if self.padre:
            return f"{self.padre.nombre} / {self.nombre}"
        return self.nombre

    def __repr__(self) -> str:  # pragma: no cover
        return f"<CategoriaProducto {self.nombre}>"


class Producto(Base):
    __tablename__ = "productos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    # bien (producto físico) o servicio
    tipo: Mapped[str] = mapped_column(String(10), nullable=False, default=TIPO_BIEN)
    # ¿Se puede vender desde el POS?
    disponible_pos: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # ¿Se puede vender/gestionar desde el módulo Antivirus?
    disponible_antivirus: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    precio: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    impuesto_id: Mapped[int] = mapped_column(
        ForeignKey("impuestos.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    categoria_id: Mapped[int | None] = mapped_column(
        ForeignKey("categorias_producto.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Texto que aparece en el ticket y la factura del POS.
    descripcion_ticket: Mapped[str | None] = mapped_column(Text, nullable=True)
    foto: Mapped[str | None] = mapped_column(String(255), nullable=True)
    codigo_barras: Mapped[str | None] = mapped_column(
        String(64), unique=True, nullable=True, index=True
    )
    # Control de stock: por cantidad o por número de serie / IMEI.
    rastreo: Mapped[str] = mapped_column(
        String(10), nullable=False, default=RASTREO_CANTIDAD
    )
    stock: Mapped[Decimal] = mapped_column(Numeric(12, 3), nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    impuesto: Mapped[Impuesto] = relationship(back_populates="productos")
    categoria: Mapped[CategoriaProducto | None] = relationship()
    variantes: Mapped[list["ProductoVariante"]] = relationship(
        back_populates="producto", cascade="all, delete-orphan"
    )
    series: Mapped[list["Serie"]] = relationship(
        back_populates="producto", cascade="all, delete-orphan"
    )

    @property
    def stock_serie(self) -> int:
        """Unidades disponibles cuando el control es por número de serie."""
        return sum(1 for s in self.series if s.estado == "disponible")

    @property
    def stock_total(self) -> Decimal:
        if self.rastreo == RASTREO_SERIE:
            return Decimal(self.stock_serie)
        return self.stock

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Producto {self.nombre}>"


class ProductoVariante(Base):
    """Variantes asignadas a un producto (Color en un móvil...)."""

    __tablename__ = "producto_variantes"
    __table_args__ = (UniqueConstraint("producto_id", "variante_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="CASCADE"), nullable=False, index=True
    )
    variante_id: Mapped[int] = mapped_column(
        ForeignKey("variantes.id", ondelete="RESTRICT"), nullable=False, index=True
    )

    producto: Mapped[Producto] = relationship(back_populates="variantes")
    variante: Mapped[Variante] = relationship()
    valores: Mapped[list["ProductoValor"]] = relationship(
        back_populates="producto_variante",
        cascade="all, delete-orphan",
        order_by="ProductoValor.id",
    )


class ProductoValor(Base):
    """Valores permitidos en ESTE producto: 'Rosa' existe en un móvil y no en otro."""

    __tablename__ = "producto_valores"
    __table_args__ = (UniqueConstraint("producto_variante_id", "valor"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    producto_variante_id: Mapped[int] = mapped_column(
        ForeignKey("producto_variantes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    valor: Mapped[str] = mapped_column(String(60), nullable=False)

    producto_variante: Mapped[ProductoVariante] = relationship(back_populates="valores")


class Serie(Base):
    """Número de serie / IMEI de una unidad concreta."""

    __tablename__ = "series"
    __table_args__ = (UniqueConstraint("producto_id", "numero_serie"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="CASCADE"), nullable=False, index=True
    )
    numero_serie: Mapped[str] = mapped_column(String(64), nullable=False)
    estado: Mapped[str] = mapped_column(
        String(12), nullable=False, default="disponible"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    producto: Mapped[Producto] = relationship(back_populates="series")
    valores: Mapped[list["SerieValor"]] = relationship(
        back_populates="serie",
        cascade="all, delete-orphan",
        order_by="SerieValor.id",
    )

    @property
    def variantes_texto(self) -> str:
        if not self.valores:
            return "—"
        return " · ".join(f"{v.variante.nombre}: {v.valor}" for v in self.valores)

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Serie {self.numero_serie}>"


class SerieValor(Base):
    """Valor de variante elegido para una unidad (Color: Rojo)."""

    __tablename__ = "serie_valores"
    __table_args__ = (UniqueConstraint("serie_id", "variante_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    serie_id: Mapped[int] = mapped_column(
        ForeignKey("series.id", ondelete="CASCADE"), nullable=False, index=True
    )
    variante_id: Mapped[int] = mapped_column(
        ForeignKey("variantes.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    valor: Mapped[str] = mapped_column(String(60), nullable=False)

    serie: Mapped[Serie] = relationship(back_populates="valores")
    variante: Mapped[Variante] = relationship()


# ------------------------------------------------------------------ POS


class MetodoPago(Base):
    """Métodos de cobro administrables (Efectivo, Tarjeta, Bizum...)."""

    __tablename__ = "metodos_pago"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    # ¿Suma al efectivo físico de la caja? (para el arqueo)
    es_efectivo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    tickets: Mapped[list["Ticket"]] = relationship(back_populates="metodo_pago")

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<MetodoPago {self.nombre}>"


class Cajero(Base):
    """Operador de caja: se identifica con un PIN de 4 dígitos al vender."""

    __tablename__ = "cajeros"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(60), unique=True, nullable=False)
    pin: Mapped[str] = mapped_column(String(4), unique=True, nullable=False)
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Permisos dentro del POS.
    puede_descuento: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    puede_precio: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    puede_cerrar: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    puede_anular: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Cajero {self.nombre}>"


class Caja(Base):
    """Turno de caja: se abre con un fondo inicial y se cierra con arqueo."""

    __tablename__ = "cajas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cajero_id: Mapped[int] = mapped_column(
        ForeignKey("cajeros.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    abierta: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    fondo_inicial: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=0
    )
    abierta_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    cerrada_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    conteo_efectivo: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    efectivo_esperado: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    diferencia: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    notas: Mapped[str | None] = mapped_column(String(255), nullable=True)

    cajero: Mapped[Cajero] = relationship()
    tickets: Mapped[list["Ticket"]] = relationship(back_populates="caja")
    movimientos: Mapped[list["MovimientoCaja"]] = relationship(
        back_populates="caja", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Caja {self.id} {'abierta' if self.abierta else 'cerrada'}>"


class Ticket(Base):
    """Venta. estado: abierto (en curso) | cobrado | anulado."""

    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    caja_id: Mapped[int] = mapped_column(
        ForeignKey("cajas.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    cajero_id: Mapped[int] = mapped_column(
        ForeignKey("cajeros.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    cliente_id: Mapped[int | None] = mapped_column(
        ForeignKey("clientes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    estado: Mapped[str] = mapped_column(String(10), nullable=False, default="abierto", index=True)
    # venta | devolucion
    tipo: Mapped[str] = mapped_column(String(12), nullable=False, default="venta", index=True)
    ticket_original_id: Mapped[int | None] = mapped_column(
        ForeignKey("tickets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Factura rectificativa: ticket/factura que se rectifica y motivo.
    rectifica_ticket_id: Mapped[int | None] = mapped_column(
        ForeignKey("tickets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    motivo_rectificativa: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Datos fiscales rectificativa (preparado para gestoría/Veri*Factu)
    tipo_rectificativa: Mapped[str | None] = mapped_column(String(1), nullable=True)  # S=sustitución, I=diferencias
    causa_rectificativa: Mapped[str | None] = mapped_column(String(120), nullable=True)
    metodo_pago_id: Mapped[int | None] = mapped_column(
        ForeignKey("metodos_pago.id", ondelete="RESTRICT"), nullable=True
    )
    entregado: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    cambio: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)

    subtotal: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    descuento_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    impuesto_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )
    cobrado_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    anulado_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    anulado_por: Mapped[int | None] = mapped_column(
        ForeignKey("cajeros.id", ondelete="SET NULL"), nullable=True
    )
    motivo_anulacion: Mapped[str | None] = mapped_column(String(255), nullable=True)

    caja: Mapped[Caja] = relationship(back_populates="tickets")
    cajero: Mapped[Cajero] = relationship(foreign_keys=[cajero_id])
    cliente: Mapped["Cliente | None"] = relationship()
    metodo_pago: Mapped[MetodoPago | None] = relationship(back_populates="tickets")
    lineas: Mapped[list["LineaTicket"]] = relationship(
        back_populates="ticket", cascade="all, delete-orphan", order_by="LineaTicket.id"
    )
    pagos: Mapped[list["PagoTicket"]] = relationship(
        back_populates="ticket", cascade="all, delete-orphan", order_by="PagoTicket.id"
    )
    ticket_original: Mapped["Ticket | None"] = relationship(
        "Ticket", remote_side="Ticket.id", foreign_keys=[ticket_original_id]
    )
    rectifica_ticket: Mapped["Ticket | None"] = relationship(
        "Ticket", remote_side="Ticket.id", foreign_keys=[rectifica_ticket_id]
    )

    @property
    def numero(self) -> str:
        return f"#{self.id:05d}"

    @property
    def fecha_cobro(self) -> datetime | None:
        return as_utc(self.cobrado_at) if self.cobrado_at else None

    def recalcular(self) -> None:
        """Suma las líneas en los totales de la cabecera."""
        subtotal = Decimal("0")
        descuentos = Decimal("0")
        impuestos = Decimal("0")
        for linea in self.lineas:
            bruto = (linea.cantidad or 0) * (linea.precio_original or 0)
            neto = linea.total or 0
            subtotal += bruto
            descuentos += bruto - neto
            if linea.impuesto_pct:
                impuestos += neto - (neto / (Decimal("1") + linea.impuesto_pct / Decimal("100")))
        self.subtotal = subtotal.quantize(Decimal("0.01"))
        self.descuento_total = descuentos.quantize(Decimal("0.01"))
        self.impuesto_total = impuestos.quantize(Decimal("0.01"))
        self.total = (subtotal - descuentos).quantize(Decimal("0.01"))

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Ticket {self.id} {self.estado} {self.total}>"


class LineaTicket(Base):
    """Línea del ticket. El precio y el descuento son de ESTE ticket: no
    tocan el precio guardado del producto."""

    __tablename__ = "linea_tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    producto_id: Mapped[int | None] = mapped_column(
        ForeignKey("productos.id", ondelete="SET NULL"), nullable=True, index=True
    )
    serie_id: Mapped[int | None] = mapped_column(
        ForeignKey("series.id", ondelete="SET NULL"), nullable=True
    )
    descripcion: Mapped[str] = mapped_column(String(120), nullable=False)
    variante_texto: Mapped[str | None] = mapped_column(String(120), nullable=True)
    cantidad: Mapped[Decimal] = mapped_column(Numeric(12, 3), nullable=False, default=1)
    precio_original: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    precio_unitario: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    descuento_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False, default=0)
    impuesto_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False, default=0)
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)

    ticket: Mapped[Ticket] = relationship(back_populates="lineas")
    producto: Mapped[Producto | None] = relationship()
    serie: Mapped[Serie | None] = relationship()

    def recalcular(self) -> None:
        bruto = (self.cantidad or Decimal("0")) * (self.precio_unitario or Decimal("0"))
        dto = bruto * (self.descuento_pct or Decimal("0")) / Decimal("100")
        self.total = (bruto - dto).quantize(Decimal("0.01"))

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<LineaTicket {self.descripcion} x{self.cantidad}>"


class MovimientoCaja(Base):
    """Retiradas y aportes de efectivo durante el turno."""

    __tablename__ = "movimientos_caja"

    TIPOS = ("retirada", "aporte")

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    caja_id: Mapped[int] = mapped_column(
        ForeignKey("cajas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    cajero_id: Mapped[int] = mapped_column(
        ForeignKey("cajeros.id", ondelete="RESTRICT"), nullable=False
    )
    tipo: Mapped[str] = mapped_column(String(10), nullable=False)
    importe: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    concepto: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    caja: Mapped[Caja] = relationship(back_populates="movimientos")
    cajero: Mapped[Cajero] = relationship()

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<MovimientoCaja {self.tipo} {self.importe}>"


class PagoTicket(Base):
    """Pago (o parte de pago) de un ticket. Permite cobros mixtos."""

    __tablename__ = "pagos_ticket"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    metodo_pago_id: Mapped[int] = mapped_column(
        ForeignKey("metodos_pago.id", ondelete="RESTRICT"), nullable=False
    )
    importe: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    entregado: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    cambio: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    ticket: Mapped["Ticket"] = relationship(back_populates="pagos")
    metodo_pago: Mapped["MetodoPago"] = relationship()

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<PagoTicket {self.importe}>"


# ------------------------------------------------------------------ reparaciones


REPARACION_ESTADOS = (
    "nuevo",
    "confirmado",
    "en_reparacion",
    "reparado",
    "entregado",
    "cancelado",
)
REPARACION_ESTADO_ETIQUETAS = {
    "nuevo": "Nuevo",
    "confirmado": "Confirmado",
    "en_reparacion": "En reparación",
    "reparado": "Reparado",
    "entregado": "Entregado",
    "cancelado": "Archivado",
}


class Tecnico(Base):
    """Técnico de taller. Se puede dar de alta desde la ficha de reparación."""

    __tablename__ = "tecnicos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    reparaciones: Mapped[list["Reparacion"]] = relationship(back_populates="tecnico")

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Tecnico {self.nombre}>"


class Agente(Base):
    """Agente que entra al módulo de reparaciones (con PIN opcional de 4 dígitos)."""

    __tablename__ = "agentes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    # Vacío = entra sin PIN.
    pin: Mapped[str | None] = mapped_column(String(4), nullable=True)
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Agente {self.nombre}>"


class Reparacion(Base):
    """Parte de reparación de un dispositivo de un cliente."""

    __tablename__ = "reparaciones"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cliente_id: Mapped[int] = mapped_column(
        ForeignKey("clientes.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    descripcion: Mapped[str | None] = mapped_column(Text, nullable=True)
    # None = "Pendiente" (precio por defecto al crear).
    precio: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    # Ajuste manual del cobro: positivo suma, negativo resta. 0 = sin ajuste.
    ajuste: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"),
        server_default="0.00",
    )
    estado: Mapped[str] = mapped_column(
        String(20), nullable=False, default="nuevo", index=True
    )
    # Agente que abrió la ficha (copia en el momento de crearla; se imprime
    # en la orden y se incluye en los correos al cliente).
    agente_nombre: Mapped[str | None] = mapped_column(String(80), nullable=True)

    # Resolución / trabajo
    solucion: Mapped[str | None] = mapped_column(Text, nullable=True)
    detalles: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Garantía de la reparación (12 meses desde la entrega; uso interno)
    garantia_hasta: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    tecnico_id: Mapped[int | None] = mapped_column(
        ForeignKey("tecnicos.id", ondelete="SET NULL"), nullable=True, index=True
    )
    notas_internas: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Entrega (cuando está reparado -> se entrega)
    pago_metodo: Mapped[str | None] = mapped_column(String(10), nullable=True)  # tarjeta|efectivo
    pago_entregado: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    lleva_protector: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Aceptación de presupuesto (por enlace de cliente o confirmación manual)
    presupuesto_token: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True, index=True)
    # Token del portal de clientes (seguimiento público de la reparación)
    seguimiento_token: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True, index=True)
    presupuesto_estado: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)  # enviado|aceptado|aceptado_manual
    presupuesto_dni: Mapped[str | None] = mapped_column(String(20), nullable=True)
    presupuesto_firma: Mapped[str | None] = mapped_column(Text, nullable=True)
    presupuesto_firmado_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    presupuesto_firmado_ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    presupuesto_firmado_ua: Mapped[str | None] = mapped_column(String(255), nullable=True)
    presupuesto_enviado_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    cliente: Mapped[Cliente] = relationship()
    tecnico: Mapped[Tecnico | None] = relationship(back_populates="reparaciones")
    dispositivo: Mapped["Dispositivo | None"] = relationship(
        back_populates="reparacion", uselist=False, cascade="all, delete-orphan"
    )
    correos: Mapped[list["CorreoReparacion"]] = relationship(
        back_populates="reparacion", cascade="all, delete-orphan",
        order_by="CorreoReparacion.created_at.desc()"
    )
    ticket_id: Mapped[int | None] = mapped_column(
        ForeignKey("tickets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    ticket: Mapped["Ticket | None"] = relationship(foreign_keys=[ticket_id])

    @property
    def numero(self) -> str:
        return f"REP-{self.id}"

    @property
    def importe_total(self) -> Decimal | None:
        """Total del cobro: precio + ajuste + protector (si se entregó con él)."""
        if self.precio is None:
            return None
        extra = Decimal("9.95") if self.lleva_protector else Decimal("0.00")
        total = self.precio + (self.ajuste or Decimal("0.00")) + extra
        return total.quantize(Decimal("0.01"))

    @property
    def cambio(self) -> Decimal | None:
        """Cambio a devolver si paga en efectivo y hay importe entregado."""
        if self.pago_metodo != "efectivo":
            return None
        total = self.importe_total
        if total is None or self.pago_entregado is None:
            return None
        diff = (self.pago_entregado - total).quantize(Decimal("0.01"))
        return diff

    @property
    def presupuesto_aceptado(self) -> bool:
        return self.presupuesto_estado in ("aceptado", "aceptado_manual")

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Reparacion {self.id} {self.estado}>"


class Dispositivo(Base):
    """Datos del móvil/dispositivo asociado a una reparación."""

    __tablename__ = "dispositivos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reparacion_id: Mapped[int] = mapped_column(
        ForeignKey("reparaciones.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    nombre: Mapped[str] = mapped_column(String(120), nullable=False)
    marca: Mapped[str | None] = mapped_column(String(80), nullable=True)
    imei: Mapped[str | None] = mapped_column(String(40), nullable=True)
    color: Mapped[str | None] = mapped_column(String(40), nullable=True)
    falla: Mapped[str | None] = mapped_column(Text, nullable=True)
    estado_estetico: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Marcas de daño de la orden (JSON: [{"lado": "front|back", "x": 0..1, "y": 0..1}]).
    danos: Mapped[str | None] = mapped_column(Text, nullable=True)

    reparacion: Mapped[Reparacion] = relationship(back_populates="dispositivo")

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Dispositivo {self.nombre}>"

class CorreoReparacion(Base):
    """Registro de correos enviados (o en cola) de una reparación (chatter)."""

    __tablename__ = "correos_reparacion"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reparacion_id: Mapped[int] = mapped_column(
        ForeignKey("reparaciones.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tipo: Mapped[str] = mapped_column(String(20), nullable=False)
    destinatario: Mapped[str] = mapped_column(String(120), nullable=False)
    asunto: Mapped[str] = mapped_column(String(255), nullable=False)
    cuerpo: Mapped[str] = mapped_column(Text, nullable=False)
    adjunto: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # pendiente | enviado | error
    estado: Mapped[str] = mapped_column(String(12), nullable=False, default="pendiente")
    error_texto: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    enviado_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Seguimiento de apertura: token del pixel incrustado en el HTML del correo.
    tracking_token: Mapped[str | None] = mapped_column(
        String(64), unique=True, nullable=True, index=True
    )
    abierto_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    abierto_veces: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # saliente = lo envía el ERP · entrante = respuesta del cliente
    direccion: Mapped[str] = mapped_column(
        String(10), nullable=False, default="saliente", server_default="saliente"
    )
    # Message-ID del propio correo (y del que responde), para hilar respuestas.
    message_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    en_reply_to: Mapped[str | None] = mapped_column(String(255), nullable=True)

    reparacion: Mapped[Reparacion] = relationship(back_populates="correos")

    @property
    def abierto(self) -> bool:
        return self.abierto_at is not None

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<CorreoReparacion {self.tipo} {self.estado}>"


# -------------------------------------------------------------- Antivirus


class Antivirus(Base):
    """Licencia/venta de antivirus asociada a un cliente (renovación anual)."""

    __tablename__ = "antivirus"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cliente_id: Mapped[int] = mapped_column(
        ForeignKey("clientes.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    modelo_movil: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    imei_movil: Mapped[str | None] = mapped_column(String(40), nullable=True)
    precio: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    notas: Mapped[str | None] = mapped_column(Text, nullable=True)
    # pendiente | activo | cancelado
    estado: Mapped[str] = mapped_column(String(12), nullable=False, default="pendiente", index=True)

    # Cobro
    pago_metodo: Mapped[str | None] = mapped_column(String(10), nullable=True)  # tarjeta|efectivo
    pago_entregado: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    ticket_id: Mapped[int | None] = mapped_column(
        ForeignKey("tickets.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # Vigencia (al activarse/cobrarse: inicio = ahora, vencimiento = +1 año)
    fecha_inicio: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fecha_vencimiento: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    cliente: Mapped["Cliente"] = relationship()
    producto: Mapped["Producto"] = relationship()
    ticket: Mapped["Ticket | None"] = relationship(foreign_keys=[ticket_id])

    @property
    def numero(self) -> str:
        return f"AV-{self.id:05d}"

    @property
    def cambio(self) -> Decimal | None:
        """Cambio a devolver si paga en efectivo y hay importe entregado."""
        if self.pago_metodo != "efectivo":
            return None
        if self.precio is None or self.pago_entregado is None:
            return None
        diff = (self.pago_entregado - self.precio).quantize(Decimal("0.01"))
        return diff

    @property
    def vencido(self) -> bool:
        if self.fecha_vencimiento is None:
            return False
        return utcnow() > self.fecha_vencimiento

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Antivirus {self.id} {self.estado}>"


# -------------------------------------------------------------- Encargos / Pedidos de clientes

ENCARGO_TIPOS = ("dispositivo", "repuesto", "accesorio")
ENCARGO_TIPO_ETIQUETAS = {
    "dispositivo": "Dispositivo",
    "repuesto": "Repuesto",
    "accesorio": "Accesorio",
}

ENCARGO_ESTADOS = (
    "pendiente",
    "gestionado",
    "avisado",
    "en_tienda",
    "recibido",
    "recibido_diferente",
    "no_encontrado",
    "cancelado",
    "cobrado",
)
ENCARGO_ESTADO_ETIQUETAS = {
    "pendiente": "Pendiente",
    "gestionado": "Gestionado",
    "avisado": "Avisado",
    "en_tienda": "En tienda",
    "recibido": "Recibido",
    "recibido_diferente": "Recibido (diferente)",
    "no_encontrado": "No encontrado",
    "cancelado": "Cancelado",
    "cobrado": "Cobrado",
}

ENCARGO_EDADES = ("menor", "18_33", "adult", "tercera_edat")
ENCARGO_EDAD_ETIQUETAS = {
    "menor": "Menor",
    "18_33": "18 - 33",
    "adult": "Adult",
    "tercera_edat": "Tercera edat",
}

ENCARGO_CATEGORIAS_ACCESORIO = ("cargador", "funda", "otros")
ENCARGO_CATEGORIA_ACCESORIO_ETIQUETAS = {
    "cargador": "Cargador",
    "funda": "Funda",
    "otros": "Otros",
}


class Encargo(Base):
    """Solicitud/encargo de un cliente (dispositivo, repuesto o accesorio)."""

    __tablename__ = "encargos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tipo: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    estado: Mapped[str] = mapped_column(String(20), nullable=False, default="pendiente", index=True)

    cliente_id: Mapped[int] = mapped_column(
        ForeignKey("clientes.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    telefono: Mapped[str | None] = mapped_column(String(30), nullable=True)

    # --- Dispositivo ---
    movil_actual: Mapped[str | None] = mapped_column(String(120), nullable=True)
    movil_interes: Mapped[str | None] = mapped_column(String(120), nullable=True)
    presupuesto: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    fecha_deseada: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    edad_rango: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # --- Repuesto ---
    movil_repuesto: Mapped[str | None] = mapped_column(String(120), nullable=True)
    repuesto_desc: Mapped[str | None] = mapped_column(String(255), nullable=True)
    precio: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    urgente: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # --- Accesorio ---
    categoria_accesorio: Mapped[str | None] = mapped_column(String(30), nullable=True)
    accesorio_dispositivo: Mapped[str | None] = mapped_column(String(120), nullable=True)

    # --- Común ---
    notas: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Vinculación al cobro en POS
    ticket_id: Mapped[int | None] = mapped_column(
        ForeignKey("tickets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    cobrado_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Vinculación a reparación creada desde el encargo
    reparacion_id: Mapped[int | None] = mapped_column(
        ForeignKey("reparaciones.id", ondelete="SET NULL"), nullable=True, index=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    cliente: Mapped["Cliente"] = relationship()
    ticket: Mapped["Ticket | None"] = relationship(foreign_keys=[ticket_id])
    reparacion: Mapped["Reparacion | None"] = relationship(foreign_keys=[reparacion_id])

    @property
    def numero(self) -> str:
        return f"EN-{self.id}"

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Encargo {self.id} {self.tipo}>"


class Ajuste(Base):
    """Ajustes clave/valor simples para configuración del ERP."""

    __tablename__ = "ajustes"

    clave: Mapped[str] = mapped_column(String(80), primary_key=True)
    valor: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Ajuste {self.clave}>"


class TarifaPantalla(Base):
    """Tarifa de repuesto por modelo (pantallas con marco)."""

    __tablename__ = "tarifas_pantalla"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Clave normalizada del modelo (sin "Galaxy", acentos ni espacios dobles).
    modelo: Mapped[str] = mapped_column(String(120), nullable=False, unique=True, index=True)
    nombre: Mapped[str] = mapped_column(String(120), nullable=False)
    marca: Mapped[str] = mapped_column(String(80), nullable=False, default="Samsung")
    referencias: Mapped[str | None] = mapped_column(Text, nullable=True)
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Si se fija a mano, se usa en lugar del rango de variantes.
    precio_fijo: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    variantes: Mapped[list["TarifaVariante"]] = relationship(
        back_populates="tarifa", cascade="all, delete-orphan",
        order_by="TarifaVariante.id"
    )

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<TarifaPantalla {self.modelo}>"


class TarifaVariante(Base):
    """Color/variante de una pantalla con su precio de repuesto."""

    __tablename__ = "tarifas_variantes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tarifa_id: Mapped[int] = mapped_column(
        ForeignKey("tarifas_pantalla.id", ondelete="CASCADE"), nullable=False, index=True
    )
    color: Mapped[str] = mapped_column(String(80), nullable=False, default="Estándar")
    precio: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    tarifa: Mapped[TarifaPantalla] = relationship(back_populates="variantes")

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<TarifaVariante {self.color} {self.precio}>"


class ManoObraModelo(Base):
    """Mano de obra específica de un modelo. Si falta, se usa el ajuste global."""

    __tablename__ = "mano_obra_modelos"

    modelo: Mapped[str] = mapped_column(String(120), primary_key=True)
    importe: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<ManoObraModelo {self.modelo} {self.importe}>"


class ProductoStock(Base):
    """Repuesto/producto de stock vinculado a reparaciones."""

    __tablename__ = "productos_stock"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(150), nullable=False)
    codigo: Mapped[str | None] = mapped_column(String(60), nullable=True, unique=True, index=True)
    descripcion: Mapped[str | None] = mapped_column(Text, nullable=True)
    stock_actual: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stock_minimo: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unidad: Mapped[str] = mapped_column(String(20), nullable=False, default="unidad")
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    movimientos: Mapped[list["MovimientoStock"]] = relationship(
        back_populates="producto", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<ProductoStock {self.codigo or self.id} {self.nombre}>"


class MovimientoStock(Base):
    """Movimiento de stock (entrada/salida/ajuste)."""

    __tablename__ = "movimientos_stock"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    producto_stock_id: Mapped[int] = mapped_column(
        ForeignKey("productos_stock.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tipo: Mapped[str] = mapped_column(String(20), nullable=False)  # entrada|salida|ajuste
    cantidad: Mapped[int] = mapped_column(Integer, nullable=False)
    stock_antes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stock_despues: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    motivo: Mapped[str | None] = mapped_column(String(255), nullable=True)
    usuario: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)

    producto: Mapped[ProductoStock] = relationship(back_populates="movimientos")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<MovimientoStock {self.tipo} {self.cantidad} prod={self.producto_stock_id}>"


class CatalogoPrecio(Base):
    """Precio de reparación genérico (preus/catalogo)."""

    __tablename__ = "catalogo_precios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    marca: Mapped[str] = mapped_column(String(80), nullable=False, default="Samsung", index=True)
    modelo: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    modelo_key: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    referencias: Mapped[str | None] = mapped_column(Text, nullable=True)
    tipo_reparacion: Mapped[str] = mapped_column(String(120), nullable=False, default="Pantalla", index=True)
    variante: Mapped[str] = mapped_column(String(80), nullable=False, default="Sin especificar")
    precio: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    precio_max: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    mano_obra: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    rec: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    usa_piezas: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    producto_stock_id: Mapped[int | None] = mapped_column(
        ForeignKey("productos_stock.id", ondelete="SET NULL"), nullable=True, index=True
    )
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    producto_stock: Mapped[ProductoStock | None] = relationship()


class Solucion(Base):
    """Catálogo de soluciones de reparación (desplegable de la ficha)."""

    __tablename__ = "soluciones"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<Solucion {self.nombre}>"


class HistorialReparacion(Base):
    """Registro de cambios de una reparación (quién, qué y cuándo).

    Lo rellena automáticamente el listener de `authapp/historial.py` en cada
    flush: altas, modificaciones campo a campo y bajas.
    """

    __tablename__ = "reparaciones_historial"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reparacion_id: Mapped[int | None] = mapped_column(
        ForeignKey("reparaciones.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Copia del número: el registro sobrevive aunque se borre la reparación.
    numero_reparacion: Mapped[str | None] = mapped_column(String(20), nullable=True)
    usuario: Mapped[str | None] = mapped_column(String(80), nullable=True)
    agente: Mapped[str | None] = mapped_column(String(80), nullable=True)
    accion: Mapped[str] = mapped_column(String(20), nullable=False)
    detalles: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    reparacion: Mapped["Reparacion | None"] = relationship()

    def __repr__(self) -> str:  # pragma: no cover - depuración
        return f"<HistorialReparacion {self.numero_reparacion} {self.accion}>"


# (SolicitudFirma eliminada: presupuesto se gestiona en Reparacion)
