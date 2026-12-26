#!/usr/bin/env bash
# Prueba de humo del módulo POS (caja, venta, cajeros, métodos y reportes).
#
# Uso:  BASE_URL=http://localhost:8000 bash tests/smoke_pos.sh
# Aviso: debe ejecutarse con el limitador de login limpio (contenedor recién
# arrancado o más de LOGIN_RATE_WINDOW segundos desde el último fallo).
set -u
: "${ADMIN_PASSWORD:?Define ADMIN_PASSWORD (contraseña del usuario admin de la instancia de pruebas)}"
B="${BASE_URL:-http://127.0.0.1:8000}"
JAR="$(mktemp)"
trap 'rm -f "$JAR"' EXIT
PASS=0
FAIL=0
HOY="$(date -u +%F)"

check() {
  if [ "$2" = "$3" ]; then PASS=$((PASS+1)); echo "  OK   $1"
  else FAIL=$((FAIL+1)); echo "  FALLO $1 — esperado [$2] obtenido [$3]"; fi
}
contains() {
  case "$3" in
    *"$2"*) PASS=$((PASS+1)); echo "  OK   $1" ;;
    *) FAIL=$((FAIL+1)); echo "  FALLO $1 — no se encontró [$2]" ;;
  esac
}
absent() {
  case "$3" in
    *"$2"*) FAIL=$((FAIL+1)); echo "  FALLO $1 — no debería contener [$2]" ;;
    *) PASS=$((PASS+1)); echo "  OK   $1" ;;
  esac
}
ok()   { PASS=$((PASS+1)); echo "  OK   $1"; }
fail() { FAIL=$((FAIL+1)); echo "  FALLO $1"; }
csrf_from() { grep -o 'name="csrf_token" value="[^"]*"' | head -1 | sed 's/.*value="//;s/"$//'; }
code_of()   { printf '%s' "$1" | head -1 | awk '{print $2}'; }
loc_of()    { printf '%s' "$1" | grep -i '^location:' | tr -d '\r' | awk '{print $2}'; }
# id de /<ruta>/<n>/<accion> dentro de un texto
id_en() { printf '%s' "$1" | grep -o "/$2/[0-9]*/$3" | head -1 | sed "s|/$2/||;s|/$3||"; }
# Fila <tr> completa en una sola línea que contiene un texto (para extraer ids
# de la tabla): así el nombre y el enlace del mismo registro se ven juntos.
fila() { printf '%s' "$1" | tr -d '\n' | sed 's/<tr>/\n<tr>/g' | grep '^<tr>' | grep -F "$2" | head -1; }
# flash más reciente visible tras una redirección
flash() { curl -s -b "$JAR" -c "$JAR" "$1" | grep -o '<div class="flash[^>]*>[^<]*' | head -1; }

post() {  # post <ruta> [args de curl...]
  # El token CSRF es stateless (HMAC con TTL): sirve el de cualquier GET.
  local ruta="$1"; shift
  CSRF=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/" | csrf_from)
  curl -s -i -b "$JAR" -c "$JAR" -X POST "$B$ruta" --data-urlencode "csrf_token=$CSRF" "$@"
}

echo "== 1. Acceso sin sesión"
out=$(curl -s -i "$B/pos/")
check "GET /pos/ redirige 302" "302" "$(code_of "$out")"
check "redirige al login con next" "/login?next=/pos/" "$(loc_of "$out")"

echo "== 2. Login"
CSRF=$(curl -s -c "$JAR" "$B/login" | csrf_from)
out=$(curl -s -i -c "$JAR" -X POST "$B/login" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "username=admin" --data-urlencode "password=$ADMIN_PASSWORD")
check "login OK (302)" "302" "$(code_of "$out")"

echo "== 3. Estado inicial"
page=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/")
check "GET /pos/ 200" "200" "$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" "$B/pos/")"
contains "pantalla de caja" "Punto de venta" "$page"
contains "el tile del índice navega" 'href="/pos/"' "$(curl -s -b "$JAR" "$B/")"

echo "== 4. Cajeros: alta y validaciones"
page=$(curl -s -b "$JAR" "$B/pos/cajeros")
CAJ_SMOKE=$(fila "$page" "Cajero Smoke" | grep -o '/pos/cajeros/[0-9]*/editar' | head -1 | sed 's#/pos/cajeros/##;s#/editar##')
if [ -n "$CAJ_SMOKE" ]; then
  ok "el cajero de pruebas ya existe (id $CAJ_SMOKE); se reactiva"
  out=$(post "/pos/cajeros/$CAJ_SMOKE/editar" --data-urlencode "nombre=Cajero Smoke" \
    --data-urlencode "pin=4321" --data-urlencode "puede_descuento=1" \
    --data-urlencode "puede_precio=1" --data-urlencode "puede_cerrar=1" \
    --data-urlencode "puede_anular=1" --data-urlencode "activo=1")
