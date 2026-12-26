# dev-auth — entorno de desarrollo con autenticación

Entorno de desarrollo completo, en Docker, con sistema de autenticación
(usuario + contraseña) respaldado por una base de datos relacional.

**Flujo:** al entrar en `/` sin sesión te redirige a `/login`, pides usuario y
contraseña, si son correctos ves el mensaje *"Has iniciado sesión
correctamente"* y acabas en el índice; si no, ves *"Usuario o contraseña
incorrectos"* y sigues en el login.

## Stack

| Pieza | Tecnología |
|---|---|
| Lenguaje web | Python 3.12 (Flask 3) |
| Servidor WSGI | gunicorn |
| Base de datos | **MySQL 8.4** (contenedor propio) |
| ORM / driver | SQLAlchemy 2 / PyMySQL |
| Hash de contraseñas | Argon2id (`argon2-cffi`) |
| Orquestación | Docker Compose |

## Arranque

```bash
cd dev-auth
docker compose up -d --build
```

Abre <http://localhost:8000> — te redirige al login.

El usuario inicial y su contraseña salen de `.env` (`ADMIN_USER` y
`ADMIN_PASSWORD`). Este repositorio **no incluye** ningún `.env` ni
credenciales reales: copia `.env.example`, genera valores propios y no subas
nunca tu `.env` a git.

## Comandos útiles

Las pruebas de humo leen `ADMIN_PASSWORD` del entorno (y `BASE_URL` si no
usas `http://127.0.0.1:8000`).

```bash
docker compose ps                  # estado
docker compose logs -f web         # logs de la app
docker compose logs -f db          # logs de MySQL
docker compose up -d --build       # reconstruir tras tocar código
docker compose down                # parar (los datos persisten en el volumen)
docker compose down -v             # parar y BORRAR la base de datos
ADMIN_PASSWORD=... bash tests/smoke.sh          # prueba de humo: login, cookies, CSRF...
ADMIN_PASSWORD=... bash tests/smoke_clientes.sh # prueba de humo: módulo Clientes (CRUD)
ADMIN_PASSWORD=... bash tests/smoke_productos.sh # prueba de humo: módulo Productos
ADMIN_PASSWORD=... bash tests/smoke_pos.sh      # prueba de humo: módulo POS (83 comprobaciones)
```

> **Orden de las suites:** el limitador de login cuenta 5 fallos por ventana
> de 300 s. `smoke.sh` termina comprobando el bloqueo, así que ejecútalo
> **al final** y después haz `docker compose restart web` para dejar el
> contador a cero. `smoke_pos.sh`, `smoke_clientes.sh` y
> `smoke_productos.sh` solo inician sesión correctamente, así que pueden
> ir antes en cualquier orden.

La app no usa *volumen de código en vivo*: al modificar Python o plantillas,
haz `docker compose up -d --build`. Cambios solo de `static/` o plantillas se
aplican igualmente con rebuild (o monta un volumen si prefieres iterar sin
rebuild).

## Configuración (`.env`)

