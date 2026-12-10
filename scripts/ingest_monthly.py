#!/usr/bin/env python3
"""Ingester FULL mensual: lanza los 4 actores con caps de seguridad,
filtra al calendario del mes indicado, y persiste todo en Supabase.

Costo esperado: ~$0.80 USD. Cap total absoluto: ~$1.90 USD.

Caps por actor (max_total_charge_usd):
    Instagram:     $0.50
    Facebook page: $0.20
    Facebook posts:$0.40
    TikTok prof:   $0.20
    TikTok posts:  $0.30
    LinkedIn:      $0.50
    ─────────────────────
    TOTAL cap:     $2.10

Uso (en workflow):
    python scripts/ingest_monthly.py --period 2026-06
    python scripts/ingest_monthly.py --period 2026-12 --interno datos_internos/2026-12

--interno <carpeta> (fuente OptiPlex, decisión de Kevin 6-dic-2026): Instagram y TikTok se toman de los archivos que
deja scripts/captura_optiplex.py en el OptiPlex (sin Apify); Facebook y LinkedIn siguen por Apify igual que siempre.
Para esas dos redes: lo que el lector no leyó (vistas/compartidos de IG, cifras no visibles) conserva el valor ya
guardado en Supabase, y los posts que no vinieron NO se borran. Ver docs/RUNBOOK.md «Fuente OptiPlex (IG y TikTok)».
"""
from __future__ import annotations

import sys
from urllib.parse import quote
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.extract import interno
from pipeline.extract.apify_client import ApifyClient
from pipeline.load.supabase_client import Supabase
from pipeline.transform import normalize
from pipeline.util.config import load_client, require_env
from pipeline.util.log import get_logger

# Reusar helpers ya probados del script principal
from scripts.ingest_to_supabase import (
    _filter_window, _platform_aggregates,
    _account_row, _post_rows, _aggregate_rows,
)
import hashlib as _hashlib
import io as _io
import urllib.request as _urlreq
import urllib.error as _urlerr
from pathlib import Path as _Path
try:
    from PIL import Image as _Image
    _PIL_OK = True
except ImportError:
    _PIL_OK = False

# Carpeta para thumbnails locales (siempre se intentan bajar al ingest mientras URL viva)
_THUMBS = _Path(__file__).resolve().parent.parent / "assets" / "thumbs"
_THUMBS.mkdir(parents=True, exist_ok=True)


def _dl_thumb(url: str, plat: str, post_id: str) -> str | None:
    """Descarga, comprime y guarda thumbnail. Retorna path local o None."""
    if not url or not _PIL_OK:
        return None
    h = _hashlib.sha1(str(post_id).encode()).hexdigest()[:12]
    fname = f"{plat}-{h}.jpg"
    dest = _THUMBS / fname
    if dest.exists():
        return f"/assets/thumbs/{fname}"
    try:
        req = _urlreq.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (compatible; DataliticaBot/1.0)",
            "Referer": "https://www.google.com/",
        })
        with _urlreq.urlopen(req, timeout=8) as r:
            data = r.read()
        if len(data) < 200:
            return None
        img = _Image.open(_io.BytesIO(data))
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGB")
        if img.width > 400:
            r2 = 400 / img.width
            img = img.resize((400, int(img.height * r2)), _Image.LANCZOS)
        img.save(dest, "JPEG", quality=60, optimize=True)
        return f"/assets/thumbs/{fname}"
    except Exception:
        return None

log = get_logger("ingest-monthly")
CLIENT_ID = "comapan"
PERIOD_ID = None  # se asigna desde --period en main()

# Caps de seguridad por actor (en USD). Si Apify intenta cobrar más, devuelve error.
CAPS = {
    "instagram":      0.50,
    "facebook_page":  0.20,
    "facebook_posts": 0.40,
    "tiktok_profile": 0.20,
    "tiktok_posts":   0.30,
    "linkedin":       0.50,
}