else
  out=$(post "/pos/cajeros" --data-urlencode "nombre=Cajero Smoke" --data-urlencode "pin=4321" \
    --data-urlencode "puede_descuento=1" --data-urlencode "puede_precio=1" \
    --data-urlencode "puede_cerrar=1" --data-urlencode "puede_anular=1")
  check "alta de cajero → 302" "302" "$(code_of "$out")"
fi
page=$(curl -s -b "$JAR" "$B/pos/cajeros")
contains "el cajero aparece" "Cajero Smoke" "$page"
contains "está activo" "chip-on" "$page"
CAJ_SMOKE=$(fila "$page" "Cajero Smoke" | grep -o '/pos/cajeros/[0-9]*/editar' | head -1 | sed 's#/pos/cajeros/##;s#/editar##')
check "se obtiene el id del cajero" "num" "$([ -n "$CAJ_SMOKE" ] && echo num || echo vacio)"

out=$(post "/pos/cajeros" --data-urlencode "nombre=Cajero Smoke" --data-urlencode "pin=9999")
contains "rechaza nombre duplicado" "Ya hay un cajero" "$(flash "$B/pos/cajeros")"
out=$(post "/pos/cajeros" --data-urlencode "nombre=Cajero Raro" --data-urlencode "pin=12")
contains "rechaza PIN que no tenga 4 dígitos" "exactamente 4 dígitos" "$(flash "$B/pos/cajeros")"

page=$(curl -s -b "$JAR" "$B/pos/cajeros")
CAJ_LIMIT=$(fila "$page" "Cajero Limitado" | grep -o '/pos/cajeros/[0-9]*/editar' | head -1 | sed 's#/pos/cajeros/##;s#/editar##')
if [ -z "$CAJ_LIMIT" ]; then
  out=$(post "/pos/cajeros" --data-urlencode "nombre=Cajero Limitado" --data-urlencode "pin=8765")
  check "alta de cajero sin permisos → 302" "302" "$(code_of "$out")"
  page=$(curl -s -b "$JAR" "$B/pos/cajeros")
  CAJ_LIMIT=$(fila "$page" "Cajero Limitado" | grep -o '/pos/cajeros/[0-9]*/editar' | head -1 | sed 's#/pos/cajeros/##;s#/editar##')
fi
check "se obtiene el id del cajero limitado" "num" "$([ -n "$CAJ_LIMIT" ] && echo num || echo vacio)"
# Se normaliza sin permisos (por si una ejecución anterior lo dejó distinto).
post "/pos/cajeros/$CAJ_LIMIT/editar" --data-urlencode "nombre=Cajero Limitado" \
  --data-urlencode "pin=8765" --data-urlencode "activo=1" > /dev/null
fila_lim=$(fila "$(curl -s -b "$JAR" "$B/pos/cajeros")" "Cajero Limitado")
contains "el cajero limitado no tiene permisos" "Sin permisos" "$fila_lim"

echo "== 5. Métodos de pago"
alta_metodo() {  # alta_metodo <nombre> [es_efectivo]
  local nombre="$1" ef="${2:-0}"
  local page id fila_m
  page=$(curl -s -b "$JAR" "$B/pos/metodos")
  fila_m=$(fila "$page" "$nombre")
  id=$(printf '%s' "$fila_m" | grep -o '/pos/metodos/[0-9]*/editar' | head -1 | sed 's#/pos/metodos/##;s#/editar##')
  if [ -n "$id" ]; then
    post "/pos/metodos/$id/editar" --data-urlencode "nombre=$nombre" \
      --data-urlencode "es_efectivo=$ef" --data-urlencode "activo=1" > /dev/null
    echo "$id"
    return
  fi
  post "/pos/metodos" --data-urlencode "nombre=$nombre" $([ "$ef" = 1 ] && echo --data-urlencode "es_efectivo=1") > /dev/null
  page=$(curl -s -b "$JAR" "$B/pos/metodos")
  fila "$page" "$nombre" | grep -o '/pos/metodos/[0-9]*/editar' | head -1 | sed 's#/pos/metodos/##;s#/editar##'
}

