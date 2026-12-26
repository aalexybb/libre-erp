#!/usr/bin/env bash
# Prueba de humo del módulo Clientes (alta, listado, edición y borrado).
#
# Uso:  BASE_URL=http://localhost:8000 bash tests/smoke_clientes.sh
# Aviso: debe ejecutarse con el limitador de login limpio (contenedor recién
# arrancado o más de LOGIN_RATE_WINDOW segundos desde el último fallo).
set -u
: "${ADMIN_PASSWORD:?Define ADMIN_PASSWORD (contraseña del usuario admin de la instancia de pruebas)}"
B="${BASE_URL:-http://127.0.0.1:8000}"
JAR="$(mktemp)"
trap 'rm -f "$JAR"' EXIT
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
csrf_from() { grep -o 'name="csrf_token" value="[^"]*"' | head -1 | sed 's/.*value="//;s/"$//'; }
code_of()   { printf '%s' "$1" | head -1 | awk '{print $2}'; }
loc_of()    { printf '%s' "$1" | grep -i '^location:' | tr -d '\r' | awk '{print $2}'; }

echo "== 1. Acceso sin sesión"
out=$(curl -s -i "$B/clientes/")
check "GET /clientes/ redirige 302" "302" "$(code_of "$out")"
check "redirige al login con next" "/login?next=/clientes/" "$(loc_of "$out")"

echo "== 2. Login"
CSRF=$(curl -s -c "$JAR" "$B/login" | csrf_from)
out=$(curl -s -i -c "$JAR" -X POST "$B/login" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "username=admin" --data-urlencode "password=$ADMIN_PASSWORD")
check "login OK (302)" "302" "$(code_of "$out")"

echo "== 2.5 Limpieza previa (para que el test sea repetible)"
for _ in 1 2 3 4 5 6 7 8 9 10; do
  ids=$(curl -s -b "$JAR" "$B/clientes/" \
    | grep -o '/clientes/[0-9]*/eliminar' | sed 's#/clientes/##;s#/eliminar##' | sort -u)
  [ -z "$ids" ] && break
  for cid in $ids; do
    CSRF=$(curl -s -b "$JAR" "$B/clientes/" | csrf_from)
    curl -s -o /dev/null -b "$JAR" -X POST "$B/clientes/$cid/eliminar" \
      --data-urlencode "csrf_token=$CSRF"
  done
done
restan=$(curl -s -b "$JAR" "$B/clientes/" | grep -c '/clientes/[0-9]*/eliminar')
check "la lista queda vacía antes de empezar" "0" "$restan"

echo "== 3. Lista vacía"
check "GET /clientes/ 200" "200" "$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" "$B/clientes/")"
body=$(curl -s -b "$JAR" "$B/clientes/")
contains "estado vacío visible" "Todavía no hay clientes" "$body"
contains "botón de alta" "Nuevo cliente" "$body"

echo "== 4. Alta válida"
CSRF=$(curl -s -b "$JAR" -c "$JAR" "$B/clientes/nuevo" | csrf_from)
if [ "${#CSRF}" -ge 40 ]; then PASS=$((PASS+1)); echo "  OK   formulario de alta con CSRF"
else FAIL=$((FAIL+1)); echo "  FALLO CSRF ausente (longitud ${#CSRF})"; fi
out=$(curl -s -i -b "$JAR" -c "$JAR" -X POST "$B/clientes/nuevo" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "nombre=Cliente de Prueba" \
  --data-urlencode "dni=12345678Z" \
  --data-urlencode "telefono=600000001" \
  --data-urlencode "correo=prueba@example.com" \
  --data-urlencode "direccion=Calle Mayor 1, 2ºB" \
  --data-urlencode "notas_internas=No llamar por la mañana")
check "alta → 302" "302" "$(code_of "$out")"
check "redirige a la lista" "/clientes/" "$(loc_of "$out")"
body=$(curl -s -b "$JAR" "$B/clientes/")
contains "el cliente aparece en la lista" "Cliente de Prueba" "$body"
contains "muestra el DNI" "12345678Z" "$body"
contains "muestra el teléfono" "600000001" "$body"
contains "muestra el correo" "prueba@example.com" "$body"
contains "muestra la dirección" "Calle Mayor 1" "$body"
contains "comunicaciones por defecto: chip Sí" "chip-on" "$body"
contains "contador de clientes" "1 cliente" "$body"