| Variable | Defecto | Descripción |
|---|---|---|
| `MYSQL_ROOT_PASSWORD` | — | Obligatoria; root de MySQL |
| `MYSQL_USER` / `MYSQL_DATABASE` | `devauth` | Usuario y base de MySQL |
| `MYSQL_PASSWORD` | — | Obligatoria; clave del usuario de la BD |
| `SECRET_KEY` | — | Obligatoria; firma cookies y tokens CSRF |
| `ADMIN_USER` | `admin` | Usuario inicial de la aplicación |
| `ADMIN_PASSWORD` | — | Obligatoria; contraseña de ese usuario |
| `SESSION_TTL_DAYS` | `7` | **Caducidad de la cookie/token de sesión (días)** |
| `AUTH_COOKIE_NAME` | `devauth_session` | Nombre de la cookie de sesión |
| `COOKIE_SECURE` | `false` | `true` solo si sirves por HTTPS |
| `TRUST_PROXY` | `false` | `true` detrás de un proxy que añade `X-Forwarded-For` |
| `LOGIN_RATE_LIMIT` | `5` | Intentos fallidos de login permitidos por IP… |
| `LOGIN_RATE_WINDOW` | `300` | …en esa ventana (segundos) |
| `WEB_PORT` | `8000` | Puerto publicado en el host |
| `ARCHIVE_URL` | — | URL interna del archivador (`http://message_archive:8000`) |
| `ARCHIVE_API_TOKEN` | — | Token Bearer compartido con el archivador |
| `WHATSAPP_BACKEND` | `auto` | `archive` (Evolution), `meta` o `auto` |
| `EMPRESA_NOMBRE` | `Mi Empresa S.L.` | Razón social (facturas, PDFs, correos) |
| `EMPRESA_MARCA` | `Mi Empresa` | Nombre comercial visible |
| `EMPRESA_NIF` | `B00000000` | NIF/CIF de la empresa |
| `EMPRESA_DIRECCION` | `Dirección` | Dirección fiscal |
| `EMPRESA_CIUDAD` | `00000 Ciudad` | Población (código postal incluido) |
| `EMPRESA_PROVINCIA` | `Provincia` | Provincia |
| `EMPRESA_LEMA` | `Soluciones tecnológicas` | Eslogan que acompaña a la marca |
| `EMPRESA_EMAIL` | `contacto@example.com` | Correo público de contacto |
| `EMPRESA_TELEFONO` | `+34 000 000 000` | Teléfono público |
| `EMPRESA_TELEFONO_WHATSAPP` | = `EMPRESA_TELEFONO` | Teléfono para WhatsApp |
| `EMPRESA_LOGO` | `img/logo-empresa.png` | Ruta del logo dentro de `app/authapp/static/` (PNG) |
| `PUBLIC_BASE_URL` | `http://localhost:8000` | URL pública para enlaces/QR |
| `CITA_URL` | — | URL de agenda de citas para avisos de WhatsApp |

Copia `.env.example` a `.env` si empiezas de cero y genera secretos con
`openssl rand -hex 32`.

Los datos de la empresa se configuran con las variables `EMPRESA_*` (y el
logo se coloca dentro de `app/authapp/static/`, por ejemplo
`img/logo-empresa.png`, con `EMPRESA_LOGO` apuntando a esa ruta relativa).

Los scripts `importar_clientes_odoo.py` y `sync_clientes.py` leen la conexión
de Odoo de `ODOO_URL`, `ODOO_DB`, `ODOO_UID` y `ODOO_API_KEY` (no hay valores
hardcodeados).

## Qué implementa la parte de seguridad

- **Contraseñas con Argon2id** (`time_cost=3`, 64 MiB, paralelismo 2); nunca
  se guarda la contraseña en claro ni en reversible.
- **Token de sesión aleatorio de 256 bits** en la cookie; en la BD solo se
  guarda su huella **SHA-256**, así que un volcado de la BD no permite
  secuestrar sesiones.
- **Caducidad de 7 días** (`SESSION_TTL_DAYS`), con `Max-Age` **y** `Expires`
  en la cookie. Las sesiones caducadas se borran de la BD en cada login.
- Cookie con **`HttpOnly`** (inalcanzable por JavaScript), **`SameSite=Lax`**
  (mitiga CSRF) y `Secure` cuando `COOKIE_SECURE=true`.
- **Token CSRF stateless** (HMAC con marca de tiempo, sin estado en la BD) en
  todos los formularios de todos los módulos: cualquier GET emite un token
  válido, y su caducidad está limitada por TTL.
- **Limitador de intentos** por IP (5 fallos / 5 min → `429` con
  `Retry-After`), que se reinicia al loguearse correctamente.
- **Constante de tiempo en el login**: verificar un usuario inexistente
  ejecuta igualmente un Argon2 falso, para no delatar usuarios por el tiempo
  de respuesta.
- **Cabeceras HTTP**: `Cache-Control: no-store`, `X-Content-Type-Options:
  nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`.
- **Redirección `next` validada**: solo rutas relativas internas (evita
  *open redirect*).
- Contenedor ejecutado como **usuario no root** (uid 10001), red interna
  aislada y MySQL **sin publicar en el host** (solo accesible desde la
  red del compose).

## Estructura