def _quitar_borrados(sb, platform: str, posts: list[dict]) -> None:
    """Quita de Supabase los posts de esta red que la marca borró (FIX 2026-11-18).
    Solo mira el rango [post más viejo, post más nuevo] que trajo el scraper en esta corrida:
    si un post guardado cae ahí y no vino, ya no existe en la red."""
    fechas = [x["timestamp"] for x in posts if isinstance(x.get("timestamp"), datetime)]
    if not fechas:
        return
    utc = lambda d: d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    vigentes = {str(x["id"]) for x in posts}
    try:
        guardados = sb.select("posts", columns="id,url,posted_at",
            filter=f"client_id=eq.{CLIENT_ID}&platform=eq.{platform}"
                   f"&posted_at=gte.{utc(min(fechas))}&posted_at=lte.{utc(max(fechas))}")
        for g in guardados:
            if str(g["id"]) in vigentes:
                continue
            sb.delete("posts", f"id=eq.{quote(str(g['id']), safe='')}")
            print(f"    └ borrado en la red, se quita: {g['posted_at']} {g['url']}")
    except Exception as exc:
        log.warning("limpieza_borrados_fallo", extra={"platform": platform, "err": str(exc)})


def month_window(period: str) -> tuple[datetime, datetime]:
    """Devuelve (start, end) del mes indicado en HORA BOGOTA (UTC-5).
    Un post publicado a las 22:00 Bogotá del último día del mes queda incluido.
    """
    import calendar as _cal
    from datetime import timedelta
    BG = timezone(timedelta(hours=-5))
    y, m = period.split("-")
    yi, mi = int(y), int(m)
    last_day = _cal.monthrange(yi, mi)[1]
    return (datetime(yi, mi, 1, tzinfo=BG),
            datetime(yi, mi, last_day, 23, 59, 59, tzinfo=BG))


_MESES_ES = {1: "Enero", 2: "Febrero", 3: "Marzo", 4: "Abril", 5: "Mayo",
             6: "Junio", 7: "Julio", 8: "Agosto", 9: "Septiembre",
             10: "Octubre", 11: "Noviembre", 12: "Diciembre"}


def ensure_period(sb, period_id: str, start: datetime, end: datetime) -> None:
    """Crea/actualiza la fila del periodo en la tabla 'periods'.

    accounts.period_id y aggregates.period_id son FK → periods.id, así que la
    fila del mes DEBE existir antes de persistir cualquier cuenta. Sin esto la
    ingesta falla con HTTP 409 (violación de FK) en meses nuevos.
    """
    y, m = period_id.split("-")
    label = f"{_MESES_ES[int(m)]} {y}"
    row = {
        "id":          period_id,
        "client_id":   CLIENT_ID,
        "label":       label,
        "starts_on":   start.date().isoformat(),
        "ends_on":     end.date().isoformat(),
        "is_baseline": False,
    }
    sb.upsert("periods", [row], on_conflict="id")
    print(f"  ✓ periodo asegurado en 'periods': {period_id} ({label})")