EF_ID=$(alta_metodo "Efectivo Smoke" 1)
PAGO_ID=$(alta_metodo "Pago Smoke" 0)
TAR_ID=$(alta_metodo "Tarjeta Smoke" 0)
check "método en efectivo dado de alta" "num" "$([ -n "$EF_ID" ] && echo num || echo vacio)"
check "método de pago (sin efectivo) dado de alta" "num" "$([ -n "$PAGO_ID" ] && echo num || echo vacio)"
check "método de tarjeta dado de alta" "num" "$([ -n "$TAR_ID" ] && echo num || echo vacio)"
page=$(curl -s -b "$JAR" "$B/pos/metodos")
contains "Efectivo Smoke figura como efectivo" "Efectivo Smoke" "$page"

out=$(post "/pos/metodos" --data-urlencode "nombre=Efectivo Smoke")
contains "rechaza método duplicado" "Ya existe un método" "$(flash "$B/pos/metodos")"

out=$(post "/pos/metodos" --data-urlencode "nombre=Borrar Smoke")
check "alta de método libre → 302" "302" "$(code_of "$out")"
LIBRE_ID=$(fila "$(curl -s -b "$JAR" "$B/pos/metodos")" "Borrar Smoke" \
  | grep -o '/pos/metodos/[0-9]*/editar' | head -1 | sed 's#/pos/metodos/##;s#/editar##')
out=$(post "/pos/metodos/$LIBRE_ID/eliminar")
contains "método sin historial se elimina" "eliminado" "$(flash "$B/pos/metodos")"
page=$(curl -s -b "$JAR" "$B/pos/metodos")
absent "desaparece de la lista" "Borrar Smoke" "$page"

echo "== 6. Cierre de una caja anterior (test repetible)"
page=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/")
if printf '%s' "$page" | grep -q 'Caja #[0-9]* abierta'; then
  post "/pos/caja/entrar" --data-urlencode "pin=4321" > /dev/null
  venta=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/venta")
  if printf '%s' "$venta" | grep -q 'data-linea='; then
    post "/pos/ticket/vaciar" > /dev/null
    ok "líneas del cajero principal vaciadas"
  fi
  post "/pos/caja/entrar" --data-urlencode "pin=8765" > /dev/null
  venta=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/venta")
  if printf '%s' "$venta" | grep -q 'data-linea='; then
    post "/pos/ticket/vaciar" > /dev/null
    ok "líneas del cajero limitado vaciadas"
  fi
  post "/pos/caja/entrar" --data-urlencode "pin=4321" > /dev/null
  page=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/cerrar")
  ESPERADO=$(printf '%s' "$page" | grep -o '<span>Esperado</span><strong>[^<]*' | head -1 \
    | sed 's/.*<strong>//;s/ €//;s/\./,/g')
  out=$(post "/pos/cerrar" --data-urlencode "conteo_efectivo=$ESPERADO")
  contains "la caja anterior se cierra con arqueo" "302" "$(code_of "$out")"
fi
page=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/")
contains "no queda ninguna caja abierta" "No hay ninguna caja abierta" "$page"

echo "== 7. Productos de prueba: limpieza y alta"
for pat in "Producto%20POS%20Smoke" "Fuera%20POS%20Smoke" "Serie%20POS%20Smoke"; do
  for pid in $(curl -s -b "$JAR" "$B/productos/?q=$pat" \
               | grep -o '/productos/[0-9]*/eliminar' | sed 's#/productos/##;s#/eliminar##'); do
    CSRF=$(curl -s -b "$JAR" "$B/productos/?q=$pat" | csrf_from)
    curl -s -o /dev/null -b "$JAR" -X POST "$B/productos/$pid/eliminar" \
      --data-urlencode "csrf_token=$CSRF"
  done
done
nuevo=$(curl -s -b "$JAR" -c "$JAR" "$B/productos/nuevo")
IMP_ID=$(printf '%s' "$nuevo" | sed -n '/name="impuesto_id"/,/<\/select>/p' \
  | grep -o 'value="[0-9][0-9]*"' | head -1 | grep -o '[0-9][0-9]*')
CSRF=$(printf '%s' "$nuevo" | csrf_from)
out=$(curl -s -i -b "$JAR" -c "$JAR" -X POST "$B/productos/nuevo" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "nombre=Producto POS Smoke" --data-urlencode "tipo=bien" \
  --data-urlencode "precio=100" --data-urlencode "impuesto_id=$IMP_ID" \
  --data-urlencode "rastreo=cantidad" --data-urlencode "stock=5" \
  --data-urlencode "disponible_pos=1" --data-urlencode "codigo_barras=777999888")
