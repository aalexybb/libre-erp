"""Validadores reutilizables: correo, DNI/NIE/CIF y IMEI (Luhn)."""

import re

# Correo básico: x@x.x (algo antes de @, dominio con al menos un punto y TLD)
_RE_CORREO = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_DNI_LETRAS = "TRWAGMYFPDXBNJZSQVHLCKE"
_RE_DNI = re.compile(r"^(\d{8})([A-HJ-NP-TV-Z])$", re.IGNORECASE)
_RE_NIE = re.compile(r"^([XYZ])(\d{7})([A-HJ-NP-TV-Z])$", re.IGNORECASE)
_RE_CIF = re.compile(r"^([ABCDEFGHJNPQRSUVW])(\d{7})([0-9A-J])$", re.IGNORECASE)
_CIF_CONTROL_LETRAS = "JABCDEFGHI"


def normalizar_correo(valor: str) -> str:
    return (valor or "").strip()


def correo_valido(valor: str) -> bool:
    """True si parece un correo válido con formato x@x.x."""
    v = normalizar_correo(valor)
    if not v or " " in v:
        return False
    return bool(_RE_CORREO.match(v))


def error_correo(valor: str, obligatorio: bool = False) -> str | None:
    """Devuelve mensaje de error o None si es válido (vacío permitido si no obligatorio)."""
    v = normalizar_correo(valor)
    if not v:
        return "El correo es obligatorio." if obligatorio else None
    if " " in v or not _RE_CORREO.match(v):
        return "El correo no es válido (formato: nombre@dominio.tld)."
    return None


def normalizar_documento(valor: str) -> str:
    """Normaliza documento (DNI/NIE/CIF): sin espacios/guiones y en mayúsculas."""
    return (valor or "").strip().upper().replace(" ", "").replace("-", "")


def dni_nie_valido(valor: str) -> bool:
    """Valida DNI (8 dígitos + letra) o NIE (X/Y/Z + 7 dígitos + letra)."""
    v = normalizar_documento(valor)
    if not v:
        return False
    m = _RE_DNI.match(v)
    if m:
        numero = int(m.group(1))
        letra = m.group(2).upper()
        return _DNI_LETRAS[numero % 23] == letra
    m = _RE_NIE.match(v)
    if m:
        prefijo = {"X": "0", "Y": "1", "Z": "2"}[m.group(1).upper()]
        numero = int(prefijo + m.group(2))
        letra = m.group(3).upper()
        return _DNI_LETRAS[numero % 23] == letra
    return False


def cif_valido(valor: str) -> bool:
    """Valida CIF (NIF de entidad)."""
    v = normalizar_documento(valor)
    m = _RE_CIF.match(v)
    if not m:
        return False
    digitos = m.group(2)
    control = m.group(3).upper()

    # Suma de pares + suma de dígitos de (impares * 2)
    suma_pares = sum(int(digitos[i]) for i in (1, 3, 5))
    suma_impares = 0
    for i in (0, 2, 4, 6):
        n = int(digitos[i]) * 2
        suma_impares += (n // 10) + (n % 10)
    total = suma_pares + suma_impares
    num_control = (10 - (total % 10)) % 10
    letra_control = _CIF_CONTROL_LETRAS[num_control]

    # Algunas entidades usan dígito, otras letra, otras ambos: aceptamos el que corresponda.
    return control == str(num_control) or control == letra_control


def documento_valido(valor: str) -> bool:
    """Valida DNI, NIE o CIF."""
    v = normalizar_documento(valor)
    return bool(v) and (dni_nie_valido(v) or cif_valido(v))


def error_dni_nie(valor: str, obligatorio: bool = False) -> str | None:
    """Devuelve mensaje de error o None si es válido (vacío permitido si no obligatorio).

    Acepta DNI, NIE o CIF (el campo suele etiquetarse como DNI/NIF).
    """
    v = (valor or "").strip()
    if not v:
        return "El DNI/NIE es obligatorio." if obligatorio else None
    if not documento_valido(v):
        return "El DNI/NIE/CIF no es válido."
    return None

# Compatibilidad: nombres antiguos
def error_documento(valor: str, obligatorio: bool = False) -> str | None:
    return error_dni_nie(valor, obligatorio=obligatorio)


def normalizar_imei(valor: str) -> str:
    """Normaliza el campo IMEI / nº de serie: recorta espacios (acepta cualquier valor)."""
    return (valor or "").strip()


def imei_luhn_valido(valor: str) -> bool:
    """Mantiene compatibilidad; ya no se usa para bloquear."""
    return True


def error_imei(valor: str, obligatorio: bool = False) -> str | None:
    """IMEI / nº de serie: se acepta cualquier valor (IMEI, SN, etc.)."""
    v = (valor or "").strip()
    if not v:
        return "El IMEI / nº de serie es obligatorio." if obligatorio else None
    if len(v) > 40:
        return "El IMEI / nº de serie es demasiado largo (máximo 40 caracteres)."
    return None


def aviso_imei(valor: str) -> str | None:
    """Sin avisos: se acepta cualquier identificador."""
    return None