def run_platform(name: str, label: str, fn) -> dict:
    """Wrapper: corre el actor y captura errores sin tumbar todo el script."""
    print(f"\n── {label} ──")
    try:
        result = fn()
        print(f"  ✓ {label} OK")
        return {"ok": True, "data": result}
    except Exception as exc:
        log.error(f"{name}_failed", extra={"err": str(exc)})
        print(f"  ✗ {label} FALLÓ: {exc}")
        return {"ok": False, "err": str(exc)}


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--period", required=True,
                        help="Periodo en formato YYYY-MM (ej: 2026-06, 2026-07)")
    parser.add_argument("--interno", default=None,
                        help="Carpeta datos_internos/<periodo>: IG y TikTok desde el OptiPlex (FB y LinkedIn por Apify)")
    parser.add_argument("--max-edad-horas", type=float, default=96,
                        help="Con --interno: rechaza capturas más viejas que esto (default 96 h)")
    args = parser.parse_args()

    global PERIOD_ID
    PERIOD_ID = args.period
    if not (len(PERIOD_ID) == 7 and PERIOD_ID[4] == "-"):
        print(f"✗ Periodo invalido: '{PERIOD_ID}'. Usar formato YYYY-MM.")
        return 1

    # Fuente OptiPlex primero, Apify de respaldo (Kevin, 10-dic-2026), red por red:
    # lo que el OptiPlex no trae (falta, está viejo o dañado) se trae por Apify; Supabase no se toca por esto.
    internos: dict = {}
    if args.interno:
        internos, motivos = interno.cargar_con_respaldo(args.interno, args.max_edad_horas)
        for plat, d in internos.items():
            print(f"  Fuente OptiPlex · {plat}: {len(d['items'])} ítems, capturado {d['capturado']} "
                  f"(hace {d['_edad_horas']} h) — {d['fuente']}")
        for plat, motivo in motivos.items():
            print(f"  ⚠ Respaldo Apify · {plat}: el OptiPlex no sirvió ({motivo})")
    fuente_interna = set(internos)

    cfg = load_client(CLIENT_ID)["platforms"]
    sb = Supabase()
    apify = ApifyClient(token=require_env("APIFY_TOKEN"))
    start, end = month_window(PERIOD_ID)

    print(f"═══════════════════════════════════════════════")
    print(f"  INGESTA FULL — {PERIOD_ID} ({start.date()} a {end.date()})")
    print(f"═══════════════════════════════════════════════")

    # El periodo DEBE existir en 'periods' antes de persistir cuentas (FK).
    ensure_period(sb, PERIOD_ID, start, end)

    platforms_data: dict[str, dict] = {}

    # ── Instagram ──
    if "instagram" in fuente_interna:
        ig_run = run_platform("instagram", "Instagram (OptiPlex, lector sin sesión)", lambda:
            interno.normalizar("instagram", internos["instagram"]))
    else:
        ig_run = run_platform("instagram", "Instagram (apify/instagram-scraper)", lambda:
            normalize.normalize_instagram(
                apify.run_actor_sync(
                    cfg["instagram"]["apify"]["actor_id"],
                    cfg["instagram"]["apify"]["input"],
                    max_total_charge_usd=CAPS["instagram"],
                )
            )
        )
    if ig_run["ok"]:
        ig_run["data"]["posts"] = _filter_window(ig_run["data"]["posts"], start, end)
        platforms_data["instagram"] = ig_run["data"]
        print(f"  Posts en el periodo: {len(ig_run['data']['posts'])}")

    # ── Facebook ── (2 actores: pages + posts)
    fb_account = None
    fb_posts = []
    fb_page_run = run_platform("fb_page", "Facebook page (apify/facebook-pages-scraper)", lambda:
        normalize.normalize_facebook_page(
            apify.run_actor_sync(
                cfg["facebook"]["apify"]["page"]["actor_id"],
                cfg["facebook"]["apify"]["page"]["input"],
                max_total_charge_usd=CAPS["facebook_page"],
            )
        )
    )
    if fb_page_run["ok"]:
        fb_account = fb_page_run["data"]

    fb_posts_run = run_platform("fb_posts", "Facebook posts (apify/facebook-posts-scraper)", lambda:
        _filter_window(
            normalize.normalize_facebook_posts(
                apify.run_actor_sync(
                    cfg["facebook"]["apify"]["posts"]["actor_id"],
                    cfg["facebook"]["apify"]["posts"]["input"],
                    max_total_charge_usd=CAPS["facebook_posts"],
                )
            ),
            start, end
        )
    )
    if fb_posts_run["ok"]:
        fb_posts = fb_posts_run["data"]
        print(f"  Posts en el periodo: {len(fb_posts)}")

    if fb_account or fb_posts:
        platforms_data["facebook"] = {"account": fb_account, "posts": fb_posts}

    # ── TikTok ── (2 actores: profile + posts)
    tt_profile = None
    tt_posts_data = None
    if "tiktok" in fuente_interna:
        tt_prof_run = run_platform("tt_profile", "TikTok (OptiPlex, Chrome sin sesión)", lambda:
            interno.normalizar("tiktok", internos["tiktok"]))
    else:
        tt_prof_run = run_platform("tt_profile", "TikTok profile (clockworks/tiktok-profile-scraper)", lambda:
            normalize.normalize_tiktok(
                apify.run_actor_sync(
                    cfg["tiktok"]["apify"]["profile"]["actor_id"],
                    cfg["tiktok"]["apify"]["profile"]["input"],
                    max_total_charge_usd=CAPS["tiktok_profile"],
                )
            )
        )
    if tt_prof_run["ok"]:
        tt_profile = tt_prof_run["data"].get("account")

    # FIX 2026-07-21: TT posts vienen del profile-scraper (0FXVyOXXEmdGcV88a).
    # Motivo: el posts-scraper (GdWCkxBtKWOsKjdch = clockworks/tiktok-scraper) devuelve
    # dataset stale de forma intermitente. El profile-scraper ya se corre para el snapshot
    # de la cuenta y retorna posts fresh en el mismo dataset.
    if tt_prof_run["ok"]:
        tt_posts_data = tt_prof_run["data"]  # ya incluye {account, posts}
        posts_in_window = _filter_window(tt_posts_data["posts"], start, end)
        tt_posts_data["posts"] = posts_in_window
        if tt_profile:
            tt_posts_data["account"] = tt_profile
        platforms_data["tiktok"] = tt_posts_data
        print(f"  Posts TT (via profile-scraper 0FXVyOXXEmdGcV88a): "
              f"{len(posts_in_window)} en ventana / {len(tt_prof_run['data']['posts'])} totales")
    else:
        print("  ⚠ TT profile-scraper fallo - no hay data TT en este run")

    # ── LinkedIn ──
    li_run = run_platform("linkedin", "LinkedIn (harvestapi/linkedin-company-posts)", lambda:
        normalize.normalize_linkedin(
            apify.run_actor_sync(
                cfg["linkedin"]["apify"]["actor_id"],
                cfg["linkedin"]["apify"]["input"],
                max_total_charge_usd=CAPS["linkedin"],
            )
        )
    )
    if li_run["ok"]:
        li_run["data"]["posts"] = _filter_window(li_run["data"]["posts"], start, end)
        platforms_data["linkedin"] = li_run["data"]
        print(f"  Posts en el periodo: {len(li_run['data']['posts'])}")

    # FIX 2026-10-27: si falla cualquier actor, NO tocar Supabase y salir con error.
    # Antes se borraba el periodo primero y el script salía 0 aunque faltara una red,
    # así que el build en cadena publicaba el dashboard incompleto. Ahora los datos
    # anteriores quedan intactos y el workflow reintenta / corta la cadena.
    fallidos = [label for label, run in (
        ("instagram", ig_run), ("facebook page", fb_page_run), ("facebook posts", fb_posts_run),
        ("tiktok", tt_prof_run), ("linkedin", li_run),
    ) if not run["ok"]]
    if fallidos:
        print(f"\n✗ Ingesta {PERIOD_ID} INCOMPLETA — fallaron: {', '.join(fallidos)}")
        print("  No se modificó Supabase: el dashboard conserva los datos anteriores.")
        return 1

    # FIX 2026-11-05: al reingerir un mes YA TERMINADO (cierre de mes) no se tocan los
    # seguidores: el snapshot de hoy no es de ese mes y dejaba la variación del mes
    # siguiente en 0 %. Se conserva el último snapshot tomado dentro del mes; solo se
    # guarda el de hoy si esa red no tiene ninguno.
    mes_cerrado = datetime.now(timezone.utc) > end
    accounts_previos: set[str] = set()
    if mes_cerrado:
        accounts_previos = {a["platform"] for a in sb.select("accounts",
            filter=f"client_id=eq.{CLIENT_ID}&period_id=eq.{PERIOD_ID}", columns="platform")}
        print(f"\n→ {PERIOD_ID} ya terminó: se conservan los seguidores guardados "
              f"({', '.join(sorted(accounts_previos)) or 'ninguno'})")

    # Idempotencia: borrar lo viejo del periodo solo cuando las 4 redes respondieron
    print(f"\n→ Limpiando registros previos de {PERIOD_ID}…")
    # posts NO se borra aquí: no tiene period_id y perdería tags/miniaturas; ver _quitar_borrados()
    for table in (("aggregates",) if mes_cerrado else ("accounts", "aggregates")):
        try:
            sb.delete(table, f"client_id=eq.{CLIENT_ID}&period_id=eq.{PERIOD_ID}")
        except Exception as exc:
            log.warning("delete_failed", extra={"table": table, "err": str(exc)})

    # ── Persistir a Supabase ──
    print(f"\n═══════════════════════════════════════════════")
    print(f"  PERSISTIENDO A SUPABASE")
    print(f"═══════════════════════════════════════════════")

    for platform, block in platforms_data.items():
        if platform in accounts_previos:
            print(f"  · {platform}: account del mes conservado (mes cerrado)")
        elif block.get("account"):
            fila = _account_row(block["account"], PERIOD_ID, platform)
            if platform in fuente_interna:   # lo que el lector no trae se completa con el último snapshot guardado
                fila = interno.completar_cuenta(sb, CLIENT_ID, platform, fila)
            sb.upsert("accounts", [fila], on_conflict="client_id,period_id,platform")
            print(f"  ✓ {platform}: account upserted")
        posts = block.get("posts") or []
        if posts and platform in fuente_interna:
            # Métricas no leídas (null) → se conserva lo guardado; nunca se pisan con null/0
            c = interno.conservar_metricas(sb, platform, posts)
            print(f"    └ fuente OptiPlex: {c['conservados']} valores no leídos conservados de Supabase, "
                  f"{c['abreviados_conservados']} cifras abreviadas con el valor exacto guardado, "
                  f"{c['sin_valor_previo']} sin valor previo")
        if posts:
            sb.upsert("posts", _post_rows(CLIENT_ID, platform, posts), on_conflict="id")
            aggs = _platform_aggregates(posts)
            sb.upsert("aggregates", _aggregate_rows(PERIOD_ID, platform, aggs),
                      on_conflict="client_id,period_id,platform,metric_name")
            print(f"  ✓ {platform}: {len(posts)} posts + {len(aggs)} aggregates")

            # Descargar thumbnails INMEDIATAMENTE (URLs CDN expiran en horas)
            from datetime import datetime as _dtnow, timezone as _tznow
            now_iso_dl = _dtnow.now(_tznow.utc).isoformat()
            dl_ok = 0; dl_fail = 0
            for p in posts:
                local = _dl_thumb(p.get("media_url"), platform, p.get("id"))
                if local:
                    try:
                        sb.update("posts", f"id=eq.{p['id']}", {
                            "media_url_local":         local,
                            "thumbnail_downloaded_at": now_iso_dl,
                        })
                        dl_ok += 1
                    except Exception:
                        dl_fail += 1
                else:
                    dl_fail += 1
            print(f"    └ thumbnails: ✓{dl_ok}  ✗{dl_fail}")
            if platform in fuente_interna:
                # Un post que el lector no vio (p. ej. reel fuera de la cuadrícula de IG) NO prueba que se borró
                print("    └ fuente OptiPlex: no se borran posts ausentes de la captura")
            else:
                _quitar_borrados(sb, platform, posts)
        else:
            print(f"  ⚠ {platform}: sin posts en junio (cuenta sí guardada si existe)")

    print(f"\n═══════════════════════════════════════════════")
    print(f"  RESUMEN")
    print(f"═══════════════════════════════════════════════")
    for plat in ("instagram", "facebook", "tiktok", "linkedin"):
        block = platforms_data.get(plat) or {}
        n = len(block.get("posts") or [])
        ok = "✓" if plat in platforms_data else "✗"
        print(f"  {ok} {plat:10s} {n:3d} posts en ventana")

    print(f"\n✅ Ingesta {PERIOD_ID} terminada.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
