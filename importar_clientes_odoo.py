#!/usr/bin/env python3
"""Importa clientes de Odoo al ERP dev-auth, con deduplicacion.

Uso (dentro del contenedor dev-auth-web-1):
    docker cp importar_clientes_odoo.py dev-auth-web-1:/tmp/
    docker exec -e ODOO_API_KEY=<clave> dev-auth-web-1 \
        python /tmp/importar_clientes_odoo.py --dry-run
    docker exec -e ODOO_API_KEY=<clave> dev-auth-web-1 \
        python /tmp/importar_clientes_odoo.py --acepta 0

Dedupe: NIF valido, correo, telefono y nombre normalizado, con comprobacion
de compatibilidad de nombres para no fusionar personas distintas.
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

FIELDS = ["name", "vat", "street", "street2", "zip", "city", "phone", "email",
          "comment", "parent_id", "customer_rank", "is_company", "type", "country_id"]

PARTICULAS = {"de", "del", "la", "las", "los", "y", "e", "i", "o", "u", "da", "das",
              "do", "dos", "di", "du", "van", "von", "der", "den", "el", "en", "san"}
SOCIEDADES = {"sl", "sa", "slu", "scp", "sc", "sll", "slne", "sb", "scoop", "sat",
              "cb", "scc", "scl", "slp", "srl"}

RE_CORREO = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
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
        raise SystemExit("Odoo: " + r["error"]["data"]["message"])
    return r["result"]


# ------------------------------------------------------------------ texto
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
            if lw in SOCIEDADES:
                partes.append(lw.upper())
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


# ------------------------------------------------------------------ documentos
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


# ------------------------------------------------------------------ utilidades
def compatibles(a, b):
    """Los nombres no se contradicen: comparten algun token o uno es subconjunto."""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return True
    return bool(ta & tb) or ta <= tb or tb <= ta


class UF:
    def __init__(self):
        self.p = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--acepta", type=int, default=0, choices=[0, 1])
    ap.add_argument("--update", action="store_true",
                    help="rellena campos vacios de clientes que ya existen")
    args = ap.parse_args()

    print("== descargando clientes de Odoo ==")
    filas = rpc("res.partner", "search_read",
                [[["customer_rank", ">", 0]], FIELDS],
                {"order": "id"})
    print(f"partners con customer_rank>0: {len(filas)}")

    # 1) hijos -> padres (no crear ficha aparte)
    por_id = {f["id"]: f for f in filas}
    hijos = 0
    for f in sorted(filas, key=lambda x: -x["id"]):
        pid = f["parent_id"][0] if f.get("parent_id") else None
        if pid and pid in por_id and pid != f["id"]:
            padre = por_id[pid]
            for campo in ("phone", "email", "street", "street2", "zip", "city"):
                if not padre.get(campo) and f.get(campo):
                    padre[campo] = f[campo]
            if not padre.get("comment") and f.get("comment"):
                padre["comment"] = f["comment"]
            padre["_ids"] = padre.get("_ids", [padre["id"]]) + [f["id"]]
            del por_id[f["id"]]
            hijos += 1
    print(f"direcciones hijas absorbidas: {hijos}")

    # 2) normalizar
    regs, descartes = [], defaultdict(int)
    for f in sorted(por_id.values(), key=lambda x: x["id"]):
        nombre = limpiar_nombre(f.get("name"))
        if not nombre:
            descartes["sin nombre"] += 1
            continue
        mail_raw = (f.get("email") or "").strip()
        tel_raw = (f.get("phone") or "").strip()
        notas = []
        dni = norm_doc(f.get("vat"))
        if dni and not doc_valido(dni):
            notas.append(f"NIF en Odoo: {f['vat']} (no valido)")
            dni = None
        mail = norm_mail(mail_raw)
        if mail_raw and not mail:
            notas.append(f"Correo en Odoo: {mail_raw} (no valido)")
        tel = norm_tel(tel_raw)
        if tel_raw and not tel:
            notas.append(f"Telefono en Odoo: {tel_raw}")
        direccion = None
        partes = [p for p in [f.get("street"), f.get("street2")] if p]
        cp_ciudad = " ".join(p for p in [f.get("zip"), f.get("city")] if p)
        if cp_ciudad:
            partes.append(cp_ciudad)
        if partes:
            direccion = ", ".join(" ".join(str(p).split()) for p in partes)[:255]
            if re.fullmatch(r"\d{4,5}", direccion):
                direccion = None
        comentario = limpiar_texto_html(f.get("comment"))
        ids = f.get("_ids", [f["id"]])
        cabecera = "Importado de Odoo #" + ",#".join(str(i) for i in ids)
        if comentario:
            cabecera += " | " + comentario
        if notas:
            cabecera += " | " + "; ".join(notas)
        regs.append({
            "odoo_id": min(ids),
            "nombre": nombre,
            "direccion": direccion,
            "dni": dni,
            "telefono": tel,
            "correo": mail,
            "notas": cabecera[:1500],
            "rank": f.get("customer_rank") or 0,
            "vacio": 0,
            "fecha": f.get("write_date") or "",
        })

    # 3) dedupe interno
    uf = UF()
    idx = defaultdict(list)
    for i, r in enumerate(regs):
        uf.find(i)
        if r["dni"]:
            idx[("dni", r["dni"])].append(i)
        if r["correo"]:
            idx[("mail", r["correo"])].append(i)
        if r["telefono"]:
            idx[("tel", r["telefono"])].append(i)
        idx[("nom", clave_nombre(r["nombre"]))].append(i)

    conflictos = []
    for (tipo, _), ids in idx.items():
        for a in range(len(ids)):
            for b in range(a + 1, len(ids)):
                i, j = ids[a], ids[b]
                if uf.find(i) == uf.find(j):
                    continue
                if not compatibles(regs[i]["nombre"], regs[j]["nombre"]):
                    if tipo == "dni":
                        conflictos.append((regs[i], regs[j]))
                    continue
                uf.union(i, j)

    grupos = defaultdict(list)
    for i in range(len(regs)):
        grupos[uf.find(i)].append(i)

    def rellenar(g):
        r = dict(g[0])
        for campo in ("direccion", "dni", "telefono", "correo"):
            if not r[campo]:
                r[campo] = next((x[campo] for x in g if x[campo]), None)
        ids = sorted({x["odoo_id"] for x in g})
        r["notas"] = ("Importado de Odoo #" + ",#".join(map(str, ids)))[:1500]
        extra = [x["notas"].split(" | ", 1)[1] for x in g if " | " in x["notas"]]
        if extra:
            r["notas"] += " | " + " ; ".join(dict.fromkeys(extra))[:1200]
        r["odoo_id"] = ids[0]
        return r

    importados = []
    for g in grupos.values():
        g.sort(key=lambda i: (-sum(1 for c in ("direccion", "dni", "telefono", "correo")
                                   if regs[i][c]), -regs[i]["rank"], -regs[i]["odoo_id"]))
        importados.append(rellenar([regs[i] for i in g]))

    print(f"fichas unicas tras dedupe: {len(importados)} (duplicados fusionados: {len(regs) - len(importados)})")
    fusiones = [(g, [regs[i] for i in ids]) for g, ids in grupos.items() if len(ids) > 1]
    print(f"grupos fusionados: {len(fusiones)}")
    for _, g in fusiones[:20]:
        print("  ~ " + " / ".join(f"{x['nombre']} [{x['dni'] or '-'}|{x['telefono'] or '-'}]" for x in g))
    for c in conflictos[:10]:
        print(f"  ! mismo NIF, nombres distintos: {c[0]['nombre']} / {c[1]['nombre']} ({c[0]['dni']})")

    # 4) base de datos del ERP
    conn = pymysql.connect(host=os.environ["DB_HOST"], port=int(os.environ.get("DB_PORT", 3306)),
                           user=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"],
                           database=os.environ["DB_NAME"], charset="utf8mb4")
    with conn.cursor() as cur:
        cur.execute("SELECT id, nombre, dni, telefono, correo FROM clientes")
        existentes = cur.fetchall()
    print(f"clientes que ya hay en el ERP: {len(existentes)}")

    ex_idx = defaultdict(list)
    for row in existentes:
        cid, nombre, dni, tel, correo = row
        if dni:
            ex_idx[("dni", norm_doc(dni))].append(cid)
        if correo:
            ex_idx[("mail", norm_mail(correo))].append(cid)
        if tel:
            ex_idx[("tel", norm_tel(tel))].append(cid)
        if nombre:
            ex_idx[("nom", clave_nombre(nombre))].append(cid)

    nuevos, repetidos, rechazados = [], [], defaultdict(int)
    for r in importados:
        match = None
        for clave in [("dni", r["dni"]), ("mail", r["correo"]), ("tel", r["telefono"]),
                      ("nom", clave_nombre(r["nombre"]))]:
            if not clave[1]:
                continue
            candidatos = ex_idx.get(clave, [])
            if candidatos:
                if clave[0] in ("dni", "mail", "tel"):
                    match = candidatos[0]
                    break
                # por nombre: solo si no choca con nada
                nombre_ex = next(x[1] for x in existentes if x[0] == candidatos[0])
                if compatibles(r["nombre"], nombre_ex):
                    match = candidatos[0]
                    break
        if match:
            repetidos.append((r, match))
            if args.update:
                with conn.cursor() as cur:
                    cur.execute("SELECT nombre,direccion,dni,telefono,correo FROM clientes "
                                "WHERE id=%s", (match,))
                    _n, direccion, dni, telefono, correo = cur.fetchone()
                    sets, vals = [], []
                    for col, actual, val in (("direccion", direccion, r["direccion"]),
                                             ("dni", dni, r["dni"]),
                                             ("telefono", telefono, r["telefono"]),
                                             ("correo", correo, r["correo"])):
                        if not actual and val:
                            sets.append(f"{col}=%s")
                            vals.append(val)
                    if sets:
                        vals.append(match)
                        cur.execute(f"UPDATE clientes SET {', '.join(sets)} WHERE id=%s", vals)
                        conn.commit()
            continue

        # validacion final (mismas reglas que la app)
        if not r["nombre"] or len(r["nombre"]) > 120:
            rechazados["nombre invalido"] += 1
            continue
        if r["dni"] and not doc_valido(r["dni"]):
            rechazados["NIF invalido"] += 1
            continue
        if r["correo"] and (len(r["correo"]) > 120 or not RE_CORREO.match(r["correo"])):
            rechazados["correo invalido"] += 1
            continue
        if r["direccion"] and len(r["direccion"]) > 255:
            r["direccion"] = r["direccion"][:255]
        if r["telefono"] and len(r["telefono"]) > 30:
            r["telefono"] = r["telefono"][:30]
        nuevos.append(r)

    print(f"ya existentes (se omiten): {len(repetidos)}")
    for r, cid in repetidos[:10]:
        print(f"  = {r['nombre']}  -> ERP id {cid}")
    print(f"rechazados: {dict(rechazados) or 'ninguno'}")
    print(f"a insertar: {len(nuevos)}")
    sin_contacto = [r for r in nuevos if not any(r[c] for c in ("dni", "telefono", "correo", "direccion"))]
    print(f"  sin ningun dato de contacto: {len(sin_contacto)}")
    for r in sin_contacto[:5]:
        print(f"   - {r['nombre']} (Odoo #{r['odoo_id']})")

    ahora = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    if args.dry_run:
        print("\n-- DRY RUN, no se escribe nada --")
        for r in nuevos[:8]:
            print(json.dumps(r, ensure_ascii=False))
        conn.close()
        return

    sql = ("INSERT INTO clientes (nombre,direccion,dni,telefono,correo,"
           "acepta_comunicaciones,notas_internas,created_at,updated_at) "
           "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)")
    filas_sql = [(r["nombre"], r["direccion"], r["dni"], r["telefono"], r["correo"],
                  args.acepta, r["notas"], ahora, ahora) for r in nuevos]
    with conn.cursor() as cur:
        for i in range(0, len(filas_sql), 200):
            cur.executemany(sql, filas_sql[i:i + 200])
    conn.commit()
    print(f"insertados: {len(filas_sql)}")
    conn.close()


if __name__ == "__main__":
    main()