check "alta de producto → 302" "302" "$(code_of "$out")"
# Otro producto que NO está disponible en el POS: no debe aparecer en el buscador.
out=$(curl -s -i -b "$JAR" -c "$JAR" -X POST "$B/productos/nuevo" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "nombre=Fuera POS Smoke" --data-urlencode "tipo=bien" \
  --data-urlencode "precio=50" --data-urlencode "impuesto_id=$IMP_ID" \
  --data-urlencode "rastreo=cantidad" --data-urlencode "stock=5" \
  --data-urlencode "disponible_pos=0")
check "alta de producto fuera del POS → 302" "302" "$(code_of "$out")"
PID=$(curl -s -b "$JAR" "$B/productos/?q=Producto%20POS%20Smoke" \
  | tr -d '\n' | sed 's/<tr>/\n<tr>/g' | grep -F 'Producto POS Smoke' \
  | grep -o '/productos/[0-9]*/editar' | head -1 | sed 's#/productos/##;s#/editar##')
check "se obtiene el id del producto" "num" "$([ -n "$PID" ] && echo num || echo vacio)"

# Producto por número de serie (para probar el IMEI en ticket y factura).
out=$(curl -s -i -b "$JAR" -c "$JAR" -X POST "$B/productos/nuevo" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "nombre=Serie POS Smoke" --data-urlencode "tipo=bien" \
  --data-urlencode "precio=500" --data-urlencode "impuesto_id=$IMP_ID" \
  --data-urlencode "rastreo=serie" --data-urlencode "stock=0" \
  --data-urlencode "disponible_pos=1" --data-urlencode "codigo_barras=777999889")
check "alta de producto por serie → 302" "302" "$(code_of "$out")"
PSERIE=$(curl -s -b "$JAR" "$B/productos/?q=Serie%20POS%20Smoke" \
  | tr -d '\n' | sed 's/<tr>/\n<tr>/g' | grep -F 'Serie POS Smoke' \
  | grep -o '/productos/[0-9]*/editar' | head -1 | sed 's#/productos/##;s#/editar##')
check "se obtiene el id del producto por serie" "num" "$([ -n "$PSERIE" ] && echo num || echo vacio)"
CSRF=$(curl -s -b "$JAR" -c "$JAR" "$B/productos/$PSERIE/series" | csrf_from)
out=$(curl -s -i -b "$JAR" -c "$JAR" -X POST "$B/productos/$PSERIE/series/nueva" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "numero_serie=999888777" \
  --data-urlencode "estado=disponible")
check "alta de la unidad con IMEI → 302" "302" "$(code_of "$out")"
page=$(curl -s -b "$JAR" -c "$JAR" "$B/productos/$PSERIE/series")
contains "la unidad con IMEI sale en la ficha" "999888777" "$page"

echo "== 8. Abrir caja"
out=$(post "/pos/caja/abrir" --data-urlencode "pin=4321" --data-urlencode "fondo_inicial=20")
check "abrir caja → 302" "302" "$(code_of "$out")"
page=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/")
contains "la caja queda abierta por el cajero" "Cajero Smoke" "$page"
contains "ofrece continuar venta" "Continuar venta" "$page"

out=$(post "/pos/caja/entrar" --data-urlencode "pin=9999")
contains "PIN incorrecto rechazado" "PIN incorrecto" "$(flash "$B/pos/")"

echo "== 9. Buscador del POS (API)"
api=$(curl -s -b "$JAR" "$B/pos/api/productos?q=Producto%20POS")
contains "busca por nombre" "Producto POS Smoke" "$api"
api=$(curl -s -b "$JAR" "$B/pos/api/productos?q=777999888")
contains "busca por código de barras" "Producto POS Smoke" "$api"
api=$(curl -s -b "$JAR" "$B/pos/api/productos?q=Fuera%20POS")
absent "no muestra productos fuera del POS" "Fuera POS Smoke" "$api"

