"""Fuente OptiPlex para Instagram y TikTok (sin Apify). Ver docs/RUNBOOK.md, sección «Fuente OptiPlex (IG y TikTok)».

Decisión de Kevin (6-dic-2026): Instagram y TikTok salen de los lectores internos del OptiPlex; Facebook y LinkedIn
siguen por Apify. El OptiPlex corre `scripts/captura_optiplex.py`, que deja en `datos_internos/<periodo>/`:

    instagram.json   {"fuente", "capturado", "perfil": {...metaData}, "items": [formato apify/instagram-scraper]}
    tiktok.json      {"fuente", "capturado", "perfil": {...authorMeta}, "items": [formato clockworks/tiktok-*]}
    manifiesto.json  qué se leyó, cuándo, con qué y su huella

Este módulo lo usa `scripts/ingest_monthly.py --interno <carpeta>` para:
  1. cargar esos archivos y pasarlos por los MISMOS normalizadores de siempre (normalize_instagram / normalize_tiktok);
  2. marcar qué métricas NO leyó el lector (valor null en el archivo): esas no pisan lo guardado en Supabase;
  3. completar la cuenta con lo guardado cuando el lector no trae un campo (p. ej. categoría de IG).
Los posts que no vinieron en la captura NO se borran (la ingesta no corre _quitar_borrados para estas fuentes).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pipeline.transform import normalize

PLATAFORMAS = ("instagram", "tiktok")

# campo del ítem crudo → campo del post normalizado (None en el crudo = el lector no lo leyó)
CAMPOS = {
    "instagram": {"likesCount": "likes", "commentsCount": "comments", "displayUrl": "media_url", "caption": "caption"},
    "tiktok": {"diggCount": "likes", "commentCount": "comments", "shareCount": "shares", "playCount": "playCount",
               "collectCount": "collectCount", "coverUrl": "media_url", "text": "caption"},
}
EXTRA = {"playCount", "collectCount"}          # viven en post["extra"]; playCount es la columna `views`


class FuenteInternaError(Exception):
    pass


def cargar(carpeta: str | Path, max_edad_horas: float | None = 96,
           plataformas: tuple[str, ...] = PLATAFORMAS) -> dict[str, dict]:
    """Lee instagram.json y tiktok.json. Falla (sin tocar nada) si falta alguno o si la captura es vieja."""
    carpeta = Path(carpeta)
    out = {}
    for plat in plataformas:
        f = carpeta / f"{plat}.json"
        if not f.exists():
            raise FuenteInternaError(f"falta {f} (corre la captura del OptiPlex para este periodo)")
        d = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(d.get("items"), list) or not isinstance(d.get("perfil"), dict):
            raise FuenteInternaError(f"{f} no tiene el formato esperado (perfil + items)")
        cap = datetime.fromisoformat(d["capturado"])
        cap = cap if cap.tzinfo else cap.replace(tzinfo=timezone.utc)
        edad = (datetime.now(timezone.utc) - cap).total_seconds() / 3600
        if max_edad_horas is not None and edad > max_edad_horas:
            raise FuenteInternaError(f"{f} es de {d['capturado']} ({edad:.0f} h): más viejo que {max_edad_horas:.0f} h")
        d["_edad_horas"] = round(edad, 1)
        out[plat] = d
    return out


def cargar_con_respaldo(carpeta: str | Path, max_edad_horas: float | None = 96,
                        plataformas: tuple[str, ...] = PLATAFORMAS) -> tuple[dict[str, dict], dict[str, str]]:
    """OptiPlex primero, Apify de respaldo (Kevin, 10-dic-2026). Red por red: devuelve (usables, motivos).
    Lo que falta, es viejo o está dañado no detiene la corrida: va a `motivos` y esa red se trae por Apify."""
    usables, motivos = {}, {}
    for plat in plataformas:
        try:
            usables.update(cargar(carpeta, max_edad_horas, (plat,)))
        except (FuenteInternaError, ValueError, KeyError) as exc:   # JSONDecodeError es ValueError
            motivos[plat] = str(exc)
    return usables, motivos


def _faltantes(plat: str, item: dict) -> tuple[list[str], dict[str, int]]:
    """Métricas que el lector no leyó (null o -1 = me gusta ocultos) y tolerancias de cifras abreviadas («1.2K»)."""
    falt = []
    for crudo, campo in CAMPOS[plat].items():
        v = (item.get("videoMeta") or {}).get("coverUrl") if crudo == "coverUrl" else item.get(crudo)
        if v is None or (isinstance(v, (int, float)) and v < 0):
            falt.append(campo)
    tol = {CAMPOS[plat].get(k, k): int(v) for k, v in (item.get("_tolerancia") or {}).items()}
    return falt, tol


def normalizar(plat: str, d: dict) -> dict:
    """Mismo normalizador que Apify. Cada post lleva `_faltan` y `_tol` (se quitan antes de guardar)."""
    items = d["items"]
    if plat == "instagram":
        res = normalize.normalize_instagram(items or [{"metaData": d["perfil"]}])
    else:
        res = normalize.normalize_tiktok(items or [{"authorMeta": d["perfil"]}])
        # views_totales_90d de Apify suma TODOS los videos que trae el actor; la captura solo trae la ventana:
        # se deja vacío para conservar el valor guardado (no se muestra en el dashboard).
        res["account"]["views_totales_90d"] = ""
    por_id = {str(it.get("id")): it for it in items if it.get("id")}
    for p in res["posts"]:
        falt, tol = _faltantes(plat, por_id.get(str(p["id"]), {}))
        p["_faltan"], p["_tol"] = falt, tol
        if "playCount" in falt:
            p["extra"]["playCount"] = None
        if "collectCount" in falt:
            p["extra"]["collectCount"] = None
    return res


def _valor(p: dict, campo: str):
    return p["extra"].get(campo) if campo in EXTRA else p.get(campo)


def _poner(p: dict, campo: str, v) -> None:
    if campo in EXTRA:
        p["extra"][campo] = v
    else:
        p[campo] = v


def _guardado(fila: dict, campo: str):
    if campo == "playCount":
        return fila.get("views")
    if campo == "collectCount":
        return ((fila.get("raw") or {}).get("extra") or {}).get("collectCount")
    return fila.get(campo)


def conservar_metricas(sb, plat: str, posts: list[dict]) -> dict[str, int]:
    """Lo que el lector no leyó se toma de lo ya guardado en Supabase (nunca se pisa con null/0).
    Cifras abreviadas: si lo guardado cae dentro del redondeo de lo leído, se queda lo guardado (es exacto).
    Recalcula engagement con la misma regla del normalizador. Devuelve un conteo para el log."""
    cont = {"conservados": 0, "sin_valor_previo": 0, "abreviados_conservados": 0}
    ids = [str(p["id"]) for p in posts]
    guardados: dict[str, dict] = {}
    for i in range(0, len(ids), 50):
        lote = ",".join(quote(x, safe="") for x in ids[i:i + 50])
        for f in sb.select("posts", columns="id,likes,comments,shares,views,media_url,caption,hashtags,raw",
                           filter=f"id=in.({lote})"):
            guardados[str(f["id"])] = f
    for p in posts:
        g = guardados.get(str(p["id"]))
        for campo in p.pop("_faltan", []):
            previo = _guardado(g, campo) if g else None
            if previo is not None and previo != "":
                _poner(p, campo, previo)
                if campo == "caption":
                    p["hashtags"] = (g or {}).get("hashtags") or p.get("hashtags") or []
                cont["conservados"] += 1
            else:
                cont["sin_valor_previo"] += 1
        for campo, tol in p.pop("_tol", {}).items():
            previo = _guardado(g, campo) if g else None
            nuevo = _valor(p, campo)
            if isinstance(previo, (int, float)) and isinstance(nuevo, (int, float)) and abs(previo - nuevo) <= tol:
                _poner(p, campo, int(previo))
                cont["abreviados_conservados"] += 1
        likes, comments, shares = (int(p.get(k) or 0) for k in ("likes", "comments", "shares"))
        p["engagement"] = likes + comments + (shares if plat == "tiktok" else 0)
    return cont


def completar_cuenta(sb, client_id: str, plat: str, fila: dict) -> dict:
    """Campos de la cuenta que el lector no trae (None) se completan con el último snapshot guardado de esa red."""
    previas = sb.select("accounts", filter=f"client_id=eq.{client_id}&platform=eq.{plat}&order=snapshot_at.desc.nullslast",
                        limit=1)
    if not previas:
        return fila
    prev = previas[0]
    for k, v in fila.items():
        if k in ("client_id", "period_id", "platform", "snapshot_at", "raw"):
            continue
        if v is None and prev.get(k) is not None:
            fila[k] = prev[k]
    return fila
