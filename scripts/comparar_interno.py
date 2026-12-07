#!/usr/bin/env python3
"""comparar_interno.py — prueba en seco de la fuente OptiPlex: NO escribe en Supabase ni llama a Apify.

Pasa los archivos de datos_internos/<periodo>/ por los MISMOS normalizadores de la ingesta (normalize_instagram /
normalize_tiktok), filtra la ventana del mes (hora Bogotá), recalcula lo que el build publica (posts, engagement,
atípicos = engagement > 5× mediana con piso 5) y lo compara con la página oficial <periodo>/index.html (const DATA).

    python3 scripts/comparar_interno.py 2026-12
    python3 scripts/comparar_interno.py 2026-11 --interno datos_internos/2026-11 --pagina 2026-11/index.html --json /tmp/c.json

Límite de la referencia: DATA solo trae por post el top 5, los 5 peores y los atípicos (url, me gusta, comentarios,
engagement); vistas y guardados por post no están en la página. El resto se compara a nivel de cuenta y de agregados.
"""
from __future__ import annotations

import argparse
import calendar
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline.extract import interno  # noqa: E402

BG = timezone(timedelta(hours=-5))
CAP = {"instagram": "Instagram", "tiktok": "TikTok"}


def ventana(periodo: str):
    y, m = int(periodo[:4]), int(periodo[5:])
    return datetime(y, m, 1, tzinfo=BG), datetime(y, m, calendar.monthrange(y, m)[1], 23, 59, 59, tzinfo=BG)


def clave_url(url: str) -> str:
    m = re.search(r"/(?:p|reel|tv)/([^/?#]+)", url or "") or re.search(r"/(?:video|photo)/(\d+)", url or "")
    return m.group(1) if m else (url or "")