```
dev-auth/
├── docker-compose.yml        # servicios: web + db (MySQL)
├── .env / .env.example       # configuración local (no commitear .env)
├── tests/
│   ├── smoke.sh              # prueba de humo del login con curl
│   ├── smoke_clientes.sh     # prueba de humo del módulo Clientes
│   ├── smoke_productos.sh    # prueba de humo del módulo Productos
│   └── smoke_pos.sh          # prueba de humo del módulo POS
└── app/
    ├── Dockerfile
    ├── requirements.txt
    ├── wsgi.py               # entrada de gunicorn
    └── authapp/
        ├── __init__.py       # factoría de la app, seeds y blueprints
        ├── config.py         # variables de entorno
        ├── db.py             # motor y sesión de SQLAlchemy
        ├── models.py         # User, SessionToken, Cliente, Productos y POS
        ├── security.py       # Argon2, tokens, CSRF, rate limiter
        ├── session.py        # sesión, cookies y CSRF compartidos
        ├── decorators.py     # @login_required
        ├── filters.py        # filtros Jinja (money, pct, fecha_hora...)
        ├── routes.py         # /  /login  /logout  /healthz
        ├── clientes.py       # /clientes/*  (listar, alta, editar, borrar)
        ├── productos.py      # /productos/* (catálogo, stock, series, fotos)
        ├── impuestos.py      # /impuestos/* (tabla de porcentajes)
        ├── variantes.py      # /variantes/* (atributos y valores globales)
        ├── pos.py            # /pos/*       (caja, venta, cobro, reportes)
        ├── templates/        # base, login, index + clientes/, productos/,
        │                      # impuestos/, variantes/, pos/
        └── static/
            ├── style.css
            └── pos.js        # buscador, líneas, modales y cobro del POS
```

## Rutas

| Ruta | Método | Acceso | Qué hace |
|---|---|---|---|
| `/` | GET | privado | Índice (lanzador de apps); sin sesión redirige a `/login` |
| `/login` | GET/POST | público | Formulario y validación de credenciales |
| `/logout` | POST | privado | Destruye la sesión y borra la cookie |
| `/healthz` | GET | público | Salud del servicio y de la BD |
| `/clientes/` | GET | privado | Listado con búsqueda (`?q=`) |
| `/clientes/nuevo` | GET/POST | privado | Alta de cliente (validación en servidor) |
| `/clientes/<id>/editar` | GET/POST | privado | Edición de la ficha |
| `/clientes/<id>/eliminar` | POST | privado | Borrado (con CSRF) |
| `/productos/` | GET | privado | Catálogo con búsqueda (`?q=`) |
| `/productos/nuevo` | GET/POST | privado | Alta de producto (precio, impuesto, stock, series...) |
| `/productos/<id>/editar` | GET/POST | privado | Edición de la ficha |
| `/impuestos/` | GET | privado | Tabla de impuestos (%, normativa REBU/general) |
| `/variantes/` | GET | privado | Atributos globales (color, talla...) y sus valores |
| `/pos/` | GET | privado | Entrada del POS: abrir/entrar en caja, cajeros, reportes |
| `/pos/venta` | GET | privado | Ticket en curso: buscador, líneas y totales |
| `/pos/cobro` | POST | privado | Cobra el ticket (método único + entregado/cambio) |
| `/pos/cajeros`, `/pos/metodos` | GET/POST | privado | Administración de cajeros (PIN) y métodos de pago |
| `/pos/reportes` | GET | privado | Ventas por rango, método, cajero y día |
| `/pedidos/` | GET | privado | Encargos por tipo (`?tipo=dispositivo\|repuesto\|accesorio`) |
| `/pedidos/nuevo` | GET | privado | Alta de encargo |
| `/pedidos/<id>` | GET | privado | Ficha del encargo con el chat de WhatsApp |
| `/pedidos/<id>/chat` | GET | privado | Proxy JSON al chat del archivador |
| `/pedidos/<id>/chat/enviar` | POST | privado | Envía un WhatsApp al cliente (CSRF) |
| `/pedidos/<id>/accion` | POST | privado | Avisar, gestionar o marcar un accesorio |

## Integración con el archivador de WhatsApp

La ficha de cada encargo (`/pedidos/<id>`) muestra a la derecha el chat de
WhatsApp del teléfono del encargo o, si no tiene, del cliente. El ERP no habla
con Evolution ni con Meta para el chat: pide la conversación y los envíos al
archivador interno (`message_archive`) con un token Bearer compartido
(`ARCHIVE_API_TOKEN` = `ERP_API_TOKEN` del archivador).