echo "== 10. Venta: añadir líneas"
out=$(post "/pos/lineas" --data-urlencode "producto_id=$PID" --data-urlencode "cantidad=1")
check "añadir línea → 302" "302" "$(code_of "$out")"
contains "vuelve con la línea seleccionada (teclado)" "?sel=" "$(loc_of "$out")"
page=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/venta")
contains "la línea aparece" "Producto POS Smoke" "$page"
contains "total del primer artículo" "Validar 100,00 €" "$page"
post "/pos/lineas" --data-urlencode "producto_id=$PID" --data-urlencode "cantidad=1" > /dev/null
page=$(curl -s -b "$JAR" "$B/pos/venta")
contains "las líneas iguales se fusionan (cantidad 2)" 'data-cantidad="2.000"' "$page"
contains "total actualizado" "Validar 200,00 €" "$page"

# Se vende aunque no haya stock: la venta nunca se bloquea por stock.
out=$(post "/pos/lineas" --data-urlencode "producto_id=$PID" --data-urlencode "cantidad=999")
check "añadir por encima del stock → 302" "302" "$(code_of "$out")"
page=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/venta")
contains "la cantidad supera el stock (2 + 999)" 'data-cantidad="1001.000"' "$page"
absent "sin aviso de stock" "Stock insuficiente" "$page"
LID=$(printf '%s' "$page" | grep -o 'data-linea="[0-9]*"' | head -1 | grep -o '[0-9]*')
check "se obtiene el id de la línea" "num" "$([ -n "$LID" ] && echo num || echo vacio)"
# Se vuelve a 2 unidades para el resto de la prueba.
post "/pos/lineas/$LID/editar" --data-urlencode "campo=cantidad" --data-urlencode "cantidad=2" > /dev/null
page=$(curl -s -b "$JAR" "$B/pos/venta")
contains "se vuelve a 2 unidades" 'data-cantidad="2.000"' "$page"

echo "== 11. Precio y descuento solo en este ticket"
out=$(post "/pos/lineas/$LID/editar" --data-urlencode "precio_unitario=80")
check "editar precio → 302" "302" "$(code_of "$out")"
page=$(curl -s -b "$JAR" "$B/pos/venta")
contains "el total usa el precio nuevo" "Validar 160,00 €" "$page"
prod=$(curl -s -b "$JAR" "$B/productos/?q=Producto%20POS%20Smoke")
contains "el precio del producto no cambió" "100,00 €" "$prod"

# El cajero limitado no puede aplicar descuentos
post "/pos/caja/entrar" --data-urlencode "pin=8765" > /dev/null
out=$(post "/pos/lineas/$LID/editar" --data-urlencode "descuento_pct=10")
contains "sin permiso no aplica el descuento" "no tiene permiso para aplicar descuentos" \
  "$(flash "$B/pos/venta")"
post "/pos/caja/entrar" --data-urlencode "pin=4321" > /dev/null
page=$(curl -s -b "$JAR" "$B/pos/venta")
flat=$(printf '%s' "$page" | tr -s '[:space:]' ' ')
contains "el descuento sigue en cero" 'data-descuento="0.00"' "$flat"

out=$(post "/pos/lineas/$LID/editar" --data-urlencode "descuento_pct=10")
check "con permiso aplica el descuento → 302" "302" "$(code_of "$out")"
page=$(curl -s -b "$JAR" "$B/pos/venta")
contains "total con descuento (160 − 10 %)" "Validar 144,00 €" "$page"

echo "== 12. Cliente añadido sin salir del pedido"
out=$(post "/pos/api/clientes" --data-urlencode "nombre=Cliente Smoke POS")
contains "alta rápida de cliente" '"ok":true' "$out"
CL_ID=$(printf '%s' "$out" | grep -o '"id":[0-9]*' | head -1 | grep -o '[0-9]*')
out=$(post "/pos/ticket/cliente" --data-urlencode "cliente_id=$CL_ID")
check "asignar cliente al ticket → 302" "302" "$(code_of "$out")"
page=$(curl -s -b "$JAR" "$B/pos/venta")
contains "el cliente sale en el ticket" "Cliente Smoke POS" "$page"

echo "== 13. Cobro en efectivo"
page=$(curl -s -b "$JAR" "$B/pos/venta")
contains "modal de cobro presente" 'id="modal-cobro"' "$page"
contains "modal de cliente presente" 'id="modal-cliente"' "$page"
contains "buscador presente" 'id="pos-buscar"' "$page"

echo "== 13b. Pantalla de venta tipo Odoo (interfaz aparte)"
contains "barra de pedidos en curso" 'class="pos-topbar"' "$page"
contains "botón de nuevo pedido (＋)" 'pos-pedido pos-pedido-nuevo' "$page"
contains "pestaña de pedido activa" 'pos-pedido activo' "$page"
contains "teclado numérico: modo descuento" 'data-modo="descuento"' "$page"
contains "rejilla de productos a la derecha" 'id="pos-grid"' "$page"
contains "enlace para volver al menú POS" 'pos-volver' "$page"
absent "la venta no monta el menú POS" "pos-nav" "$page"

