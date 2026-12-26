"""Catálogos del dispositivo en Reparaciones: marca, color y falla.

Las listas van ordenadas de más a menos habitual en el taller. Los campos
siguen aceptando texto libre (valores ya guardados en la BD y formularios
antiguos): si el `<select>` llega con la marca de «Otro», el valor bueno es
el del campo de texto auxiliar.
"""

# Valor del <option> que abre el campo de texto libre.
OTRO = "__otro__"

MARCAS_MOVIL = (
    "Apple",
    "Samsung",
    "Xiaomi",
    "Google",
    "Oppo",
    "TCL",
    "Realme",
    "Motorola",
    "Huawei",
    "Honor",
    "OnePlus",
)

MARCAS_PORTATIL = (
    "Acer",
    "HP",
    "MSI",
    "Lenovo",
    "Asus",
    "Dell",
)

COLORES = (
    "Negro",
    "Blanco",
    "Azul",
    "Rojo",
    "Rosa",
    "Gris",
    "Plata",
    "Verde",
    "Morado",
    "Dorado",
)

FALLAS = (
    "Pantalla",
    "Botones",
    "Tapa",
    "Batería",
    "No carga",
    "No enciende",
    "No lee SIM",
    "Boot loop",
    "Cámara",
    "Altavoz",
    "Micrófono",
    "Conector de carga",
    "Líquido",
    "Software",
)


def resolver(seleccion: str | None, texto_otro: str | None) -> str:
    """Valor final de un campo con opción «Otro».

    Si el `<select>` trae la marca de «Otro» se usa el texto libre; en
    cualquier otro caso se respeta lo que llegue (incluido texto libre de
    formularios antiguos).
    """
    valor = (seleccion or "").strip()
    if valor != OTRO:
        return valor
    return (texto_otro or "").strip()


def estado_campo(valor: str | None, opciones) -> tuple[str, str]:
    """(opción del select, texto de «Otro») para un valor ya guardado.

    Compara sin distinguir mayúsculas, así los valores antiguos («pantalla»)
    siguen casando con la opción del catálogo («Pantalla»).
    """
    limpio = (valor or "").strip()
    if not limpio:
        return "", ""
    for opcion in opciones:
        if opcion.casefold() == limpio.casefold():
            return opcion, ""
    return OTRO, limpio


def instalar(app) -> None:
    """Expone los catálogos y el helper a las plantillas Jinja."""
    app.jinja_env.globals.update(
        otro_valor=OTRO,
        marcas_movil=MARCAS_MOVIL,
        marcas_portatil=MARCAS_PORTATIL,
        colores_disp=COLORES,
        fallas_disp=FALLAS,
        opcion_campo=estado_campo,
    )
