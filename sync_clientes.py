#!/usr/bin/env python3
"""Sincronizacion bidireccional de clientes entre Odoo y el ERP dev-auth.

- Odoo -> ERP: partners con customer_rank>0 que no existan en el ERP se crean.
- ERP -> Odoo: clientes del ERP sin partner se crean en Odoo (customer_rank=1).
- Enlaza por DNI/NIE/CIF, correo, telefono y nombre normalizado con reglas de
  compatibilidad para no fusionar personas distintas.
- Para parejas ya enlazadas: rellena solo campos vacios en un sentido u otro
  (no sobrescribe valores con conflictos; los deja reportados).
- Excluye clientes de prueba (Smoke / Prueba / Test).

Uso (dentro de dev-auth-web-1):
    python /tmp/sync_clientes.py --dry-run
    python /tmp/sync_clientes.py
"""
import argparse
import html
import json
import os
import re
import sys
import unicodedata
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone

import pymysql

ODOO_URL = os.environ.get("ODOO_URL", "").strip()
ODOO_DB = os.environ.get("ODOO_DB", "").strip()
ODOO_UID_RAW = os.environ.get("ODOO_UID", "").strip()
ODOO_KEY = os.environ.get("ODOO_API_KEY", "").strip()
if not ODOO_URL or not ODOO_DB or not ODOO_UID_RAW:
    raise SystemExit("Define ODOO_URL, ODOO_DB y ODOO_UID en el entorno.")
if not ODOO_KEY:
    raise SystemExit("Define ODOO_API_KEY (clave API de Odoo) en el entorno.")
try:
    ODOO_UID = int(ODOO_UID_RAW)
except ValueError:
    raise SystemExit("ODOO_UID debe ser un número entero.") from None

PARTICULAS = {"de", "del", "la", "las", "los", "y", "e", "i", "o", "u", "da", "das",
              "do", "dos", "di", "du", "van", "von", "der", "den", "el", "en", "san"}
SOCIEDADES = {"sl", "sa", "slu", "scp", "sc", "sll", "slne", "sb", "scoop", "sat",
              "cb", "scc", "scl", "slp", "srl"}
EXCLUIR_RE = re.compile(r"^(cliente\s+)?(smoke|prueba|test)\b", re.IGNORECASE)

RE_CORREO = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
RE_DNI = re.compile(r"^(\d{8})([A-HJ-NP-TV-Z])$")
RE_NIE = re.compile(r"^([XYZ])(\d{7})([A-HJ-NP-TV-Z])$")
RE_CIF = re.compile(r"^([ABCDEFGHJNPQRSUVW])(\d{7})([0-9A-J])$")
LETRAS = "TRWAGMYFPDXBNJZSQVHLCKE"
CIF_CTRL = "JABCDEFGHI"


# ------------------------------------------------------------------ Odoo
def rpc(model, method, args, kwargs=None):
    payload = {"jsonrpc": "2.0", "method": "call",
               "params": {"service": "object", "method": "execute_kw",
                          "args": [ODOO_DB, ODOO_UID, ODOO_KEY, model, method,
                                   args or [], kwargs or {}]}}
    req = urllib.request.Request(ODOO_URL, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    r = json.load(urllib.request.urlopen(req, timeout=120))
    if "error" in r:
        raise RuntimeError(r["error"]["data"]["message"])
    return r["result"]


# ------------------------------------------------------------------ normalizacion
def sin_tildes(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c))


def tokens(nombre):
    n = sin_tildes(nombre).lower()
    n = re.sub(r"[^a-z0-9\s]", " ", n)
    return {t for t in n.split() if len(t) >= 2 and t not in PARTICULAS}


def clave_nombre(nombre):
    n = sin_tildes(nombre).lower()
    n = re.sub(r"[^a-z0-9\s]", " ", n)
    return " ".join(n.split())


