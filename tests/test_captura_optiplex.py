"""Pruebas de la captura de TikTok del OptiPlex (scripts/captura_optiplex.py): primero el lector común sin Chrome
(~/ops/tiktok-ytdlp, decisión de Kevin 28-dic-2026) y Chrome solo de respaldo. Sin red: lectores falsos.
Corre con pytest o directo: python3 tests/test_captura_optiplex.py"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import captura_optiplex as cap  # noqa: E402

PID = "7715581544655719701"   # 2026-12-04


def captura(origen="json", vistas=12900):
    return {"perfil": {"usuario": "comapanco", "nombre": "Comapan 🍞", "bio": "Pan", "bio_link": None,
                       "verificado": False, "seguidores": 7673, "siguiendo": 94, "videos": 437, "corazones": 46820},
            "items": [{"id": PID, "url": f"https://www.tiktok.com/@comapanco/video/{PID}", "fecha": "2026-12-04",
                       "vistas": vistas, "tipo": "video", "fijado": False}],
            "leidos": {PID: {"origen": origen, "vistas": vistas, "me_gusta": 385, "comentarios": 8, "compartidos": 9,
                             "guardados": 28, "texto": "Navidad #NavidadComapantástica",
                             "hashtags": ["NavidadComapantástica"], "create_time": None, "duracion": 28,
                             "portada": "https://cdn/c.jpg", "fijado": False}}}


class Lector:
    def __init__(self, nombre, d=None, fallo=None):
        self.nombre, self.d, self.fallo, self.llamadas = nombre, d, fallo, 0

    def __call__(self, desde, crudos):
        self.llamadas += 1
        if self.fallo:
            raise cap.Fallo(self.fallo)
        return cap.LecturaTT(self.d, "LEIDO 1", self.nombre, self.nombre, crudos / "x.json")


def correr(*lectores):
    with tempfile.TemporaryDirectory() as t:
        return cap.capturar_tt("2026-11-30", Path(t), lectores=lectores)


def test_usa_el_lector_comun_y_no_abre_chrome():
    comun, chrome = Lector("optiplex-ytdlp", captura()), Lector("optiplex-chrome", captura())
    author, items, info = correr(comun, chrome)
    assert chrome.llamadas == 0
    it = items[0]
    assert (it["playCount"], it["diggCount"], it["commentCount"], it["shareCount"], it["collectCount"]) == \
        (12900, 385, 8, 9, 28)
    assert it["fuente"] == "optiplex-ytdlp" and it["_tolerancia"] == {}
    assert it["createTimeISO"].startswith("2026-12-04")
    assert author["fans"] == 7673 and info["lector"] == "optiplex-ytdlp"


def test_si_el_lector_comun_falla_usa_chrome():
    comun = Lector("optiplex-ytdlp", fallo="TikTok no entregó ninguna publicación")
    chrome = Lector("optiplex-chrome", captura(origen="pantalla", vistas="12.9K"))
    _, items, info = correr(comun, chrome)
    assert chrome.llamadas == 1 and info["lector"] == "optiplex-chrome"
    assert items[0]["fuente"] == "optiplex-chrome" and items[0]["_tolerancia"] == {"playCount": 51}
    assert "ninguna publicación" in info["respaldo_por"]


def test_si_fallan_los_dos_la_red_falla_con_los_dos_motivos():
    try:
        correr(Lector("a", fallo="lista vacía"), Lector("b", fallo="bloqueo en tiktok"))
    except cap.Fallo as e:
        assert "lista vacía" in str(e) and "bloqueo en tiktok" in str(e)
    else:
        raise AssertionError("debió fallar")


def test_captura_sin_formato_esperado_falla():
    try:
        correr(Lector("a", {"items": "x"}))
    except cap.Fallo as e:
        assert "formato" in str(e)
    else:
        raise AssertionError("debió fallar")


def lector_falso(carpeta: Path, codigo: str) -> Path:
    f = carpeta / "lector_falso.py"
    f.write_text("import json, sys\nargs = sys.argv[1:]\nsalida = args[args.index('--salida') + 1]\n" + codigo)
    return f


def test_lector_comun_corre_el_script_y_devuelve_lo_que_escribio():
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        cap.TT_PY, cap.LECTOR_TT = Path(sys.executable), lector_falso(
            t, "json.dump({'items': [], 'leidos': {}, 'pedido': args}, open(salida, 'w'))\nprint('LEIDO 0')")
        lectura = cap.leer_tt_comun("2026-11-30", t)
        assert lectura.final == "LEIDO 0" and lectura.fuente == "optiplex-ytdlp"
        assert lectura.d["pedido"][:4] == ["perfil", "comapanco", "--desde", "2026-11-30"]
        assert (t / "tiktok_lector.log").read_text().strip() == "LEIDO 0"


def test_lector_comun_que_dice_fallo_es_fallo():
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        cap.TT_PY, cap.LECTOR_TT = Path(sys.executable), lector_falso(t, "print('FALLO: captcha')")
        try:
            cap.leer_tt_comun("2026-11-30", t)
        except cap.Fallo as e:
            assert "captcha" in str(e)
        else:
            raise AssertionError("debió fallar")


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_") and callable(f):
            f()
            print("ok", n)