out=$(post "/pos/cobro" --data-urlencode "metodo_pago_id=$EF_ID" --data-urlencode "entregado=10")
contains "no cobra si entrega menos" "Faltan" "$(flash "$B/pos/venta")"
out=$(post "/pos/cobro" --data-urlencode "metodo_pago_id=$EF_ID" --data-urlencode "entregado=200")
check "cobrar → 302" "302" "$(code_of "$out")"
contains "vuelve a la venta con el panel de cobro" "/pos/venta?cobrado=" "$(loc_of "$out")"
TIDA=$(loc_of "$out" | grep -o 'cobrado=[0-9]*' | grep -o '[0-9]*')
check "se obtiene el id del ticket cobrado" "num" "$([ -n "$TIDA" ] && echo num || echo vacio)"
panel=$(curl -s -b "$JAR" "$B/pos/venta?cobrado=$TIDA")
contains "panel con las dos opciones" 'id="panel-cobrado"' "$panel"
contains "botón imprimir ticket" "Imprimir ticket" "$panel"
contains "botón volver (resaltado)" 'class="button" id="btn-volver-venta"' "$panel"
absent "no muestra el resumen del ticket como página" 'pos-resumen' "$panel"
page=$(curl -s -b "$JAR" "$B/pos/ticket/$TIDA")
contains "ticket cobrado" "Cobrado" "$page"
contains "cambio calculado (200 − 144)" "56,00 €" "$page"
prod=$(curl -s -b "$JAR" "$B/productos/?q=Producto%20POS%20Smoke")
contains "el stock baja (5 → 3)" ">3<" "$(fila "$prod" "Producto POS Smoke")"

echo "== 13c. Ticket impreso (logo, tienda y resumen con IVA)"
print_pagina=$(curl -s -b "$JAR" "$B/pos/ticket/$TIDA/imprimir")
check "la página de impresión responde 200" "200" \
  "$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" "$B/pos/ticket/$TIDA/imprimir")"
EMP_LOGO=${EMPRESA_LOGO:-img/logo-empresa.png}
EMP_MARCA=${EMPRESA_MARCA:-Mi Empresa}
EMP_LEMA=${EMPRESA_LEMA:-Soluciones tecnológicas}
contains "logo de la tienda" "$EMP_LOGO" "$print_pagina"
contains "nombre de la tienda" "$EMP_MARCA" "$print_pagina"
contains "eslogan de la tienda" "$EMP_LEMA" "$print_pagina"
contains "aparece el producto" "Producto POS Smoke" "$print_pagina"
contains "resumen con IVA" "IVA incluido" "$print_pagina"
contains "autoimpresión de la plantilla 80 mm" "window.print()" "$print_pagina"
contains "la hoja es de 80 mm" "size: 80mm auto" \
  "$(curl -s -b "$JAR" "$B/static/style.css")"
absent "el papel no lleva botones" ">Imprimir</button>" "$print_pagina"
absent "ni número de caja en el papel" "Caja " "$print_pagina"
contains "botón de volver debajo de la hoja" ">Volver a la venta</a>" "$print_pagina"
contains "campo de correo en el pie" 'type="email" name="correo"' "$print_pagina"
contains "botón de enviar por correo" "Enviar por correo" "$print_pagina"
contains "el pie no se imprime" 'class="ticket-pie no-print"' "$print_pagina"

echo "== 13b. Modal de cobro en ventanas bajas (sin F11)"
css=$(curl -s -b "$JAR" "$B/static/style.css")
contains "el modal se encoge a la altura del viewport" \
  "max-height: calc(100dvh - 1.5rem)" "$css"
contains "los botones del modal quedan fijos abajo" \
  ".modal .modal-actions {" "$css"
contains "el modal scrollea por dentro" "overscroll-behavior: contain" "$css"

echo "== 13d. Envío por correo (solo validaciones: no se envía de verdad)"
out=$(post "/pos/ticket/$TIDA/correo" --data-urlencode "correo=esto-no-es-un-correo")
check "correo inválido → 302" "302" "$(code_of "$out")"
contains "vuelve al ticket con error" "error=" "$(loc_of "$out")"
con_error=$(curl -s -b "$JAR" "$B/pos/ticket/$TIDA/imprimir?error=prueba")
contains "muestra el aviso de error en pantalla" "ticket-fallo" "$con_error"
out=$(curl -s -i -b "$JAR" -X POST "$B/pos/ticket/$TIDA/correo" \
  --data-urlencode "correo=algo@ejemplo.com")
