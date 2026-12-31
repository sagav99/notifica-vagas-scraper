"""Dia da semana -> tipo do post do resumo semanal (sábado = abertura, domingo = fechamento, seg a sex = vaga do dia)."""

import importlib.util
from datetime import date
from pathlib import Path

_spec = importlib.util.spec_from_file_location("postar_resumo_semanal", Path(__file__).resolve().parent.parent / "scripts" / "postar_resumo_semanal.py")
postar = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(postar)


def test_sabado_e_abertura():
    assert postar.tipo_do_dia(date(2026, 11, 14)) == "abertura"


def test_domingo_e_fechamento():
    assert postar.tipo_do_dia(date(2026, 11, 15)) == "fechamento"


def test_dia_util_e_post_da_vaga_do_dia():
    assert postar.tipo_do_dia(date(2026, 11, 13)) == "vaga"  # sexta
    assert postar.tipo_do_dia(date(2026, 11, 9)) == "vaga"  # segunda


def test_slides_esperados_por_tipo():
    # post da vaga do dia = 6 slides desde 07/12 (slide 2 "Tudo sobre a vaga"); sem "Comente VAGA" (09/12) sai com 5
    assert postar.SLIDES_POR_TIPO == {"abertura": 7, "fechamento": 7, "vaga": 6}
    assert postar.SLIDES_ACEITOS == {"vaga": {5, 6}, "abertura": set(range(6, 11)), "fechamento": set(range(6, 11))}
