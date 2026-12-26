#!/usr/bin/env bash
# Prueba de humo del flujo de autenticación de dev-auth.
#
# Uso:  BASE_URL=http://localhost:8000 bash tests/smoke.sh
#
# IMPORTANTE: ejecutar contra una instancia recién arrancada. El limitador de
# intentos fallidos es por IP y vive en memoria durante LOGIN_RATE_WINDOW
# segundos (300 por defecto); si repites la prueba antes de tiempo, la sección 4
# recibirá 429 en lugar de 401.
set -u
: "${ADMIN_PASSWORD:?Define ADMIN_PASSWORD (contraseña del usuario admin de la instancia de pruebas)}"
B="${BASE_URL:-http://127.0.0.1:8000}"
JAR="$(mktemp)"
RLJAR="$(mktemp)"
trap 'rm -f "$JAR" "$RLJAR"' EXIT
rm -f "$JAR"
PASS=0
FAIL=0

check() { # check "descripción" "esperado" "obtenido"
  if [ "$2" = "$3" ]; then
    PASS=$((PASS+1)); echo "  OK   $1"
  else
    FAIL=$((FAIL+1)); echo "  FALLO $1 — esperado [$2] obtenido [$3]"
  fi
}

contains() { # contains "descripción" "aguja" "pajarera"
  case "$3" in
    *"$2"*) PASS=$((PASS+1)); echo "  OK   $1" ;;
    *) FAIL=$((FAIL+1)); echo "  FALLO $1 — no se encontró [$2]" ;;
  esac
}

csrf_from() { grep -o 'name="csrf_token" value="[^"]*"' | head -1 | sed 's/.*value="//;s/"$//'; }

echo "== 1. Salud del servicio"
code=$(curl -s -o /dev/null -w '%{http_code}' "$B/healthz")
check "/healthz responde 200" "200" "$code"

echo "== 2. Index sin sesión"
out=$(curl -s -i "$B/")
code=$(printf '%s' "$out" | head -1 | awk '{print $2}')
loc=$(printf '%s' "$out" | grep -i '^location:' | tr -d '\r' | awk '{print $2}')
check "GET / sin cookie redirige 302" "302" "$code"
check "redirige a /login" "/login?next=/" "$loc"

echo "== 3. Página de login"
body=$(curl -s -c "$JAR" "$B/login")
code=$(curl -s -o /dev/null -w '%{http_code}' -c "$JAR" "$B/login")
check "GET /login responde 200" "200" "$code"
contains "muestra el formulario de usuario/contraseña" 'name="username"' "$body"
contains "muestra el campo de contraseña" 'type="password"' "$body"
CSRF=$(printf '%s' "$body" | csrf_from)
check "el formulario incluye token CSRF" "67" "${#CSRF}"

echo "== 4. Login con contraseña incorrecta"
out=$(curl -s -i -b "$JAR" -c "$JAR" -X POST "$B/login" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "username=admin" \
  --data-urlencode "password=esto-no-es")
code=$(printf '%s' "$out" | head -1 | awk '{print $2}')
check "devuelve 401" "401" "$code"
contains "avisa del error" "Usuario o contraseña incorrectos." "$(printf '%s' "$out")"
if printf '%s' "$out" | grep -qi '^set-cookie: devauth_session='; then
  FAIL=$((FAIL+1)); echo "  FALLO Set-Cookie inesperado en login fallido"
else
  PASS=$((PASS+1)); echo "  OK   no envía cookie de sesión en login fallido"
fi

echo "== 5. Login sin token CSRF"
code=$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" -X POST "$B/login" \
  --data-urlencode "username=admin" --data-urlencode "password=$ADMIN_PASSWORD")
check "devuelve 400" "400" "$code"

echo "== 6. Login correcto"
CSRF=$(curl -s -c "$JAR" "$B/login" | csrf_from)
out=$(curl -s -i -c "$JAR" -X POST "$B/login" \
  --data-urlencode "csrf_token=$CSRF" \
  --data-urlencode "username=admin" \
  --data-urlencode "password=$ADMIN_PASSWORD")
