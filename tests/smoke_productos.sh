#!/usr/bin/env bash
# Prueba de humo del módulo Productos (impuestos, variantes, stock y series).
#
# Uso:  BASE_URL=http://localhost:8000 bash tests/smoke_productos.sh
# Aviso: debe ejecutarse con el limitador de login limpio (contenedor recién
# arrancado o más de LOGIN_RATE_WINDOW segundos desde el último fallo).
set -u
: "${ADMIN_PASSWORD:?Define ADMIN_PASSWORD (contraseña del usuario admin de la instancia de pruebas)}"
B="${BASE_URL:-http://127.0.0.1:8000}"
JAR="$(mktemp)"
PNG="$(mktemp --suffix=.png)"
trap 'rm -f "$JAR" "$PNG"' EXIT
PASS=0
FAIL=0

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
# Primera fila <tr> que contiene un texto (para sacar el id de la tabla).
# Solo se miran trozos que empiezan por <tr>: así se ignoran flashes/avisos
# que aparecen antes de la tabla y que a veces contienen el mismo texto.
fila() { printf '%s' "$1" | tr -d '\n' | sed 's/<tr>/\n<tr>/g' | grep '^<tr>' | grep -F "$2" | head -1; }
# id de /<ruta>/<n>/<accion> dentro de un texto
id_en() { printf '%s' "$1" | grep -o "/$2/[0-9]*/$3" | head -1 | sed "s|/$2/||;s|/$3||"; }
# id de una unidad: /series/<n>/<accion>
id_unidad() { printf '%s' "$1" | grep -o "/series/[0-9]*/$2" | head -1 | sed "s|/series/||;s|/$2||"; }
# HTML con el espacio en una sola línea (para comprobar atributos)
flat() { printf '%s' "$1" | tr -s '[:space:]' ' '; }

# PNG de 1x1 para probar la subida de fotos.
printf 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==' \
  | base64 -d > "$PNG"

echo "== 1. Acceso sin sesión"
out=$(curl -s -i "$B/productos/")
check "GET /productos/ redirige 302" "302" "$(code_of "$out")"
check "redirige al login con next" "/login?next=/productos/" "$(loc_of "$out")"

echo "== 2. Login"
CSRF=$(curl -s -c "$JAR" "$B/login" | csrf_from)
out=$(curl -s -i -c "$JAR" -X POST "$B/login" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "username=admin" --data-urlencode "password=$ADMIN_PASSWORD")
check "login OK (302)" "302" "$(code_of "$out")"

echo "== 2.5 Limpieza previa (test repetible)"
for _ in 1 2 3; do
  ids=$(curl -s -b "$JAR" "$B/productos/" \
    | grep -o '/productos/[0-9]*/eliminar' | sed 's#/productos/##;s#/eliminar##' | sort -u)
  [ -z "$ids" ] && break
  for pid in $ids; do
    CSRF=$(curl -s -b "$JAR" "$B/productos/" | csrf_from)
    curl -s -o /dev/null -b "$JAR" -X POST "$B/productos/$pid/eliminar" \
      --data-urlencode "csrf_token=$CSRF"
  done
done
check "no quedan productos" "0" \
  "$(curl -s -b "$JAR" "$B/productos/" | grep -c '/productos/[0-9]*/eliminar')"

ids=$(curl -s -b "$JAR" "$B/variantes/" \
  | grep -o '/variantes/[0-9]*/eliminar' | sed 's#/variantes/##;s#/eliminar##' | sort -u)
for vid in $ids; do
  CSRF=$(curl -s -b "$JAR" "$B/variantes/" | csrf_from)
  curl -s -o /dev/null -b "$JAR" -X POST "$B/variantes/$vid/eliminar" \
    --data-urlencode "csrf_token=$CSRF"
done
check "no quedan variantes" "0" \
  "$(curl -s -b "$JAR" "$B/variantes/" | grep -c '/variantes/[0-9]*/eliminar')"

html=$(curl -s -b "$JAR" "$B/impuestos/")
for fila_txt in $(printf '%s' "$html" | tr -d '\n' | sed 's/<tr>/\n<tr>/g' \
                  | grep -F 'IVA demo' | grep -o '/impuestos/[0-9]*/editar'); do
  iid=$(printf '%s' "$fila_txt" | sed 's#/impuestos/##;s#/editar##')
  CSRF=$(curl -s -b "$JAR" "$B/impuestos/" | csrf_from)
  curl -s -o /dev/null -b "$JAR" -X POST "$B/impuestos/$iid/eliminar" \
    --data-urlencode "csrf_token=$CSRF"
