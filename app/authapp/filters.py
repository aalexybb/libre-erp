"""Filtros Jinja para formatos españoles (euros y porcentajes)."""

from decimal import Decimal, InvalidOperation


def _es(numero: Decimal, decimales: int) -> str:
    """1234.5 -> '1.234,50' (separadores españoles)."""
    texto = f"{numero:,.{decimales}f}"  # 1,234.50
    return texto.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def money(value) -> str:
    """Formato monetario: '1.234,56 €'."""
    if value is None or value == "":
        return "—"
    try:
        numero = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return "—"
    return f"{_es(numero, 2)} €"


def pct(value) -> str:
    """Porcentaje: '21 %' o '10,50 %'."""
    if value is None or value == "":
        return "—"
    try:
        numero = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return "—"
    texto = _es(numero, 2)
    if texto.endswith(",00"):
        texto = texto[:-3]
    return f"{texto} %"


def cantidad(value) -> str:
    """Unidades de stock: enteros sin decimales si son enteros."""
    if value is None or value == "":
        return "—"
    try:
        numero = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return "—"
    if numero == numero.to_integral_value():
        return _es(numero, 0)
    return _es(numero, 3).rstrip("0").rstrip(",")


def money_solo(value) -> str:
    """Solo el número en formato español, sin el símbolo: '1.234,56'."""
    if value is None or value == "":
        return ""
    try:
        numero = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return ""
    return _es(numero, 2)


def pct_solo(value) -> str:
    """Porcentaje sin símbolo: '21' o '10,5'."""
    if value is None or value == "":
        return "0"
    try:
        numero = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return "0"
    texto = _es(numero, 2)
    if texto.endswith(",00"):
        texto = texto[:-3]
    return texto


def fecha_hora(value) -> str:
    """Fecha y hora legibles: '18/11/2026 12:34'."""
    if value is None or value == "":
        return "—"
    if isinstance(value, str):
        return value
    try:
        return value.strftime("%d/%m/%Y %H:%M")
    except (AttributeError, ValueError):
        return str(value)


def peso(value) -> str:
    """Tamaño legible de un archivo: '1,2 MB'."""
    try:
        numero = float(value)
    except (TypeError, ValueError):
        return ""
    if numero < 0:
        return ""
    for unidad in ("B", "KB", "MB", "GB"):
        if numero < 1024 or unidad == "GB":
            if unidad == "B":
                return f"{numero:.0f} B"
            return f"{numero:.1f}".replace(".", ",") + f" {unidad}"
        numero /= 1024
    return ""


def install(app) -> None:
    app.jinja_env.filters["money"] = money
    app.jinja_env.filters["pct"] = pct
    app.jinja_env.filters["cantidad"] = cantidad
    app.jinja_env.filters["money_solo"] = money_solo
    app.jinja_env.filters["pct_solo"] = pct_solo
    app.jinja_env.filters["fecha_hora"] = fecha_hora
    app.jinja_env.filters["peso"] = peso