check "sin CSRF → 302" "302" "$(code_of "$out")"
contains "avisa de formulario caducado" "caducado" \
  "$(curl -s -b "$JAR" "$B$(loc_of "$out")")"
con_ok=$(curl -s -b "$JAR" "$B/pos/ticket/$TIDA/imprimir?enviado=cliente%40ejemplo.com")
contains "muestra el aviso de enviado" "ticket-ok" "$con_ok"
absent "tras enviar no vuelve a lanzar la impresión" "window.print()" "$con_ok"

echo "== 14. Segunda venta con otro método"
post "/pos/lineas" --data-urlencode "producto_id=$PID" --data-urlencode "cantidad=1" > /dev/null
out=$(post "/pos/cobro" --data-urlencode "metodo_pago_id=$PAGO_ID")
check "cobrar sin efectivo → 302" "302" "$(code_of "$out")"
TIDB=$(loc_of "$out" | grep -o 'cobrado=[0-9]*' | grep -o '[0-9]*')
page=$(curl -s -b "$JAR" "$B/pos/ticket/$TIDB")
contains "segundo ticket cobrado" "Cobrado" "$page"
contains "método Pago Smoke" "Pago Smoke" "$page"

echo "== 15. Anulación con permiso"
post "/pos/caja/entrar" --data-urlencode "pin=8765" > /dev/null
out=$(post "/pos/ticket/$TIDA/anular" --data-urlencode "motivo=prueba smoke")
contains "sin permiso no anula" "no tiene permiso para anular tickets" \
  "$(flash "$B/pos/ticket/$TIDA")"
page=$(curl -s -b "$JAR" "$B/pos/ticket/$TIDA")
contains "el ticket sigue cobrado" "Cobrado" "$page"

post "/pos/caja/entrar" --data-urlencode "pin=4321" > /dev/null
out=$(post "/pos/ticket/$TIDA/anular" --data-urlencode "motivo=prueba smoke")
check "anular → 302" "302" "$(code_of "$out")"
page=$(curl -s -b "$JAR" "$B/pos/ticket/$TIDA")
contains "ticket anulado" "Ticket anulado" "$page"
contains "motivo registrado" "prueba smoke" "$page"
prod=$(curl -s -b "$JAR" "$B/productos/?q=Producto%20POS%20Smoke")
# 5 − 2 (venta A) − 1 (venta B) + 2 (anulación de A) = 4
contains "el stock vuelve (→ 4)" ">4<" "$(fila "$prod" "Producto POS Smoke")"

echo "== 16. Reportes"
page=$(curl -s -b "$JAR" "$B/pos/reportes?desde=$HOY&hasta=$HOY")
contains "rango de fechas aceptado" "Total cobrado" "$page"
contains "venta del día por método" "Pago Smoke" "$page"
# El total acumula lo cobrado hoy (incluidos ejecuciones anteriores del test),
# así que solo se comprueba que no sea cero.
total_dia=$(printf '%s' "$page" | grep -o '<span>Total cobrado</span><strong>[^<]*' | head -1 \
  | sed 's/.*<strong>//')
entero=$(printf '%s' "$total_dia" | sed 's/,.*//')
check "hay total cobrado hoy y no es cero" "True" \
  "$([ -n "$entero" ] && [ "$entero" != "0" ] && echo True || echo "False ($total_dia)")"
page=$(curl -s -b "$JAR" "$B/pos/reportes/$HOY")
contains "tickets del día: cobrado" "Cobrado" "$page"
contains "tickets del día: anulado" "Anulado" "$page"
contains "enlace al ticket" "/pos/ticket/" "$page"

echo "== 17. Movimiento de caja y cierre con arqueo"
out=$(post "/pos/caja/movimiento" --data-urlencode "tipo=aporte" \
  --data-urlencode "importe=10" --data-urlencode "concepto=prueba smoke")
contains "movimiento registrado" "Movimiento registrado" "$(flash "$B/pos/cerrar")"

page=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/cerrar")
contains "muestra el efectivo esperado" '<span>Esperado</span>' "$page"
ESPERADO=$(printf '%s' "$page" | grep -o '<span>Esperado</span><strong>[^<]*' | head -1 \
  | sed 's/.*<strong>//;s/ €//')