def bloque(posts: list[dict]) -> dict:
    """Misma regla del build (scripts/build_diagnostico_extendido_html.py): atípico = engagement > 5× mediana (piso 5)."""
    if not posts:
        return {"n_total": 0, "n_posts": 0, "engagement_total": 0, "engagement_mediana": 0, "atipicos": 0, "by_type": {}}
    engs = sorted(p["engagement"] for p in posts)
    umbral = max(engs[len(engs) // 2], 5) * 5
    tip = [p for p in posts if p["engagement"] <= umbral]
    e_tip = sorted(p["engagement"] for p in tip)
    by_type: dict[str, int] = {}
    for p in tip:
        by_type[p["type"]] = by_type.get(p["type"], 0) + 1
    return {"n_total": len(posts), "n_posts": len(tip), "engagement_total": sum(e_tip),
            "engagement_mediana": e_tip[len(e_tip) // 2] if e_tip else 0, "atipicos": len(posts) - len(tip),
            "by_type": by_type}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("periodo")
    ap.add_argument("--interno")
    ap.add_argument("--pagina")
    ap.add_argument("--json")
    a = ap.parse_args()
    carpeta = Path(a.interno or ROOT / "datos_internos" / a.periodo)
    pagina = Path(a.pagina or ROOT / a.periodo / "index.html")
    data = json.loads(re.search(r"const DATA = (\{.*?\});\s*\n", pagina.read_text(encoding="utf-8")).group(1))
    disponibles = tuple(x for x in interno.PLATAFORMAS if (carpeta / f"{x}.json").exists())
    internos = interno.cargar(carpeta, max_edad_horas=None, plataformas=disponibles)
    ini, fin = ventana(a.periodo)
    out = {"periodo": a.periodo, "pagina_generada": data.get("generated_at"), "redes": {}}
    print(f"═══ Comparación fuente OptiPlex vs página oficial {pagina} (generada {data.get('generated_at')}) ═══")

    for plat in ("instagram", "tiktok"):
        if plat not in internos:
            print(f"\n── {CAP[plat]}: sin captura interna en {carpeta} (no se compara) ──")
            continue
        d = internos[plat]
        res = interno.normalizar(plat, d)
        posts = [p for p in res["posts"] if p["timestamp"] and ini <= p["timestamp"] <= fin]
        for p in posts:
            if p["likes"] < 0:   # me gusta ocultos: la ingesta conservaría lo guardado
                p["likes"] = 0
            p["engagement"] = p["likes"] + p["comments"] + (p["shares"] if plat == "tiktok" else 0)
        pag_b, pag_a = data.get(plat) or {}, (data.get("accounts") or {}).get(CAP[plat]) or {}
        r = {"capturado": d["capturado"], "cuenta": {}, "agregados": {}, "por_post": [], "solo_interno": [],
             "solo_pagina": [], "faltantes": {}}
        print(f"\n── {CAP[plat]} · capturado {d['capturado']} · {len(posts)} posts en la ventana ──")

        # Cuenta
        for campo in ("seguidores", "siguiendo", "posts_totales", "nombre", "bio", "verified", "views_totales_90d"):
            vi, vp = str(res["account"].get(campo) or ""), str(pag_a.get(campo) or "")
            dif = (int(vi) - int(vp)) if vi.isdigit() and vp.isdigit() else None
            r["cuenta"][campo] = {"interno": vi or None, "pagina": vp or None, "dif": dif,
                                  "igual": vi == vp if vi and vp else None}
            marca = "=" if vi == vp else ("n/d" if not vi else ("≠" if dif is None else f"{dif:+d}"))
            print(f"  cuenta.{campo:18s} interno={vi[:40]!r:44s} página={vp[:40]!r:44s} {marca}")
        print(f"  (snapshot de la página: {pag_a.get('snapshot_fecha')})")

        # Agregados
        bi = bloque(posts)
        bp = {"n_total": (pag_b.get("n_posts") or 0) + len(pag_b.get("atipicos") or []), "n_posts": pag_b.get("n_posts"),
              "engagement_total": pag_b.get("engagement_total"), "engagement_mediana": pag_b.get("engagement_mediana"),
              "atipicos": len(pag_b.get("atipicos") or []),
              "by_type": dict(zip((pag_b.get("by_type") or {}).get("labels") or [], (pag_b.get("by_type") or {}).get("counts") or []))}
        for k in bi:
            r["agregados"][k] = {"interno": bi[k], "pagina": bp[k]}
            print(f"  agregado.{k:18s} interno={bi[k]!s:30s} página={bp[k]!s:30s} {'=' if bi[k] == bp[k] else '≠'}")

        # Por post (los que la página trae con detalle)
        por_clave = {clave_url(p["url"]) or p["id"]: p for p in posts}
        por_clave.update({p["id"]: p for p in posts})
        ref = {}
        for lista in ("top5", "worst5", "atipicos"):
            for x in pag_b.get(lista) or []:
                ref.setdefault(clave_url(x["url"]), x)
        for k, x in ref.items():
            p = por_clave.get(k)
            sh_p = (x.get("engagement") or 0) - (x.get("likes") or 0) - (x.get("comentarios") or 0)
            if not p:
                r["solo_pagina"].append({"url": x["url"], "fecha": x.get("fecha"), "tipo": x.get("tipo"),
                                         "likes": x.get("likes"), "engagement": x.get("engagement")})
                continue
            fila = {"url": x["url"], "fecha": x.get("fecha"),
                    "likes": [p["likes"], x.get("likes")], "comentarios": [p["comments"], x.get("comentarios")],
                    "compartidos": [p["shares"], sh_p] if plat == "tiktok" else None,
                    "engagement": [p["engagement"], x.get("engagement")],
                    "vistas_interno": p["extra"].get("playCount"), "guardados_interno": p["extra"].get("collectCount"),
                    "faltan": p.get("_faltan")}
            r["por_post"].append(fila)
        vistos = set(ref)
        for p in posts:
            if clave_url(p["url"]) not in vistos and p["id"] not in vistos:
                r["solo_interno"].append({"url": p["url"], "fecha": p["timestamp"].astimezone(BG).date().isoformat(),
                                          "tipo": p["type"], "likes": p["likes"], "comentarios": p["comments"],
                                          "compartidos": p["shares"], "vistas": p["extra"].get("playCount"),
                                          "guardados": p["extra"].get("collectCount"), "faltan": p.get("_faltan")})
        for p in posts:
            for f in p.get("_faltan") or []:
                r["faltantes"][f] = r["faltantes"].get(f, 0) + 1
        print(f"  por post (top5/worst5/atípicos de la página): {len(r['por_post'])} emparejados, "
              f"{len(r['solo_pagina'])} solo en la página, {len(r['solo_interno'])} solo en la captura (sin detalle en la página)")
        for f in sorted(r["por_post"], key=lambda f: -abs(f["engagement"][0] - (f["engagement"][1] or 0))):
            dl = f["likes"][0] - (f["likes"][1] or 0)
            dc = f["comentarios"][0] - (f["comentarios"][1] or 0)
            de = f["engagement"][0] - (f["engagement"][1] or 0)
            extra = f"  compartidos {f['compartidos'][0]} vs {f['compartidos'][1]}" if f["compartidos"] else ""
            extra += f"  vistas(int)={f['vistas_interno']} guardados(int)={f['guardados_interno']}" if plat == "tiktok" else ""
            print(f"    {f['fecha']} {clave_url(f['url']):22s} likes {f['likes'][0]} vs {f['likes'][1]} ({dl:+d})  "
                  f"coment {f['comentarios'][0]} vs {f['comentarios'][1]} ({dc:+d})  eng {de:+d}{extra}")
        for x in r["solo_pagina"]:
            print(f"    SOLO EN LA PÁGINA: {x['fecha']} {x['url']} ({x['tipo']}, eng {x['engagement']})")
        for x in r["solo_interno"]:
            print(f"    solo captura: {x['fecha']} {clave_url(x['url'])} {x['tipo']} likes={x['likes']} com={x['comentarios']}"
                  + (f" sh={x['compartidos']} vistas={x['vistas']} guard={x['guardados']}" if plat == "tiktok" else ""))
        print(f"  métricas no leídas por el lector (se conservarían de Supabase): {r['faltantes'] or 'ninguna'}")
        out["redes"][plat] = r

    if a.json:
        Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