def limpiar_nombre(nombre):
    n = " ".join((nombre or "").split())
    n = re.sub(r"\s*\.\s*(?=\.|$)", "", n).strip(" .")
    if not n:
        return None
    letras = [c for c in n if c.isalpha()]
    if letras:
        modo = "mixed" if (not all(c.isupper() for c in letras)
                           and not all(c.islower() for c in letras)) else "upper"
        partes = []
        for i, w in enumerate(n.split()):
            lw = w.lower()
            if lw in PARTICULAS and i > 0:
                partes.append(lw)
                continue
            if lw.replace(".", "") in SOCIEDADES:
                partes.append(lw.replace(".", "").upper())
                continue
            if modo == "mixed" and any(c.isupper() for c in w):
                partes.append(w)
                continue
            if any(ch.isdigit() for ch in w):
                partes.append(w.upper())
                continue
            if modo == "upper" and w.upper() == w and ("." in w or len(w) <= 3):
                partes.append(w)
                continue
            sub = re.split(r"([\-'’])", w)
            partes.append("".join(
                (p[:1].upper() + p[1:].lower()) if p not in "-'’" else p
                for p in sub))
        n = " ".join(partes)
    return n[:120]


def limpiar_texto_html(v):
    if not v:
        return None
    t = re.sub(r"<[^>]+>", " ", str(v))
    t = html.unescape(t)
    t = " ".join(t.split())
    return t or None


def norm_doc(v):
    if not v:
        return None
    d = re.sub(r"[\s.\-_/]", "", str(v)).upper()
    if d.startswith("ES") and len(d) == 11:
        d = d[2:]
    return d or None


