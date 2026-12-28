#!/usr/bin/env python3
"""captura_optiplex.py — Instagram y TikTok de Comapan con los lectores internos del OptiPlex (sin Apify).

Decisión de Kevin (6-dic-2026): IG y TikTok salen del OptiPlex; Facebook y LinkedIn siguen por Apify en Actions.
Documentación: docs/RUNBOOK.md, sección «Fuente OptiPlex (IG y TikTok)».

Uso (en el OptiPlex, con el python del sistema; el lector de IG corre en su propio entorno):
    python3 scripts/captura_optiplex.py 2026-12                 # IG + TikTok del periodo
    python3 scripts/captura_optiplex.py 2026-11 2026-12         # una sola lectura cubre los dos meses
    python3 scripts/captura_optiplex.py 2026-12 --solo instagram

Qué hace:
  Instagram → ~/repos/fichas-creadores/scripts/ig_sin_sesion.py cuenta (navegador limpio, sin sesión, US$0).
              Respeta su ritmo y su tope por hora; si se detiene (bloqueo, tope, cambio de Instagram) la captura de IG
              falla: NO hay respaldo de Apify. Sin sesión Instagram no da vistas ni compartidos (quedan null).
  TikTok    → primero el lector común sin Chrome (~/ops/tiktok-ytdlp/tiktok_sin_sesion.py, yt-dlp, Kevin 28-dic-2026);
              si falla, `claude -p <scripts/optiplex/leer_tiktok_chrome.md> --chrome` en el Chrome del OptiPlex, sin sesión,
              bajo el candado /tmp/chrome-optiplex.lock (el mismo de la corrida de influencers y fichas-creadores).
              Si los dos fallan, la captura de TikTok falla: NO hay respaldo de Apify.
  Salida    → datos_internos/<periodo>/{instagram,tiktok,manifiesto}.json con ítems en el formato de los actores de
              Apify (apify/instagram-scraper y clockworks/tiktok-profile-scraper), para que normalize.py no cambie.
              Las miniaturas se bajan en el acto a assets/thumbs/ (las URL del CDN caducan en horas), con el mismo
              nombre que usa la ingesta, que así las encuentra.
              Los crudos (salida del lector, captura de Claude y su log) quedan en ~/datos/crudos/comapan/<fecha-hora>/.
Código de salida: 0 = todo capturado; 2 = alguna red falló (lo que sí se capturó queda escrito).
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
FICHAS = HOME / "repos" / "fichas-creadores"
IG_PY = HOME / "ops" / "ig-comentarios" / ".venv" / "bin" / "python"
LECTOR_IG = FICHAS / "scripts" / "ig_sin_sesion.py"
PROMPT_TT = ROOT / "scripts" / "optiplex" / "leer_tiktok_chrome.md"
TT_PY = HOME / "ops" / "tiktok-ytdlp" / ".venv" / "bin" / "python"
LECTOR_TT = HOME / "ops" / "tiktok-ytdlp" / "tiktok_sin_sesion.py"
CANDADO = "/tmp/chrome-optiplex.lock"
CRUDOS = HOME / "datos" / "crudos" / "comapan"
THUMBS = ROOT / "assets" / "thumbs"
BG = timezone(timedelta(hours=-5))
IG_USUARIO, TT_USUARIO = "comapan_co", "comapanco"

sys.path.insert(0, str(FICHAS / "scripts"))
from redes import abreviado  # noqa: E402  (misma lectura de «1.2K», «1,2 mil» que fichas-creadores)


class Fallo(Exception):
    pass


def ahora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def mes_bogota(iso_utc: str) -> str:
    return datetime.fromisoformat(iso_utc.replace("Z", "+00:00")).astimezone(BG).strftime("%Y-%m")


def bajar_miniatura(url: str | None, plat: str, post_id: str) -> str:
    """Igual que _dl_thumb de ingest_monthly.py (mismo nombre de archivo): ok | ya_estaba | sin_url | fallo."""
    h = hashlib.sha1(str(post_id).encode()).hexdigest()[:12]
    dest = THUMBS / f"{plat}-{h}.jpg"
    if dest.exists():
        return "ya_estaba"
    if not url:
        return "sin_url"
    try:
        from PIL import Image
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; DataliticaBot/1.0)",
                                                   "Referer": "https://www.google.com/"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = r.read()
        if len(data) < 200:
            return "fallo"
        img = Image.open(io.BytesIO(data))
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGB")
        if img.width > 400:
            img = img.resize((400, int(img.height * 400 / img.width)), Image.LANCZOS)
        THUMBS.mkdir(parents=True, exist_ok=True)
        img.save(dest, "JPEG", quality=60, optimize=True)
        return "ok"
    except Exception:
        return "fallo"


def cifra(v) -> tuple[int | None, int]:
    """Número leído → (valor, tolerancia). Exacto: tolerancia 0. Abreviado («55.3K»): media unidad del último dígito."""
    if v is None or v == "":
        return None, 0
    n, aprox = abreviado(v)
    if n is None or not aprox:
        return n, 0
    num = re.search(r"[\d.,]+", str(v)).group()
    dec = len(re.split(r"[.,]", num)[-1]) if re.search(r"[.,]", num) else 0
    base = float(num.replace(",", "."))
    mult = n / base if base else 1
    return n, int(mult / 10 ** dec / 2) + 1


# ---------------------------------------------------------------- Instagram

def capturar_ig(desde: str, crudos: Path, maximo: int) -> tuple[dict, list[dict], dict]:
    salida = crudos / "ig_sin_sesion.json"
    cmd = [str(IG_PY), str(LECTOR_IG), "cuenta", "--proyecto", "comapan", "--salida", str(salida),
           "--desde", desde, "--max", str(maximo), IG_USUARIO]
    print(f"Instagram: lector sin sesión desde {desde} (máx. {maximo})…", flush=True)
    try:
        r = subprocess.run(cmd, cwd=FICHAS, capture_output=True, text=True, timeout=1500)
        log = (r.stdout or "") + (r.stderr or "")
        rc = r.returncode
    except subprocess.TimeoutExpired:
        log, rc = "se pasó el tiempo límite (25 min)", 124
    (crudos / "ig_sin_sesion.log").write_text(log, encoding="utf-8")
    d = json.loads(salida.read_text(encoding="utf-8")) if salida.exists() else {}
    if rc != 0 or d.get("motivo") or not d.get("perfil"):
        raise Fallo(f"lector de Instagram detenido: {d.get('motivo') or log.strip()[-300:] or rc}")
    p = d["perfil"][0]
    meta = {k: v for k, v in {
        "username": p.get("username"), "fullName": p.get("fullName"), "biography": p.get("biography"),
        "followersCount": p.get("followersCount"), "followsCount": p.get("followsCount"),
        "postsCount": p.get("postsCount"), "verified": p.get("verified"),
    }.items() if v is not None}
    items = []
    for it in d["publicaciones"]:
        it = dict(it, metaData=meta)
        items.append(it)
    info = {"lector": "fichas-creadores/scripts/ig_sin_sesion.py cuenta (sin sesión)", "consultas": d.get("consultas"),
            "consultas_usadas": d.get("consultas_usadas"), "publicaciones_leidas": len(items),
            "crudo": str(salida), "sha256_crudo": sha256(salida)}
    print(f"Instagram: {meta.get('followersCount')} seguidores, {len(items)} publicaciones, {d.get('consultas')} consultas")
    return meta, items, info


# ---------------------------------------------------------------- TikTok

class LecturaTT(NamedTuple):
    d: dict          # {"perfil", "items", "leidos"}: el formato común de los lectores de TikTok
    final: str       # «LEIDO n»
    lector: str      # descripción para el manifiesto
    fuente: str      # marca de cada publicación
    crudo: Path


def leer_tt_comun(desde: str, crudos: Path) -> LecturaTT:
    """Lector común de Datalítica, sin Chrome (~/ops/tiktok-ytdlp, decisión de Kevin 28-dic-2026)."""
    salida = crudos / "tiktok_lector.json"
    print(f"TikTok: lector común sin Chrome (yt-dlp) @{TT_USUARIO} desde {desde}", flush=True)
    try:
        r = subprocess.run([str(TT_PY), str(LECTOR_TT), "perfil", TT_USUARIO, "--desde", desde,
                            "--salida", str(salida)], capture_output=True, text=True, timeout=600)
        out = (r.stdout or "") + (r.stderr or "")
    except (subprocess.TimeoutExpired, OSError) as e:
        out = f"FALLO: {e}"
    (crudos / "tiktok_lector.log").write_text(out, encoding="utf-8")
    final = ultima_linea(out, "el lector común no dio un resultado")
    print(f"TikTok: {final}")
    if not final.startswith("LEIDO") or not salida.exists():
        raise Fallo(f"lector común: {final[:200]}")
    return LecturaTT(json.loads(salida.read_text(encoding="utf-8")), final,
                     "~/ops/tiktok-ytdlp/tiktok_sin_sesion.py (yt-dlp, sin sesión, sin Chrome)", "optiplex-ytdlp", salida)


def leer_tt_chrome(desde: str, crudos: Path) -> LecturaTT:
    """Respaldo: Claude in Chrome del OptiPlex (falla seguido por captcha en el perfil)."""
    salida = crudos / "tiktok_captura.json"
    url = f"https://www.tiktok.com/@{TT_USUARIO}"
    prompt = (PROMPT_TT.read_text(encoding="utf-8").replace("__URL__", url).replace("__HANDLE__", TT_USUARIO)
              .replace("__DESDE__", desde).replace("__SALIDA__", str(salida)))
    env = dict(os.environ, PATH=f"{HOME}/.local/bin:{os.environ.get('PATH', '')}")
    with open(CANDADO, "w") as lk:
        print("TikTok: esperando el Chrome del OptiPlex (candado compartido)…", flush=True)
        fcntl.flock(lk, fcntl.LOCK_EX)
        print(f"TikTok: Claude lee {url} desde {desde}", flush=True)
        try:
            r = subprocess.run(["claude", "-p", prompt, "--chrome", "--allowedTools", "mcp__claude-in-chrome__*",
                                f"Edit(/{salida})"], cwd=crudos, capture_output=True, text=True, timeout=2400, env=env)
            out, err = r.stdout or "", r.stderr or ""
        except subprocess.TimeoutExpired:
            out, err = "FALLO: se pasó el tiempo límite (40 min)", ""
    (crudos / "tiktok_claude.log").write_text(out + ("\n--- stderr ---\n" + err if err else ""), encoding="utf-8")
    final = ultima_linea(out, "Claude no dio un resultado")
    print(f"TikTok: {final}")
    if not final.startswith("LEIDO") or not salida.exists():
        raise Fallo(f"Chrome no pudo leer TikTok: {final[:200]}")
    return LecturaTT(json.loads(salida.read_text(encoding="utf-8")), final,
                     "Claude in Chrome del OptiPlex (scripts/optiplex/leer_tiktok_chrome.md), sin sesión",
                     "optiplex-chrome", salida)


def ultima_linea(out: str, si_no_hay: str) -> str:
    return next((l.strip() for l in reversed(out.strip().splitlines())
                 if l.strip().startswith(("LEIDO", "PERFIL_INVALIDO", "FALLO"))), f"FALLO: {si_no_hay}")


def capturar_tt(desde: str, crudos: Path, lectores=(leer_tt_comun, leer_tt_chrome)) -> tuple[dict, list[dict], dict]:
    """Primero el lector común; si falla, el siguiente (Chrome). Apify no entra aquí (lo decide la ingesta)."""
    motivos = []
    for leer in lectores:
        try:
            lectura = leer(desde, crudos)
            break
        except Fallo as e:
            motivos.append(str(e))
            print(f"TikTok: ✗ {e}", flush=True)
    else:
        raise Fallo(" · ".join(motivos))
    author, items = convertir_tt(lectura.d, lectura.fuente)
    info = {"lector": lectura.lector, "resultado": lectura.final, "publicaciones_listadas": len(items),
            "publicaciones_abiertas": sum(1 for x in items if x["_origen"] != "no_abierta"),
            "crudo": str(lectura.crudo), "sha256_crudo": sha256(lectura.crudo) if lectura.crudo.exists() else None}
    if motivos:
        info["respaldo_por"] = " · ".join(motivos)
    print(f"TikTok: {author.get('fans')} seguidores, {len(items)} publicaciones listadas, "
          f"{info['publicaciones_abiertas']} abiertas")
    return author, items, info


def convertir_tt(d: dict, fuente: str) -> tuple[dict, list[dict]]:
    """Formato común de los lectores → formato de clockworks/tiktok-profile-scraper (lo que espera normalize)."""
    if not isinstance(d.get("items"), list) or not isinstance(d.get("leidos"), dict):
        raise Fallo("la captura de TikTok no tiene el formato esperado (items + leidos)")
    author = autor_tt(d.get("perfil") or {})
    items, vistos = [], set()
    for it in d["items"]:
        pid = str(it.get("id") or "")
        if pid.isdigit() and pid not in vistos:
            vistos.add(pid)
            items.append(item_tt(pid, it, d["leidos"].get(pid) or {}, author, fuente))
    return author, items


def autor_tt(pf: dict) -> dict:
    return {k: v for k, v in {
        "name": TT_USUARIO, "nickName": pf.get("nombre"), "signature": pf.get("bio"), "verified": pf.get("verificado"),
        "fans": cifra(pf.get("seguidores"))[0], "following": cifra(pf.get("siguiendo"))[0],
        "video": cifra(pf.get("videos"))[0], "heart": cifra(pf.get("corazones"))[0], "bioLink": pf.get("bio_link"),
    }.items() if v is not None}


def cifras_tt(it: dict, l: dict) -> tuple[dict, dict]:
    """Cifras leídas → (valores, tolerancia por redondeo de las abreviadas)."""
    tol, valores = {}, {}
    for campo, clave in (("diggCount", "me_gusta"), ("commentCount", "comentarios"), ("shareCount", "compartidos"),
                         ("collectCount", "guardados"), ("playCount", "vistas")):
        bruto = l.get(clave)
        if bruto is None and clave == "vistas":
            bruto = it.get("vistas")   # la miniatura del perfil (suele venir abreviada)
        valores[campo], t = cifra(bruto)
        if t:
            tol[campo] = t
    return valores, tol


def es_fotos(it: dict) -> bool:
    return str(it.get("tipo") or "").lower() == "fotos" or "/photo/" in str(it.get("url") or "")


def item_tt(pid: str, it: dict, l: dict, author: dict, fuente: str) -> dict:
    ct = int(pid) >> 32 or l.get("create_time")
    valores, tol = cifras_tt(it, l)
    return {
        "id": pid, "text": l.get("texto") if l else None,
        "createTime": ct, "createTimeISO": datetime.fromtimestamp(ct, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "webVideoUrl": f"https://www.tiktok.com/@{TT_USUARIO}/video/{pid}",
        **valores,
        "isSlideshow": es_fotos(it),
        "isPinned": bool(l.get("fijado") or it.get("fijado")),
        "hashtags": [{"name": h.lstrip("#")} for h in (l.get("hashtags") or []) if h],
        "videoMeta": {"coverUrl": l.get("portada"), "duration": l.get("duracion")},
        "authorMeta": author, "isAd": False,
        "_tolerancia": tol, "_origen": l.get("origen") or ("no_abierta" if not l else None),
        "fuente": fuente,
    }


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("periodos", nargs="+", help="YYYY-MM (uno o varios)")
    ap.add_argument("--solo", choices=["instagram", "tiktok"])
    ap.add_argument("--max-ig", type=int, default=90, help="máximo de publicaciones de IG (tandas de 12)")
    ap.add_argument("--base", default=str(ROOT / "datos_internos"))
    a = ap.parse_args()
    for p in a.periodos:
        if not re.fullmatch(r"\d{4}-\d{2}", p):
            ap.error(f"periodo inválido: {p}")
    primero = min(a.periodos)
    desde = (date(int(primero[:4]), int(primero[5:]), 1) - timedelta(days=1)).isoformat()   # margen por la hora Bogotá
    crudos = CRUDOS / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    crudos.mkdir(parents=True, exist_ok=True)
    print(f"Captura OptiPlex de Comapan · periodos {' '.join(a.periodos)} · crudos en {crudos}")

    capturas, fallos = {}, {}
    for plat, fn in (("instagram", lambda: capturar_ig(desde, crudos, a.max_ig)),
                     ("tiktok", lambda: capturar_tt(desde, crudos))):
        if a.solo and a.solo != plat:
            continue
        try:
            capturas[plat] = (*fn(), ahora())
        except Fallo as e:
            fallos[plat] = str(e)
            print(f"✗ {plat}: {e}  (sin respaldo de Apify: no se escribe archivo nuevo de {plat})")

    for periodo in a.periodos:
        carpeta = Path(a.base) / periodo
        carpeta.mkdir(parents=True, exist_ok=True)
        man_p = carpeta / "manifiesto.json"
        man = json.loads(man_p.read_text(encoding="utf-8")) if man_p.exists() else {"periodo": periodo}
        for plat, (perfil, items, info, capturado) in capturas.items():
            ts = "timestamp" if plat == "instagram" else "createTimeISO"
            del_mes = [x for x in items if x.get(ts) and mes_bogota(x[ts]) == periodo]
            minis = {}
            for x in del_mes:
                url = x.get("displayUrl") if plat == "instagram" else (x.get("videoMeta") or {}).get("coverUrl")
                r = bajar_miniatura(url, plat, x["id"])
                minis[r] = minis.get(r, 0) + 1
            f = carpeta / f"{plat}.json"
            f.write_text(json.dumps({"fuente": info["lector"], "capturado": capturado, "periodo": periodo,
                                     "perfil": perfil, "items": del_mes}, ensure_ascii=False, indent=1), encoding="utf-8")
            man[plat] = {**info, "capturado": capturado, "items_periodo": len(del_mes), "miniaturas": minis,
                         "archivo": f.name, "sha256": sha256(f)}
            print(f"  {periodo} {plat}: {len(del_mes)} publicaciones → {f}  (miniaturas {minis})")
        for plat, motivo in fallos.items():
            man[plat] = {**(man.get(plat) or {}), "ultimo_fallo": {"cuando": ahora(), "motivo": motivo}}
        man_p.write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")
    if fallos:
        print(f"\n✗ Captura incompleta: {', '.join(f'{k} ({v[:120]})' for k, v in fallos.items())}")
        return 2
    print("\n✅ Captura completa.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