echo "== 5. Alta inválida (sin nombre)"
CSRF=$(curl -s -b "$JAR" -c "$JAR" "$B/clientes/nuevo" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/clientes/nuevo" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "nombre=")
check "devuelve 422" "422" "$(code_of "$out")"
contains "avisa de que el nombre es obligatorio" "El nombre es obligatorio" "$out"
CSRF=$(curl -s -b "$JAR" -c "$JAR" "$B/clientes/nuevo" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/clientes/nuevo" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "nombre=Correo Malo" \
  --data-urlencode "correo=no-es-un-correo")
check "correo inválido → 422" "422" "$(code_of "$out")"
contains "avisa del correo" "El correo no parece válido" "$out"

echo "== 6. Desmarcar comunicaciones"
CSRF=$(curl -s -b "$JAR" -c "$JAR" "$B/clientes/nuevo" | csrf_from)
curl -s -o /dev/null -b "$JAR" -X POST "$B/clientes/nuevo" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "nombre=Sin Comunicaciones" \
  --data-urlencode "acepta_comunicaciones=0"
body=$(curl -s -b "$JAR" "$B/clientes/")
contains "aparece el segundo cliente" "Sin Comunicaciones" "$body"
contains "chip desmarcado (No)" "chip-off" "$body"

echo "== 7. Edición"
CSRF=$(curl -s -b "$JAR" -c "$JAR" "$B/clientes/nuevo" | csrf_from)
curl -s -o /dev/null -b "$JAR" -X POST "$B/clientes/nuevo" \
  --data-urlencode "csrf_token=$CSRF" --data-urlencode "nombre=Editable SL"
# Se busca por nombre para no depender del orden de la tabla.
id=$(curl -s -b "$JAR" "$B/clientes/?q=Editable" \
  | grep -o '/clientes/[0-9]*/editar' | head -1 | sed 's#/clientes/##;s#/editar##')
check "se puede recuperar el id del cliente" "num" "$([ -n "$id" ] && echo num || echo vacio)"
page=$(curl -s -b "$JAR" "$B/clientes/$id/editar")
contains "formulario precargado con el nombre" 'value="Editable SL"' "$page"
if printf '%s' "$page" | tr -d '\n' | grep -q 'name="acepta_comunicaciones" value="1"[ ]*checked'; then
  PASS=$((PASS+1)); echo "  OK   checkbox de comunicaciones marcado por defecto"
else
  FAIL=$((FAIL+1)); echo "  FALLO checkbox de comunicaciones sin marcar en el formulario"
fi
CSRF=$(printf '%s' "$page" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/clientes/$id/editar" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "nombre=Editable SL" \
  --data-urlencode "telefono=611222333" \
  --data-urlencode "acepta_comunicaciones=1")
check "edición → 302" "302" "$(code_of "$out")"
body=$(curl -s -b "$JAR" "$B/clientes/")
contains "guarda el teléfono nuevo" "611222333" "$body"

echo "== 8. Edición sin CSRF (se rechaza)"
page=$(curl -s -b "$JAR" "$B/clientes/$id/editar")
before=$(curl -s -b "$JAR" "$B/clientes/" | grep -c '611222333')
curl -s -o /dev/null -b "$JAR" -X POST "$B/clientes/$id/editar" \
  --data-urlencode "nombre=Hackeado" --data-urlencode "telefono=000000000"
after=$(curl -s -b "$JAR" "$B/clientes/" | grep -c '611222333')
check "sin token no se guarda nada" "$before" "$after"
absent "el nombre no cambió" "Hackeado" "$(curl -s -b "$JAR" "$B/clientes/")"

echo "== 9. Búsqueda"
body=$(curl -s -b "$JAR" "$B/clientes/?q=Editable")
contains "filtra por nombre" "Editable SL" "$body"
absent "oculta al resto" "Sin Comunicaciones" "$body"
body=$(curl -s -b "$JAR" "$B/clientes/?q=no-existe-estoooo")
contains "sin resultados" "No hay clientes que coincidan" "$body"

echo "== 10. Borrado"
CSRF=$(curl -s -b "$JAR" "$B/clientes/" | csrf_from)
out=$(curl -s -i -b "$JAR" -X POST "$B/clientes/$id/eliminar" \
  --data-urlencode "csrf_token=$CSRF")
check "borrado → 302" "302" "$(code_of "$out")"
absent "desaparece de la lista" "Editable SL" "$(curl -s -b "$JAR" "$B/clientes/")"
body=$(curl -s -b "$JAR" "$B/clientes/")
contains "sigue el resto" "Sin Comunicaciones" "$body"

echo
echo "Resultado: $PASS correctas, $FAIL fallos"
[ "$FAIL" -eq 0 ]