Los avisos automáticos de los encargos (`Action=avisar|recibido|
recibido_diferente|no_encontrado`) salen por el mismo camino, así que quedan
registrados en el archivo y se envían desde el número real configurado. Con
`WHATSAPP_BACKEND=archive` no se usa Meta; `meta` mantiene el comportamiento
antiguo y `auto` elige el archivador si está configurado.

El contenedor `web` comparte la red externa `evolution-net` con el archivador,
por eso `ARCHIVE_URL` usa el nombre `message_archive`. Si el archivador no
responde, el chat muestra el error y los avisos no se envían (no se pierde el
estado del encargo: la acción se rechaza antes de cambiarlo).

## Módulo Clientes

Campos de la ficha: **nombre** (obligatorio), **dirección**, **DNI/NIF**,
**teléfono**, **correo** (validado), **acepta comunicaciones** (booleano,
**por defecto sí**, con checkbox en el formulario) y **notas internas** (texto
largo, solo para el equipo).

- Listado ordenado por nombre con búsqueda por nombre, DNI, correo o teléfono.
- Alta y edición con validación en servidor (devuelve `422` y remarca los
  campos con error), borrado con confirmación.
- Todas las rutas exigen sesión (`@login_required`) y llevan token CSRF.
- Tabla `clientes` en MySQL (`utf8mb4`), con índices en nombre y DNI.

## Módulo Productos

Ficha con **nombre**, **tipo** (bien/servicio), **precio** con **impuesto**
asociado (tabla reutilizable de porcentajes con normativa REBU/general,
sembrada con IVA 21/10/4, REBU y Exento), **descripción** pensada para que
salga en ticket/factura, **código de barras**, **stock** y **foto**.

- **Rastreo** por cantidad o por **número de serie/IMEI**: los productos por
  serie solo se venden eligiendo una unidad concreta disponible.
- **Variantes globales** (atributos definidos una vez, valores por producto).
- Marca **disponible en el POS**: los productos desmarcados no aparecen en el
  buscador del mostrador.
- Impuestos y variantes en uso no se borran: se desactivan (historial).

## Módulo POS

Punto de venta completo detrás del tile **POS** del índice.

- **Control de caja**: abrir con fondo inicial, entrar/salir, retiradas y
  aportes de efectivo, y **cierre con arqueo** (esperado vs. contado con la
  diferencia calculada en pantalla).
- **Cajeros con PIN de 4 dígitos** y permisos individuales: aplicar
  descuentos, cambiar precio, cerrar caja y anular tickets. Cada cajero
  entra con su PIN y tiene su propio ticket en curso.
- Al entrar: **continuar venta** o **abrir caja**, y desde ahí se
  administran cajeros, métodos de pago y se consultan los reportes.
- **Venta**: buscador de productos (nombre o código de barras, con teclado y
  lector), cantidad por línea, **precio y descuento editables solo en ese
  pedido** (sin tocar el precio del producto), cliente asignado con **modal
  sin salir del pedido** (buscar existente o alta rápida) y productos por
  serie elegidos en un modal de unidades.
- **Cobro**: un método por ticket desde una **tabla administrable de métodos
  de pago** (con flag «es efectivo»), cálculo de cambio y botones de
  importe rápido.
- **Anulación de tickets** con permiso y motivo: devuelve el stock y queda
  registrada (nunca se borra el histórico).
- **Reportes** por rango de fechas: total cobrado, desglose **por método de
  pago** y por cajero, día a día con enlace al detalle de tickets.
- Los tickets vacíos no bloquean el cierre; se retiran al cerrar la caja.

## Llevarlo a producción (checklist)

1. Servir por **HTTPS** (certificado real) y poner `COOKIE_SECURE=true`.
2. Detrás de un proxy inverso con TLS → `TRUST_PROXY=true` si confías en él.
3. Cambiar `SECRET_KEY`, `MYSQL_PASSWORD` y `ADMIN_PASSWORD`.
4. Añadir registro/creación de usuarios si lo necesitas (hoy el usuario sale
   del `.env`).
5. El *rate limiter* es en memoria (por proceso): para varios servidores usa
   Redis u otra store compartida.
