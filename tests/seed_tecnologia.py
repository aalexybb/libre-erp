"""Siembra 50 productos de tecnología de prueba (móviles, cables, etc.).

Uso (desde el host, con el contenedor web levantado):

    docker compose exec -T web python /dev/stdin < tests/seed_tecnologia.py

Idempotente: si ya hay productos en la tabla, no hace nada.
"""

import os
import random
import sys

sys.path.insert(0, "/srv")

from decimal import Decimal

from sqlalchemy import func, select

from authapp.db import db_session, init_db
from authapp.models import RASTREO_CANTIDAD, Impuesto, Producto, utcnow

# Foto de prueba (la misma para todos): imagen estática de la app.
FOTO_TEST = "/static/img/productos/test.png"

# (nombre, precio €) — catálogo variado de tecnología de tienda.
PRODUCTOS = [
    # móviles y tablets
    ("Smartphone Samsung Galaxy A55 128 GB", 349.00),
    ("Smartphone Xiaomi Redmi Note 13", 199.00),
    ("Smartphone iPhone 15 128 GB", 749.00),
    ("Smartphone Motorola Moto G84", 229.00),
    ("Smartphone Google Pixel 8a", 449.00),
    ("Smartphone HONOR X9b", 299.00),
    ("Smartphone Nothing Phone 2a", 329.00),
    ("Tablet Lenovo Tab M11", 149.00),
    ("Tablet Samsung Galaxy Tab A9 64 GB", 219.00),
    ("Tablet Huawei MatePad 11,6\"", 279.00),
    # ordenador y monitores
    ("Portátil Acer Aspire 5 15,6\" Ryzen 5", 549.00),
    ("Portátil HP 250 G10 15,6\" i5", 629.00),
    ("Portátil Lenovo IdeaPad 3 14\"", 479.00),
    ("PC sobremesa Ryzen 5 16 GB 512 GB", 599.00),
    ("Monitor LG 24\" Full HD IPS", 119.00),
    ("Monitor Samsung 27\" QHD 100 Hz", 249.00),
    ("Monitor portátil USB-C 15,6\" 1080p", 139.00),
    # audio
    ("Auriculares Sony WH-CH520 Bluetooth", 54.90),
    ("Auriculares JBL Tune 520BT inalámbricos", 44.95),
    ("Earbuds Xiaomi Redmi Buds 5", 39.99),
    ("Altavoz Bluetooth JBL Go 3", 34.95),
    ("Micrófono Blue Yeti Nano USB", 89.00),
    ("Auriculares gamer HyperX Cloud Stinger", 49.99),
    ("Auriculares con cancelación Anker Soundcore Q30", 69.99),
    # cables y adaptadores
    ("Cable USB-C 1 m carga rápida", 7.95),
    ("Cable USB-C 2 m reforzado", 11.50),
    ("Cable USB-A a USB-C 1 m", 6.50),
    ("Cable HDMI 2.1 2 m 4K 120 Hz", 16.90),
    ("Cable HDMI 1,5 m 4K", 9.95),
    ("Cable de red CAT6 3 m", 5.95),
    ("Cable de red CAT6 10 m", 14.90),
    ("Adaptador USB-C a HDMI 4K", 18.50),
    ("Adaptador USB-C multiport 6 en 1", 27.95),
    ("Adaptador VGA a HDMI", 12.90),
    # energía
    ("Cargador USB-C 30 W GaN compacto", 24.95),
    ("Cargador rápido 20 W USB-C + cable", 15.90),
    ("Cargador doble puerto 45 W PD", 29.95),
    ("Batería externa 10.000 mAh", 22.50),
    ("Batería externa 20.000 mAh con pantalla", 36.90),
    ("Cargador de coche USB-C 45 W", 19.95),
    ("Cargador inalámbrico Qi 15 W", 17.90),
    # almacenamiento
    ("SSD NVMe 500 GB Gen4", 44.95),
    ("SSD NVMe 1 TB Gen4", 79.95),
    ("Disco externo 1 TB USB 3.0", 54.90),
    ("Memoria microSD 128 GB clase 10", 12.50),
    ("Pendrive USB 64 GB 2.0", 7.50),
    # periféricos
    ("Ratón inalámbrico Logitech M170", 14.95),
    ("Ratón gamer RGB 12.000 DPI", 24.90),
    ("Webcam Full HD 1080p con tapa", 32.95),
    ("Teclado mecánico RGB switches azules", 45.90),
    ("Teclado inalámbrico Logitech K380", 34.95),
    ("Pad ratón XXL antideslizante", 11.90),
    ("Hub USB 7 puertos con carga", 21.50),
    # red
    ("Router WiFi 6 dual band AX1800", 74.95),
    ("Repetidor WiFi mesh AC1200", 42.90),
    ("Switch gigabit 5 puertos", 19.95),
]


def main() -> None:
    uri = "mysql+pymysql://{user}:{pw}@{host}:{port}/{db}".format(
        user=os.environ["DB_USER"],
        pw=os.environ["DB_PASSWORD"],
        host=os.environ.get("DB_HOST", "db"),
        port=os.environ.get("DB_PORT", "3306"),
        db=os.environ["DB_NAME"],
    )
    init_db(uri)

    total = db_session.scalar(select(func.count()).select_from(Producto))
    if total:
        print(f"Ya hay {total} productos: no se siembra nada.")
        db_session.remove()
        return

    if not 45 <= len(PRODUCTOS) <= 60:
        raise SystemExit(f"Lista sospechosa: {len(PRODUCTOS)} productos.")

    impuesto = db_session.scalar(
        select(Impuesto).where(Impuesto.porcentaje == Decimal("21"))
    )
    if impuesto is None:
        impuesto = db_session.scalar(select(Impuesto))
    if impuesto is None:
        raise SystemExit("No hay impuestos: ejecuta antes la app una vez (seed).")

    random.seed(20261119)  # stock aleatorio pero reproducible
    for i, (nombre, precio) in enumerate(PRODUCTOS, start=1):
        db_session.add(
            Producto(
                nombre=nombre,
                tipo="bien",
                disponible_pos=True,
                precio=Decimal(str(precio)),
                impuesto_id=impuesto.id,
                descripcion_ticket=f"{nombre} · IVA incluido",
                foto=FOTO_TEST,
                codigo_barras=f"84{str(i).zfill(11)}",
                rastreo=RASTREO_CANTIDAD,
                stock=Decimal(random.randint(4, 35)),
                created_at=utcnow(),
                updated_at=utcnow(),
            )
        )
    db_session.commit()
    print(f"Sembrados {len(PRODUCTOS)} productos de tecnología.")
    db_session.remove()


if __name__ == "__main__":
    main()