check "el esperado es 30,00 (fondo 20 + aporte 10)" "30,00" "$ESPERADO"
out=$(post "/pos/cerrar" --data-urlencode "conteo_efectivo=$ESPERADO" \
  --data-urlencode "notas=cierre smoke")
check "cerrar caja → 302" "302" "$(code_of "$out")"
page=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/")
contains "arqueo cuadra" "El arqueo cuadra perfectamente" "$page"
contains "ya no hay caja abierta" "No hay ninguna caja abierta" "$page"

echo "== 18. Historial: se desactiva en vez de borrar"
out=$(post "/pos/metodos/$PAGO_ID/eliminar")
contains "método con cobros se desactiva" "desactivado" "$(flash "$B/pos/metodos")"
page=$(curl -s -b "$JAR" "$B/pos/metodos")
contains "y aparece de baja" "Baja" "$page"
post "/pos/metodos/$PAGO_ID/editar" --data-urlencode "nombre=Pago Smoke" \
  --data-urlencode "es_efectivo=0" --data-urlencode "activo=1" > /dev/null

out=$(post "/pos/cajeros/$CAJ_SMOKE/eliminar")
contains "cajero con historial se desactiva" "desactivado" "$(flash "$B/pos/cajeros")"
post "/pos/cajeros/$CAJ_SMOKE/editar" --data-urlencode "nombre=Cajero Smoke" \
  --data-urlencode "pin=4321" --data-urlencode "puede_descuento=1" \
  --data-urlencode "puede_precio=1" --data-urlencode "puede_cerrar=1" \
  --data-urlencode "puede_anular=1" --data-urlencode "activo=1" > /dev/null
page=$(curl -s -b "$JAR" "$B/pos/cajeros")
contains "cajero reactivado para la próxima" "chip-on" "$(fila "$page" "Cajero Smoke")"

echo "== 19. Unidad con IMEI: ticket y factura"
# Las secciones de arqueo cierran la caja: se reabre para esta venta.
page=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/")
if printf '%s' "$page" | grep -q 'No hay ninguna caja abierta'; then
  post "/pos/caja/abrir" --data-urlencode "pin=4321" --data-urlencode "fondo_inicial=20" > /dev/null
fi
post "/pos/caja/entrar" --data-urlencode "pin=4321" > /dev/null
post "/pos/ticket/nuevo" > /dev/null
api=$(curl -s -b "$JAR" "$B/pos/api/productos?q=Serie%20POS%20Smoke")
contains "el API del POS trae el IMEI" '"numero":"999888777"' "$api"
SID=$(printf '%s' "$api" | grep -o '"series":\[{"id":[0-9]*' | grep -o '[0-9]*$')
out=$(post "/pos/lineas" --data-urlencode "producto_id=$PSERIE" --data-urlencode "serie_id=$SID" --data-urlencode "cantidad=1")
check "vender la unidad → 302" "302" "$(code_of "$out")"
page=$(curl -s -b "$JAR" -c "$JAR" "$B/pos/venta")
contains "el IMEI sale en la línea del ticket" "NS: 999888777" "$page"
out=$(post "/pos/cobro" --data-urlencode "metodo_pago_id=$EF_ID" --data-urlencode "entregado=600")
TIDB=$(loc_of "$out" | grep -o 'cobrado=[0-9]*' | grep -o '[0-9]*')
print_b=$(curl -s -b "$JAR" "$B/pos/ticket/$TIDB/imprimir")
contains "el IMEI sale en el ticket impreso" "NS/IMEI: 999888777" "$print_b"
fact_b=$(curl -s -b "$JAR" "$B/pos/ticket/$TIDB/factura")
contains "la factura sin cliente pide cliente" "modal-factura-cliente" "$fact_b"
post "/pos/ticket/$TIDB/cliente" --data-urlencode "cliente_id=$CL_ID" > /dev/null
fact_b=$(curl -s -b "$JAR" "$B/pos/ticket/$TIDB/factura")
contains "el IMEI sale en la factura" "NS/IMEI: 999888777" "$fact_b"
contains "la factura con cliente no pide cliente" "Importe adeudado" "$fact_b"
out=$(curl -s -i -b "$JAR" -X POST "$B/pos/ticket/$TIDB/factura/correo" \
  --data-urlencode "correo=correo-no-valido")
check "factura con correo inválido → 302" "302" "$(code_of "$out")"

echo
echo "Resultado: $PASS correctas, $FAIL fallos"
[ "$FAIL" -eq 0 ]