code=$(printf '%s' "$out" | head -1 | awk '{print $2}')
loc=$(printf '%s' "$out" | grep -i '^location:' | tr -d '\r' | awk '{print $2}')
cookie=$(printf '%s' "$out" | grep -i '^set-cookie: devauth_session=' | tr -d '\r')
check "devuelve 302" "302" "$code"
check "redirige al index" "/" "$loc"
contains "cookie con Max-Age de 7 días (604800)" "Max-Age=604800" "$cookie"
contains "cookie marcada HttpOnly" "HttpOnly" "$cookie"
contains "cookie SameSite=Lax" "SameSite=Lax" "$cookie"
if printf '%s' "$cookie" | grep -qi 'secure'; then
  FAIL=$((FAIL+1)); echo "  FALLO la cookie no debe llevar Secure en HTTP"
else
  PASS=$((PASS+1)); echo "  OK   la cookie no lleva Secure (entorno HTTP)"
fi

echo "== 7. Index con sesión"
out=$(curl -s -i -b "$JAR" "$B/")
code=$(printf '%s' "$out" | head -1 | awk '{print $2}')
body=$(printf '%s' "$out" | tail -n +1)
check "GET / con cookie responde 200" "200" "$code"
contains "mensaje de login correcto" "Has iniciado sesión correctamente" "$body"
contains "saluda al usuario" "Hola, admin" "$body"
contains "Cache-Control no-store" "cache-control: no-store" "$(printf '%s' "$out" | grep -i '^cache-control' | tr -d '\r' | tr '[:upper:]' '[:lower:]')"
contains "X-Content-Type-Options" "x-content-type-options: nosniff" "$(printf '%s' "$out" | grep -i '^x-content-type-options' | tr -d '\r' | tr '[:upper:]' '[:lower:]')"
contains "X-Frame-Options DENY" "x-frame-options: deny" "$(printf '%s' "$out" | grep -i '^x-frame-options' | tr -d '\r' | tr '[:upper:]' '[:lower:]')"
CSRF_LOGOUT=$(printf '%s' "$body" | csrf_from)

echo "== 8. Cerrar sesión"
out=$(curl -s -i -b "$JAR" -c "$JAR" -X POST "$B/logout" --data-urlencode "csrf_token=$CSRF_LOGOUT")
code=$(printf '%s' "$out" | head -1 | awk '{print $2}')
loc=$(printf '%s' "$out" | grep -i '^location:' | tr -d '\r' | awk '{print $2}')
check "POST /logout redirige 302" "302" "$code"
check "vuelve a /login" "/login" "$loc"
contains "borra la cookie" "devauth_session=;" "$(printf '%s' "$out" | grep -i '^set-cookie:' | tr -d '\r')"
code=$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" "$B/")
check "tras logout / vuelve a redirigir 302" "302" "$code"

echo "== 9. Token de sesión inválido (robo simulado)"
code=$(curl -s -o /dev/null -w '%{http_code}' -H "Cookie: devauth_session=token-falsito" "$B/")
check "cookie falsa no da acceso (302)" "302" "$code"

echo "== 10. Límite de intentos (fuerza bruta)"
lim=5
codes=""
for i in $(seq 1 $((lim+1))); do
  CSRF=$(curl -s -c "$RLJAR" "$B/login" | csrf_from)
  c=$(curl -s -o /dev/null -w '%{http_code}' -b "$RLJAR" -X POST "$B/login" \
    --data-urlencode "csrf_token=$CSRF" \
    --data-urlencode "username=admin" --data-urlencode "password=falsa-$i")
  codes="$codes $c"
done
echo "  códigos:$codes"
last=$(printf '%s' "$codes" | awk '{print $NF}')
check "tras $lim fallos consecutivos devuelve 429" "429" "$last"
retry=$(curl -s -D - -o /dev/null -b "$RLJAR" -X POST "$B/login" \
  --data-urlencode "csrf_token=$(curl -s -c "$RLJAR" "$B/login" | csrf_from)" \
  --data-urlencode "username=admin" --data-urlencode "password=x" | grep -i '^retry-after:' | tr -d '\r')
contains "incluye cabecera Retry-After" "retry-after" "$(printf '%s' "$retry" | tr '[:upper:]' '[:lower:]')"

echo
echo "Resultado: $PASS correctas, $FAIL fallos"
[ "$FAIL" -eq 0 ]