done
ok "impuestos de prueba anteriores retirados"

echo "== 3. Estado inicial"
body=$(curl -s -b "$JAR" "$B/productos/")
check "GET /productos/ 200" "200" "$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" "$B/productos/")"
contains "estado vacío visible" "Todavía no hay productos" "$body"
contains "botón de alta" "Nuevo producto" "$body"
contains "acceso a impuestos" "/impuestos/" "$body"
contains "acceso a variantes" "/variantes/" "$body"
contains "el tile del índice navega" 'href="/productos/"' "$(curl -s -b "$JAR" "$B/")"

echo "== 4. Catálogo de impuestos (sembrado)"
body=$(curl -s -b "$JAR" "$B/impuestos/")
contains "IVA general sembrado" "IVA general" "$body"
contains "porcentaje formateado" "21 %" "$body"
contains "normativa REBU" "REBU" "$body"
contains "formulario de alta" "Nuevo impuesto" "$body"

echo "== 5. Crear variante «Color»"
CSRF=$(curl -s -b "$JAR" -c "$JAR" "$B/variantes/" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/variantes/nueva" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "nombre=Color")
check "alta de variante → 302" "302" "$(code_of "$out")"
body=$(curl -s -b "$JAR" "$B/variantes/")
contains "la variante aparece" "Color" "$body"
# Nombre duplicado
CSRF=$(curl -s -b "$JAR" "$B/variantes/" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/variantes/nueva" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "nombre=color")
contains "rechaza duplicado (aunque cambie mayúsculas)" "Ya existe una variante" \
  "$(curl -s -b "$JAR" "$B$(loc_of "$out")")"
VROW=$(fila "$(curl -s -b "$JAR" "$B/variantes/")" 'name="nombre" value="Color"')
COLOR_ID=$(id_en "$VROW" variantes editar)
check "se obtiene el id de la variante" "num" "$([ -n "$COLOR_ID" ] && echo num || echo vacio)"

echo "== 6. Crear impuesto «IVA demo 21%»"
CSRF=$(curl -s -b "$JAR" -c "$JAR" "$B/impuestos/nuevo" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/impuestos/nuevo" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "nombre=IVA demo 21%" \
  --data-urlencode "porcentaje=21" \
  --data-urlencode "normativa=REBU" \
  --data-urlencode "activo=1")
check "alta de impuesto → 302" "302" "$(code_of "$out")"
body=$(curl -s -b "$JAR" "$B/impuestos/")
contains "el impuesto aparece" "IVA demo 21%" "$body"
IROW=$(fila "$body" 'IVA demo 21%')
IMP_ID=$(id_en "$IROW" impuestos editar)
check "se obtiene el id del impuesto" "num" "$([ -n "$IMP_ID" ] && echo num || echo vacio)"
# Porcentaje inválido
CSRF=$(curl -s -b "$JAR" "$B/impuestos/nuevo" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/impuestos/nuevo" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "nombre=Impuesto Malo" \
  --data-urlencode "porcentaje=250")
check "porcentaje > 100 → 422" "422" "$(code_of "$out")"
contains "avisa del rango" "entre 0 y 100" "$out"

echo "== 7. Alta de producto válido (con foto y variante)"
CSRF=$(curl -s -b "$JAR" -c "$JAR" "$B/productos/nuevo" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/productos/nuevo" \
  -F "csrf_token=$CSRF" \
  -F "nombre=Móvil Prueba 9000" \
  -F "tipo=bien" \
  -F "disponible_pos=1" \
  -F "precio=199,99" \
  -F "impuesto_id=$IMP_ID" \
  -F "descripcion_ticket=Garantía de 2 años" \
  -F "codigo_barras=8412345678901" \
  -F "rastreo=cantidad" \
  -F "stock=5" \
  -F "var_${COLOR_ID}=1" \
  -F "val_${COLOR_ID}=Negro, Azul" \
  -F "foto=@${PNG};type=image/png")
check "alta → 302" "302" "$(code_of "$out")"
check "redirige a la lista" "/productos/" "$(loc_of "$out")"
body=$(curl -s -b "$JAR" "$B/productos/")
contains "el producto aparece" "Móvil Prueba 9000" "$body"
contains "precio formateado en euros" "199,99 €" "$body"
contains "muestra el impuesto" "IVA demo 21% · 21 %" "$body"
contains "disponible en POS (chip Sí)" "chip-on" "$body"
contains "stock visible" ">5<" "$body"
contains "código de barras" "8412345678901" "$body"
contains "foto subida" "/static/uploads/productos/" "$body"
contains "contador" "1 producto" "$body"

PROW=$(fila "$body" "Móvil Prueba 9000")
PID=$(id_en "$PROW" productos editar)
check "se obtiene el id del producto" "num" "$([ -n "$PID" ] && echo num || echo vacio)"

echo "== 8. Validaciones (422)"
CSRF=$(curl -s -b "$JAR" "$B/productos/nuevo" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/productos/nuevo" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "precio=10")
check "sin nombre → 422" "422" "$(code_of "$out")"
contains "avisa del nombre" "El nombre es obligatorio" "$out"

CSRF=$(curl -s -b "$JAR" "$B/productos/nuevo" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/productos/nuevo" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "nombre=Sin Precio" \
  --data-urlencode "impuesto_id=$IMP_ID")
check "sin precio → 422" "422" "$(code_of "$out")"
contains "avisa del precio" "Indica un precio" "$out"

CSRF=$(curl -s -b "$JAR" "$B/productos/nuevo" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/productos/nuevo" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "nombre=Precio Negativo" \
  --data-urlencode "precio=-5" --data-urlencode "impuesto_id=$IMP_ID")
check "precio negativo → 422" "422" "$(code_of "$out")"
contains "avisa de que no puede ser negativo" "no puede ser negativo" "$out"

CSRF=$(curl -s -b "$JAR" "$B/productos/nuevo" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/productos/nuevo" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "nombre=Sin Impuesto" \
  --data-urlencode "precio=10")
check "sin impuesto → 422" "422" "$(code_of "$out")"
contains "avisa del impuesto" "Elige un impuesto" "$out"

CSRF=$(curl -s -b "$JAR" "$B/productos/nuevo" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/productos/nuevo" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "nombre=Variante Vacía" \
  --data-urlencode "precio=10" --data-urlencode "impuesto_id=$IMP_ID" \
  --data-urlencode "var_${COLOR_ID}=1" --data-urlencode "val_${COLOR_ID}=")
check "variante sin valores → 422" "422" "$(code_of "$out")"
contains "avisa de que faltan valores" "Indica al menos un valor" "$out"
contains "variante marcada en el formulario" \
  "name=\"var_${COLOR_ID}\" value=\"1\" checked" "$(flat "$out")"

CSRF=$(curl -s -b "$JAR" "$B/productos/nuevo" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/productos/nuevo" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "nombre=Duplicado" \
  --data-urlencode "precio=10" --data-urlencode "impuesto_id=$IMP_ID" \
  --data-urlencode "codigo_barras=8412345678901")
check "código de barras repetido → 422" "422" "$(code_of "$out")"
contains "avisa del duplicado" "Ya hay un producto con ese código" "$out"
contains "solo hay 1 producto en la lista" "1 producto" "$(curl -s -b "$JAR" "$B/productos/")"

echo "== 9. Variante en uso no se borra"
CSRF=$(curl -s -b "$JAR" "$B/variantes/" | csrf_from)
out=$(curl -s -i -b "$JAR" -c "$JAR" -X POST "$B/variantes/$COLOR_ID/eliminar" \
  --data-urlencode "csrf_token=$CSRF")
check "borrado rechazado (302 de vuelta)" "/variantes/" "$(loc_of "$out")"
contains "explica por qué" "No se puede eliminar" \
  "$(curl -s -b "$JAR" "$B/variantes/")"
contains "sigue en el catálogo" 'value="Color"' "$(curl -s -b "$JAR" "$B/variantes/")"

echo "== 10. Edición del producto"
page=$(curl -s -b "$JAR" "$B/productos/$PID/editar")
contains "formulario precargado" 'value="Móvil Prueba 9000"' "$page"
contains "precio precargado" 'value="199,99"' "$page"
contains "impuesto precargado" "value=\"$IMP_ID\" selected" "$(flat "$page")"
contains "variante marcada" "name=\"var_${COLOR_ID}\" value=\"1\" checked" "$(flat "$page")"
contains "valores precargados" 'value="Negro, Azul"' "$page"
contains "foto actual visible" "/static/uploads/productos/" "$page"
CSRF=$(printf '%s' "$page" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/productos/$PID/editar" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "nombre=Móvil Prueba 9000" \
  --data-urlencode "tipo=bien" \
  --data-urlencode "disponible_pos=0" \
  --data-urlencode "precio=149,90" \
  --data-urlencode "impuesto_id=$IMP_ID" \
  --data-urlencode "descripcion_ticket=" \
  --data-urlencode "codigo_barras=8412345678901" \
  --data-urlencode "rastreo=cantidad" \
  --data-urlencode "stock=7")
check "edición → 302" "302" "$(code_of "$out")"
body=$(curl -s -b "$JAR" "$B/productos/")
contains "precio nuevo" "149,90 €" "$body"
contains "fuera del POS (chip No)" "chip-off" "$body"
contains "stock nuevo" ">7<" "$body"
absent "ya no muestra el precio viejo" "199,99" "$body"
page=$(curl -s -b "$JAR" "$B/productos/$PID/editar")
absent "la variante quedó desmarcada" 'value="Negro, Azul"' "$page"

echo "== 11. Impuestos: en uso no se borra, libres sí"
CSRF=$(curl -s -b "$JAR" "$B/impuestos/" | csrf_from)
out=$(curl -s -i -b "$JAR" -c "$JAR" -X POST "$B/impuestos/$IMP_ID/eliminar" \
  --data-urlencode "csrf_token=$CSRF")
check "borrado rechazado → vuelve a la lista" "/impuestos/" "$(loc_of "$out")"
contains "explica por qué" "No se puede eliminar" "$(curl -s -b "$JAR" "$B/impuestos/")"
contains "sigue ahí" "IVA demo 21%" "$(curl -s -b "$JAR" "$B/impuestos/")"

CSRF=$(curl -s -b "$JAR" "$B/impuestos/nuevo" | csrf_from)
curl -s -o /dev/null -b "$JAR" -X POST "$B/impuestos/nuevo" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "nombre=IVA demo 10%" \
  --data-urlencode "porcentaje=10" --data-urlencode "normativa=General"
body=$(curl -s -b "$JAR" "$B/impuestos/")
FREE_ID=$(id_en "$(fila "$body" 'IVA demo 10%')" impuestos editar)
CSRF=$(curl -s -b "$JAR" "$B/impuestos/" | csrf_from)
curl -s -o /dev/null -b "$JAR" -X POST "$B/impuestos/$FREE_ID/eliminar" \
  --data-urlencode "csrf_token=$CSRF"
absent "el impuesto libre se borró" "IVA demo 10%" "$(curl -s -b "$JAR" "$B/impuestos/")"

echo "== 12. Producto por número de serie + unidades"
CSRF=$(curl -s -b "$JAR" -c "$JAR" "$B/productos/nuevo" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/productos/nuevo" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "nombre=Portátil Serie" \
  --data-urlencode "tipo=bien" \
  --data-urlencode "precio=899" \
  --data-urlencode "impuesto_id=$IMP_ID" \
  --data-urlencode "rastreo=serie" \
  --data-urlencode "var_${COLOR_ID}=1" \
  --data-urlencode "val_${COLOR_ID}=Gris, Azul")
check "alta con rastreo por serie → 302" "302" "$(code_of "$out")"
body=$(curl -s -b "$JAR" "$B/productos/")
SROW=$(fila "$body" "Portátil Serie")
SPID=$(id_en "$SROW" productos editar)
check "id del producto de serie" "num" "$([ -n "$SPID" ] && echo num || echo vacio)"
contains "enlace a las unidades" "/productos/$SPID/series" "$body"

page=$(curl -s -b "$JAR" "$B/productos/$SPID/series")
check "GET /series 200" "200" "$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" "$B/productos/$SPID/series")"
contains "select de la variante Color" "name=\"valor_${COLOR_ID}\"" "$page"
contains "opciones del producto" ">Gris<" "$page"
contains "estado vacío" "Todavía no hay unidades" "$page"

CSRF=$(printf '%s' "$page" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/productos/$SPID/series/nueva" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "numero_serie=356938035643809" \
  --data-urlencode "valor_${COLOR_ID}=Azul" \
  --data-urlencode "estado=disponible")
check "alta de unidad → 302" "302" "$(code_of "$out")"
page=$(curl -s -b "$JAR" "$B/productos/$SPID/series")
contains "la unidad aparece" "356938035643809" "$page"
contains "con su variante" "Color: Azul" "$page"
contains "chip de estado" "chip-disponible" "$page"
contains "contador de disponibles" "1 disponible" "$page"
body=$(curl -s -b "$JAR" "$B/productos/")
contains "el stock del producto sale de las series" ">1<" "$(fila "$body" "Portátil Serie")"

# Valor no permitido para esa variante
CSRF=$(curl -s -b "$JAR" "$B/productos/$SPID/series" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/productos/$SPID/series/nueva" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "numero_serie=111111111111111" \
  --data-urlencode "valor_${COLOR_ID}=Morado" --data-urlencode "estado=disponible")
contains "rechaza un valor fuera de catálogo" "Valor no permitido" \
  "$(curl -s -b "$JAR" "$B$(loc_of "$out")")"

# Sin variante elegida
CSRF=$(curl -s -b "$JAR" "$B/productos/$SPID/series" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/productos/$SPID/series/nueva" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "numero_serie=222222222222222" \
  --data-urlencode "valor_${COLOR_ID}=" --data-urlencode "estado=disponible")
contains "pide el valor de la variante" "Selecciona un valor para «Color»" \
  "$(curl -s -b "$JAR" "$B$(loc_of "$out")")"

# Serie duplicada
CSRF=$(curl -s -b "$JAR" "$B/productos/$SPID/series" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/productos/$SPID/series/nueva" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "numero_serie=356938035643809" \
  --data-urlencode "valor_${COLOR_ID}=Gris" --data-urlencode "estado=disponible")
contains "detecta la serie duplicada" "Ya existe la unidad" \
  "$(curl -s -b "$JAR" "$B$(loc_of "$out")")"
contains "sigue con una sola unidad" "1 unidad" "$(curl -s -b "$JAR" "$B/productos/$SPID/series")"

# Cambio de estado
page=$(curl -s -b "$JAR" "$B/productos/$SPID/series")
UID_=$(id_unidad "$(fila "$page" "356938035643809")" estado)
check "se obtiene el id de la unidad" "num" "$([ -n "$UID_" ] && echo num || echo vacio)"
CSRF=$(printf '%s' "$page" | csrf_from)
curl -s -o /dev/null -b "$JAR" -X POST "$B/productos/$SPID/series/$UID_/estado" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "estado=vendido"
contains "estado actualizado" "chip-vendido" "$(curl -s -b "$JAR" "$B/productos/$SPID/series")"
contains "el stock baja a 0" ">0<" "$(fila "$(curl -s -b "$JAR" "$B/productos/")" "Portátil Serie")"

# Borrado de la unidad
CSRF=$(curl -s -b "$JAR" "$B/productos/$SPID/series" | csrf_from)
curl -s -o /dev/null -b "$JAR" -X POST "$B/productos/$SPID/series/$UID_/eliminar" \
  --data-urlencode "csrf_token=$CSRF"
contains "la unidad desaparece" "Todavía no hay unidades" \
  "$(curl -s -b "$JAR" "$B/productos/$SPID/series")"

echo "== 13. Borrado de productos"
CSRF=$(curl -s -b "$JAR" "$B/productos/" | csrf_from)
curl -s -o /dev/null -b "$JAR" -X POST "$B/productos/$PID/eliminar" \
  --data-urlencode "csrf_token=$CSRF"
CSRF=$(curl -s -b "$JAR" "$B/productos/" | csrf_from)
curl -s -o /dev/null -b "$JAR" -X POST "$B/productos/$SPID/eliminar" \
  --data-urlencode "csrf_token=$CSRF"
body=$(curl -s -b "$JAR" "$B/productos/")
contains "lista vacía de nuevo" "Todavía no hay productos" "$body"
absent "no queda el móvil" "Móvil Prueba 9000" "$body"

echo
echo "Resultado: $PASS correctas, $FAIL fallos"
[ "$FAIL" -eq 0 ]
