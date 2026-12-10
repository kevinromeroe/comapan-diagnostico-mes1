"""Tests de la fuente OptiPlex (pipeline/extract/interno.py) y de ingest_monthly.py --interno, con Supabase y Apify
falsos: no se escribe nada real. Corre con pytest o directo: python3 tests/test_interno.py"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline.extract import interno  # noqa: E402

AHORA = datetime.now(timezone.utc).isoformat(timespec="seconds")


class FakeSB:
    def __init__(self, posts=None, accounts=None):
        self.posts = {p["id"]: p for p in (posts or [])}
        self.accounts = accounts or []
        self.upserts, self.deletes, self.updates = [], [], []

    def select(self, table, filter="", columns="*", limit=None):
        if table == "posts" and "id=in.(" in filter:
            ids = filter.split("id=in.(")[1].rstrip(")").split(",")
            return [self.posts[i] for i in ids if i in self.posts]
        if table == "accounts":
            plat = [x.split("=eq.")[1] for x in filter.split("&") if x.startswith("platform=")]
            return [a for a in self.accounts if not plat or a["platform"] == plat[0]]
        return []

    def upsert(self, table, rows, on_conflict=None):
        self.upserts.append((table, rows))
        return rows

    def delete(self, table, filter):
        self.deletes.append((table, filter))

    def update(self, table, filter, patch):
        self.updates.append((table, filter, patch))


def _tt_item(pid="7580000000000000000", **kw):
    it = {"id": pid, "text": "hola #panchi", "createTimeISO": "2026-12-03T15:00:00.000Z",
          "webVideoUrl": f"https://www.tiktok.com/@comapanco/video/{pid}", "diggCount": 10, "commentCount": 2,
          "shareCount": None, "playCount": 1200, "collectCount": None, "hashtags": [{"name": "panchi"}],
          "videoMeta": {"coverUrl": None}, "authorMeta": {"name": "comapanco", "fans": 6400}, "_tolerancia": {"playCount": 50}}
    it.update(kw)
    return it


def _ig_item(pid="111", **kw):
    it = {"id": pid, "shortCode": "Abc", "url": "https://www.instagram.com/p/Abc/", "timestamp": "2026-12-02T15:00:00.000Z",
          "type": "Image", "caption": "x", "likesCount": -1, "commentsCount": 3, "displayUrl": "http://img",
          "videoPlayCount": None, "metaData": {"username": "comapan_co", "followersCount": 13629}}
    it.update(kw)
    return it


def test_conserva_lo_no_leido_y_abreviados():
    d = {"perfil": {"name": "comapanco"}, "items": [_tt_item()], "capturado": AHORA}
    res = interno.normalizar("tiktok", d)
    p = res["posts"][0]
    assert set(p["_faltan"]) >= {"shares", "collectCount", "media_url"}
    assert p["extra"]["collectCount"] is None
    sb = FakeSB(posts=[{"id": p["id"], "likes": 9, "comments": 2, "shares": 4, "views": 1234, "media_url": "http://old",
                        "caption": "hola", "hashtags": ["panchi"], "raw": {"extra": {"collectCount": 7}}}])
    c = interno.conservar_metricas(sb, "tiktok", [p])
    assert p["shares"] == 4 and p["extra"]["collectCount"] == 7 and p["media_url"] == "http://old"
    assert p["extra"]["playCount"] == 1234            # «1.2K» ≈ 1234 guardado (exacto) → se queda el guardado
    assert p["likes"] == 10                           # leído exacto → manda lo leído
    assert p["engagement"] == 10 + 2 + 4
    assert "_faltan" not in p and "_tol" not in p
    assert c["abreviados_conservados"] == 1


def test_ig_me_gusta_ocultos_y_sin_previo():
    d = {"perfil": {"username": "comapan_co"}, "items": [_ig_item()], "capturado": AHORA}
    p = interno.normalizar("instagram", d)["posts"][0]
    sb = FakeSB(posts=[{"id": "111", "likes": 50, "comments": 1, "shares": 0, "views": None, "raw": {}}])
    interno.conservar_metricas(sb, "instagram", [p])
    assert p["likes"] == 50 and p["comments"] == 3 and p["engagement"] == 53
    p2 = interno.normalizar("instagram", d)["posts"][0]
    c = interno.conservar_metricas(FakeSB(), "instagram", [p2])
    assert c["sin_valor_previo"] == 1


def test_cuenta_sin_posts_y_completar():
    d = {"perfil": {"username": "comapan_co", "followersCount": 13629}, "items": [], "capturado": AHORA}
    res = interno.normalizar("instagram", d)
    assert res["posts"] == [] and res["account"]["seguidores"] == "13629"
    fila = {"client_id": "comapan", "period_id": "2026-12", "platform": "instagram", "followers": 13629,
            "posts_total": None, "category": None, "raw": {}, "snapshot_at": "2026-12-07"}
    sb = FakeSB(accounts=[{"platform": "instagram", "followers": 13000, "posts_total": 2375, "category": "Food & Drink"}])
    interno.completar_cuenta(sb, "comapan", "instagram", fila)
    assert fila["followers"] == 13629 and fila["posts_total"] == 2375 and fila["category"] == "Food & Drink"


def test_cargar_rechaza_viejo_o_faltante():
    with tempfile.TemporaryDirectory() as t:
        try:
            interno.cargar(t)
            raise AssertionError("debió fallar")
        except interno.FuenteInternaError:
            pass
        for plat in interno.PLATAFORMAS:
            Path(t, f"{plat}.json").write_text(json.dumps({"perfil": {}, "items": [], "capturado": "2026-01-01T00:00:00+00:00"}))
        try:
            interno.cargar(t, 96)
            raise AssertionError("debió fallar por vieja")
        except interno.FuenteInternaError:
            pass


def test_cargar_con_respaldo_separa_lo_usable_de_lo_que_va_a_apify():
    with tempfile.TemporaryDirectory() as t:
        Path(t, "instagram.json").write_text(json.dumps({"fuente": "x", "capturado": AHORA, "perfil": {}, "items": []}))
        usables, motivos = interno.cargar_con_respaldo(t, 96)
        assert set(usables) == {"instagram"}
        assert set(motivos) == {"tiktok"} and "falta" in motivos["tiktok"]
        Path(t, "tiktok.json").write_text(json.dumps({"perfil": {}, "items": [], "capturado": "2026-01-01T00:00:00+00:00"}))
        usables, motivos = interno.cargar_con_respaldo(t, 96)
        assert set(usables) == {"instagram"} and "más viejo" in motivos["tiktok"]
    usables, motivos = interno.cargar_con_respaldo("/no/existe", 96)
    assert usables == {} and set(motivos) == {"instagram", "tiktok"}


def test_ingest_usa_apify_solo_en_la_red_que_falta():
    import scripts.ingest_monthly as m
    with tempfile.TemporaryDirectory() as t:
        Path(t, "instagram.json").write_text(json.dumps({"fuente": "x", "capturado": AHORA, "perfil": {"username": "comapan_co"},
                                                         "items": [_ig_item(likesCount=40)]}))
        sb, llamados = FakeSB(), []

        class FakeApify:
            def __init__(self, token): pass

            def run_actor_sync(self, actor_id, inp, max_total_charge_usd=None):
                llamados.append(actor_id)
                return []

        orig = (m.Supabase, m.ApifyClient, m.require_env, m._dl_thumb, sys.argv)
        m.Supabase, m.ApifyClient, m.require_env = (lambda: sb), FakeApify, (lambda n: "x")
        m._dl_thumb = lambda *a: None
        sys.argv = ["ingest_monthly.py", "--period", "2026-12", "--interno", t]
        try:
            m.main()
        finally:
            m.Supabase, m.ApifyClient, m.require_env, m._dl_thumb, sys.argv = orig
    cfg = m.load_client("comapan")["platforms"]
    assert cfg["instagram"]["apify"]["actor_id"] not in llamados            # IG vino del OptiPlex
    assert cfg["tiktok"]["apify"]["profile"]["actor_id"] in llamados        # TikTok falta → respaldo Apify


def test_ingest_interno_no_borra_y_no_llama_apify_para_ig_tt(monkeypatch=None):
    import scripts.ingest_monthly as m
    with tempfile.TemporaryDirectory() as t:
        Path(t, "instagram.json").write_text(json.dumps({"fuente": "x", "capturado": AHORA, "perfil": {"username": "comapan_co"},
                                                         "items": [_ig_item(likesCount=40)]}))
        Path(t, "tiktok.json").write_text(json.dumps({"fuente": "x", "capturado": AHORA, "perfil": {"name": "comapanco"},
                                                      "items": [_tt_item()]}))
        sb = FakeSB()
        llamados = []

        class FakeApify:
            def __init__(self, token): pass

            def run_actor_sync(self, actor_id, inp, max_total_charge_usd=None):
                llamados.append(actor_id)
                return []

        orig = (m.Supabase, m.ApifyClient, m.require_env, m._dl_thumb, sys.argv)
        m.Supabase, m.ApifyClient, m.require_env = (lambda: sb), FakeApify, (lambda n: "x")
        m._dl_thumb = lambda *a: None
        sys.argv = ["ingest_monthly.py", "--period", "2026-12", "--interno", t]
        try:
            assert m.main() == 0
        finally:
            m.Supabase, m.ApifyClient, m.require_env, m._dl_thumb, sys.argv = orig
    cfg = m.load_client("comapan")["platforms"]
    assert cfg["instagram"]["apify"]["actor_id"] not in llamados
    assert cfg["tiktok"]["apify"]["profile"]["actor_id"] not in llamados
    assert cfg["linkedin"]["apify"]["actor_id"] in llamados          # FB y LinkedIn siguen por Apify
    assert not [d for d in sb.deletes if d[0] == "posts"]             # nada de _quitar_borrados
    posts = [r for tb, rows in sb.upserts if tb == "posts" for r in rows]
    assert {r["platform"] for r in posts} == {"instagram", "tiktok"}
    assert all("_faltan" not in (r["raw"] or {}) for r in posts)


if __name__ == "__main__":
    for nombre, fn in list(globals().items()):
        if nombre.startswith("test_"):
            fn()
            print("ok", nombre)