def doc_valido(d):
    if not d:
        return False
    m = RE_DNI.match(d)
    if m:
        return LETRAS[int(m.group(1)) % 23] == m.group(2)
    m = RE_NIE.match(d)
    if m:
        pre = {"X": "0", "Y": "1", "Z": "2"}[m.group(1)]
        return LETRAS[int(pre + m.group(2)) % 23] == m.group(3)
    m = RE_CIF.match(d)
    if m:
        digitos, ctrl = m.group(2), m.group(3)
        pares = sum(int(digitos[i]) for i in (1, 3, 5))
        impares = 0
        for i in (0, 2, 4, 6):
            n = int(digitos[i]) * 2
            impares += (n // 10) + (n % 10)
        nc = (10 - ((pares + impares) % 10)) % 10
        return ctrl == str(nc) or ctrl == CIF_CTRL[nc]
    return False


def es_cif(d):
    return bool(d and RE_CIF.match(d) and doc_valido(d))


def norm_tel(v):
    if not v:
        return None
    d = re.sub(r"\D", "", str(v))
    if not d:
        return None
    if d.startswith("0034"):
        d = d[4:]
    elif d.startswith("34") and len(d) == 11:
        d = d[2:]
    if len(d) == 9 and d[0] in "6789":
        return d
    if len(d) > 9:
        return ("+" + d)[:30]
    return d if len(d) >= 6 else None


def norm_mail(v):
    m = (v or "").strip().lower()
    if not m or len(m) > 120 or " " in m or not RE_CORREO.match(m):
        return None
    return m


def compatibles(a, b):
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return True
    return bool(ta & tb) or ta <= tb or tb <= ta


def compatibles_fuerte(a, b):
    """Dos o mas tokens en comun, o un nombre contenido en el otro."""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return True
    return len(ta & tb) >= 2 or ta <= tb or tb <= ta


def direccion_util(v):
    """True si la direccion aporta algo mas que un codigo postal."""
    return bool(v) and not re.fullmatch(r"\d{4,5}", str(v).strip())


def direccion_odoo(p):
    partes = [x for x in [p.get("street"), p.get("street2")] if x]
    cp_ciudad = " ".join(x for x in [p.get("zip"), p.get("city")] if x)
    if cp_ciudad:
        partes.append(cp_ciudad)
    if not partes:
        return None
    d = ", ".join(" ".join(str(x).split()) for x in partes)[:255]
    if re.fullmatch(r"\d{4,5}", d):
        return None
    return d


def extraer_odoo_id(notas):
    m = re.match(r"Importado de Odoo #(\d+)", notas or "")
    return int(m.group(1)) if m else None


# ------------------------------------------------------------------ BD
def conectar():
    return pymysql.connect(host=os.environ["DB_HOST"], port=int(os.environ.get("DB_PORT", 3306)),
                           user=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"],
                           database=os.environ["DB_NAME"], charset="utf8mb4")


def asegurar_columna(conn):
    with conn.cursor() as cur:
        cur.execute("SHOW COLUMNS FROM clientes LIKE 'odoo_id'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE clientes ADD COLUMN odoo_id INT UNSIGNED NULL DEFAULT NULL, "
                        "ADD UNIQUE KEY uq_clientes_odoo_id (odoo_id)")
            conn.commit()
            return True
    return False


def cargar_erp(conn, hay_columna):
    cols = "id, nombre, direccion, dni, telefono, correo, acepta_comunicaciones, notas_internas, updated_at"
    if hay_columna:
        cols += ", odoo_id"
    with conn.cursor(pymysql.cursors.DictCursor) as cur:
        cur.execute(f"SELECT {cols} FROM clientes")
        return cur.fetchall()


def cargar_odoo():
    campos = ["name", "vat", "street", "street2", "zip", "city", "phone", "email",
              "comment", "customer_rank", "is_company", "parent_id", "active"]
    return rpc("res.partner", "search_read", [[["active", "=", True]], campos],
               {"order": "id"})


# ------------------------------------------------------------------ enlace
def puntuar(erp, od):
    """Devuelve (puntuacion, motivo) o (0, None) si no se consideran la misma ficha."""
    e_dni = norm_doc(erp.get("dni"))
    o_dni = norm_doc(od.get("vat"))
    e_mail = norm_mail(erp.get("correo"))
    o_mail = norm_mail(od.get("email"))
    e_tel = norm_tel(erp.get("telefono"))
    o_tel = norm_tel(od.get("phone"))
    same_nombre = clave_nombre(erp.get("nombre")) == clave_nombre(od.get("name"))
    comp = compatibles(erp.get("nombre") or "", od.get("name") or "")
    comp_f = compatibles_fuerte(erp.get("nombre") or "", od.get("name") or "")

    dni_eq = bool(e_dni and o_dni and e_dni == o_dni)
    mail_eq = bool(e_mail and o_mail and e_mail == o_mail)
    tel_eq = bool(e_tel and o_tel and e_tel == o_tel)
    dni_conf = bool(e_dni and o_dni and not dni_eq)
    mail_conf = bool(e_mail and o_mail and not mail_eq)
    tel_conf = bool(e_tel and o_tel and not tel_eq)

    if dni_eq:
        return 100, "DNI"
    if mail_eq and tel_eq:
        return 60, "correo+telefono"
    if mail_eq and comp_f:
        return 40, "correo+nombre"
    if tel_eq and comp_f:
        return 40, "telefono+nombre"
    if same_nombre and not (dni_conf or mail_conf or tel_conf):
        return 20, "nombre"
    if comp and mail_eq and not (dni_conf or tel_conf):
        return 15, "correo+nombre debil"
    if comp and tel_eq and not (dni_conf or mail_conf):
        return 15, "telefono+nombre debil"
    return 0, None


def construir_indices(partners):
    for p in partners:
        p["_dni"] = norm_doc(p.get("vat"))
        p["_mail"] = norm_mail(p.get("email"))
        p["_tel"] = norm_tel(p.get("phone"))
        p["_nom"] = clave_nombre(p.get("name"))
    idx = defaultdict(set)
    for p in partners:
        if p["_dni"]:
            idx[("dni", p["_dni"])].add(p["id"])
        if p["_mail"]:
            idx[("mail", p["_mail"])].add(p["id"])
        if p["_tel"]:
            idx[("tel", p["_tel"])].add(p["id"])
        if p["_nom"]:
            idx[("nom", p["_nom"])].add(p["id"])
    return idx


def indexar_fila(erp_idx, i, r):
    for k, v in (("dni", norm_doc(r.get("dni"))), ("mail", norm_mail(r.get("correo"))),
                 ("tel", norm_tel(r.get("telefono"))), ("nom", clave_nombre(r.get("nombre")))):
        if v:
            erp_idx[(k, v)].add(i)


def indice_erp(erp):
    idx = defaultdict(set)
    for i, r in enumerate(erp):
        indexar_fila(idx, i, r)
    return idx


def mejor_erp(p, erp, erp_idx):
    """Mejor ficha del ERP que corresponde a un partner de Odoo (indice o None)."""
    pseudo = {"dni": p.get("vat"), "correo": p.get("email"),
              "telefono": p.get("phone"), "nombre": p.get("name")}
    mejor = None
    for i in candidatos(erp_idx, pseudo):
        sc, motivo = puntuar(erp[i], p)
        if sc and (mejor is None or sc > mejor[0]):
            mejor = (sc, i, motivo)
    return mejor


def candidatos(idx, erp):
    ids = set()
    for k, v in (("dni", norm_doc(erp.get("dni"))), ("mail", norm_mail(erp.get("correo"))),
                 ("tel", norm_tel(erp.get("telefono"))), ("nom", clave_nombre(erp.get("nombre")))):
        if v:
            ids |= idx.get((k, v), set())
    return ids


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    conn = conectar()
    hay_columna = True
    with conn.cursor() as cur:
        cur.execute("SHOW COLUMNS FROM clientes LIKE 'odoo_id'")
        hay_columna = bool(cur.fetchone())
    if not hay_columna and not args.dry_run:
        asegurar_columna(conn)
        hay_columna = True

    erp = cargar_erp(conn, hay_columna)
    partners = cargar_odoo()
    by_id = {p["id"]: p for p in partners}
    idx = construir_indices(partners)
    print(f"ERP: {len(erp)} clientes | Odoo: {len(partners)} partners ({sum(1 for p in partners if (p.get('customer_rank') or 0) > 0)} clientes)")

    ahora = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    acciones = {"enlazados": 0, "creados_erp": 0, "creados_odoo": 0,
                "omitidos_odoo": 0, "rellenos_erp": 0, "rellenos_odoo": 0,
                "conflictos": 0, "excluidos": 0, "posibles_duplicados": 0}
    pendientes = []

    # 1) backfill odoo_id desde notas_internas
    vistos = set()
    rellenados = 0
    with conn.cursor() as cur:
        for r in erp:
            if r.get("odoo_id"):
                r["_oid"] = r["odoo_id"] if r["odoo_id"] in by_id else None
                vistos.add(r["odoo_id"])
            else:
                oid = extraer_odoo_id(r.get("notas_internas"))
                if oid and oid in by_id and oid not in vistos:
                    r["_oid"] = oid
                    vistos.add(oid)
                    rellenados += 1
                    if not args.dry_run:
                        cur.execute("UPDATE clientes SET odoo_id=%s WHERE id=%s", (oid, r["id"]))
                else:
                    r["_oid"] = None
        if not args.dry_run:
            conn.commit()
    if rellenados:
        print(f"  odoo_id rellenado desde notas: {rellenados} fichas")

    # excluir pruebas solo si no estan ya enlazados
    for r in erp:
        r["_excluido"] = bool(EXCLUIR_RE.match(r["nombre"] or "")) and r["_oid"] is None

    # 2) enlazar los que no tienen odoo_id
    usados = {r["_oid"] for r in erp if r["_oid"]}
    avisos = []
    for r in erp:
        if r["_oid"] or r["_excluido"]:
            continue
        candidatos_ids = candidatos(idx, r)
        mejor, motivo = None, None
        for cid in candidatos_ids:
            p = by_id[cid]
            sc, m = puntuar(r, p)
            if sc and (mejor is None or sc > mejor[0]
                       or (sc == mejor[0] and (p.get("customer_rank") or 0) > (by_id[mejor[1]].get("customer_rank") or 0))):
                mejor = (sc, cid, m)
        if mejor and mejor[0] == 15:
            avisos.append((r, by_id[mejor[1]], mejor[2]))
            continue
        if mejor and mejor[0] >= 20 and mejor[1] not in usados:
            r["_oid"] = mejor[1]
            r["_motivo"] = mejor[2]
            usados.add(mejor[1])
            acciones["enlazados"] += 1
            print(f"  enlazar ERP #{r['id']} {r['nombre']!r} <-> Odoo #{mejor[1]} {by_id[mejor[1]]['name']!r} ({mejor[2]})")
            if not args.dry_run:
                with conn.cursor() as cur:
                    cur.execute("UPDATE clientes SET odoo_id=%s WHERE id=%s", (mejor[1], r["id"]))
                # Sin este commit el enlace se perdía al cerrar la conexión.
                conn.commit()
            r["odoo_id"] = mejor[1]

    # 3) Odoo -> ERP: clientes nuevos
    erp_idx = indice_erp(erp)
    for p in partners:
        if (p.get("customer_rank") or 0) <= 0 or p["id"] in usados:
            continue
        previo = mejor_erp(p, erp, erp_idx)
        if previo and previo[0] >= 20:
            fila = erp[previo[1]]
            if fila.get("_oid") is None and not fila["_excluido"]:
                fila["_oid"] = p["id"]
                acciones["enlazados"] += 1
                print(f"  enlazar Odoo #{p['id']} {p['name']!r} <-> ERP #{fila['id']} {fila['nombre']!r} ({previo[2]})")
                if not args.dry_run:
                    with conn.cursor() as cur:
                        cur.execute("UPDATE clientes SET odoo_id=%s WHERE id=%s", (p["id"], fila["id"]))
                    conn.commit()
                usados.add(p["id"])
            else:
                acciones["omitidos_odoo"] += 1
            continue
        nombre = limpiar_nombre(p.get("name"))
        if not nombre:
            print(f"  ! Odoo #{p['id']} sin nombre valido, se omite")
            continue
        dni = norm_doc(p.get("vat"))
        notas = [f"Importado de Odoo #{p['id']}"]
        if dni and not doc_valido(dni):
            notas.append(f"NIF en Odoo: {p['vat']} (no valido)")
            dni = None
        mail_raw = (p.get("email") or "").strip()
        mail = norm_mail(mail_raw)
        if mail_raw and not mail:
            notas.append(f"Correo en Odoo: {mail_raw} (no valido)")
        tel_raw = (p.get("phone") or "").strip()
        tel = norm_tel(tel_raw)
        if tel_raw and not tel:
            notas.append(f"Telefono en Odoo: {tel_raw}")
        comentario = limpiar_texto_html(p.get("comment"))
        if comentario:
            notas.append(comentario)
        fila = {"nombre": nombre, "direccion": direccion_odoo(p), "dni": dni,
                "telefono": tel, "correo": mail, "notas": " | ".join(notas)[:1500],
                "odoo_id": p["id"]}
        acciones["creados_erp"] += 1
        print(f"  + Odoo -> ERP #{p['id']} {p['name']!r} => {nombre!r}")
        if not args.dry_run:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO clientes (nombre,direccion,dni,telefono,correo,"
                            "acepta_comunicaciones,notas_internas,odoo_id,created_at,updated_at) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            (fila["nombre"], fila["direccion"], fila["dni"], fila["telefono"],
                             fila["correo"], 1, fila["notas"], fila["odoo_id"], ahora, ahora))
                fila["id"] = cur.lastrowid
                conn.commit()
            fila["_oid"] = p["id"]
            fila["_excluido"] = False
            erp.append(fila)
            indexar_fila(erp_idx, len(erp) - 1, fila)
        usados.add(p["id"])

    # 4) ERP -> Odoo: clientes nuevos
    for r in erp:
        if r["_oid"] or r["_excluido"]:
            if r["_excluido"]:
                acciones["excluidos"] += 1
            continue
        vals = {"name": r["nombre"], "customer_rank": 1}
        if r.get("dni") and doc_valido(r["dni"]):
            vals["vat"] = r["dni"]
            vals["is_company"] = es_cif(r["dni"])
        if r.get("telefono"):
            vals["phone"] = r["telefono"]
        if r.get("correo"):
            vals["email"] = r["correo"]
        if r.get("direccion"):
            vals["street"] = r["direccion"]
        vals["comment"] = f"Creado desde ERP dev-auth (cliente #{r['id']})"
        acciones["creados_odoo"] += 1
        print(f"  + ERP #{r['id']} {r['nombre']!r} -> Odoo")
        if not args.dry_run:
            nuevo_id = rpc("res.partner", "create", [vals])
            with conn.cursor() as cur:
                cur.execute("UPDATE clientes SET odoo_id=%s WHERE id=%s", (nuevo_id, r["id"]))
            conn.commit()
            r["_oid"] = nuevo_id
            nuevo = {"id": nuevo_id, "name": vals["name"], "vat": vals.get("vat"),
                     "phone": vals.get("phone"), "email": vals.get("email"),
                     "street": vals.get("street"), "street2": None, "zip": None,
                     "city": None, "comment": vals.get("comment"),
                     "customer_rank": 1, "is_company": vals.get("is_company", False),
                     "parent_id": False, "active": True}
            by_id[nuevo_id] = nuevo
            for k, v in (("dni", norm_doc(nuevo["vat"])), ("mail", norm_mail(nuevo["email"])),
                         ("tel", norm_tel(nuevo["phone"])), ("nom", clave_nombre(nuevo["name"]))):
                if v:
                    idx[(k, v)].add(nuevo_id)

    # 5) rellenar huecos en parejas enlazadas (sin sobrescribir)
    for r in erp:
        oid = r["_oid"]
        if not oid:
            continue
        p = by_id.get(oid)
        if not p:
            continue
        # Odoo -> ERP
        sets, vals, cambios = [], [], []
        if not r.get("dni") and p.get("vat") and doc_valido(norm_doc(p["vat"])):
            sets.append("dni=%s"); vals.append(norm_doc(p["vat"])); cambios.append("dni")
        if not r.get("telefono") and norm_tel(p.get("phone")):
            sets.append("telefono=%s"); vals.append(norm_tel(p.get("phone"))); cambios.append("telefono")
        if not r.get("correo") and norm_mail(p.get("email")):
            sets.append("correo=%s"); vals.append(norm_mail(p.get("email"))); cambios.append("correo")
        if not r.get("direccion") and direccion_odoo(p):
            sets.append("direccion=%s"); vals.append(direccion_odoo(p)); cambios.append("direccion")
        if sets:
            acciones["rellenos_erp"] += 1
            print(f"  ~ Odoo -> ERP #{r['id']} {r['nombre']!r}: rellena {', '.join(cambios)}")
            if not args.dry_run:
                sets.append("updated_at=%s"); vals.append(ahora); vals.append(r["id"])
                with conn.cursor() as cur:
                    cur.execute(f"UPDATE clientes SET {', '.join(sets)} WHERE id=%s", vals)
                conn.commit()

        # ERP -> Odoo
        wvals = {}
        if not norm_doc(p.get("vat")) and r.get("dni") and doc_valido(r["dni"]):
            wvals["vat"] = r["dni"]
        if not norm_tel(p.get("phone")) and r.get("telefono") and norm_tel(r["telefono"]):
            wvals["phone"] = r["telefono"]
        if not norm_mail(p.get("email")) and r.get("correo") and norm_mail(r["correo"]):
            wvals["email"] = r["correo"]
        if not direccion_odoo(p) and direccion_util(r.get("direccion")):
            wvals["street"] = r["direccion"]
        if wvals:
            acciones["rellenos_odoo"] += 1
            print(f"  ~ ERP -> Odoo #{oid} {p['name']!r}: rellena {', '.join(wvals)}")
            if not args.dry_run:
                rpc("res.partner", "write", [[oid], wvals])

    # 6) informar conflictos (solo lectura)
    for r in erp:
        oid = r["_oid"]
        if not oid:
            continue
        p = by_id.get(oid)
        if not p:
            continue
        difs = []
        if norm_doc(r.get("dni")) and norm_doc(p.get("vat")) and norm_doc(r.get("dni")) != norm_doc(p.get("vat")):
            difs.append(f"dni {r['dni']} != {p['vat']}")
        if norm_mail(r.get("correo")) and norm_mail(p.get("email")) and norm_mail(r["correo"]) != norm_mail(p["email"]):
            difs.append(f"email {r['correo']} != {p['email']}")
        if norm_tel(r.get("telefono")) and norm_tel(p.get("phone")) and norm_tel(r["telefono"]) != norm_tel(p["phone"]):
            difs.append(f"tel {r['telefono']} != {p['phone']}")
        if difs:
            acciones["conflictos"] += 1
            print(f"  ! conflicto ERP #{r['id']} / Odoo #{oid} ({r['nombre']}): {'; '.join(difs)}")

    for r, p, motivo in avisos:
        acciones["posibles_duplicados"] += 1
        print(f"  ? posible duplicado: ERP #{r['id']} {r['nombre']!r} ~ Odoo #{p['id']} {p['name']!r} ({motivo}) - sin enlazar")

    print("\n== RESUMEN ==" + (" (DRY-RUN, sin escribir)" if args.dry_run else ""))
    for k, v in acciones.items():
        print(f"  {k}: {v}")
    conn.close()


if __name__ == "__main__":
    main()
