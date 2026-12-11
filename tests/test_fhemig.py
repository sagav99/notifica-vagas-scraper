from datetime import date
from decimal import Decimal
from pathlib import Path

from notifica_vagas_scraper.fontes import fhemig

FIX = Path(__file__).parent / "fixtures" / "fhemig"


def _ler(n: str) -> str:
    return (FIX / f"regulamento_{n}.txt").read_text()


def test_barbacena_17_cargos_medicos_com_vencimento():
    r = fhemig.interpretar(_ler("198"), "198")
    assert r is not None
    assert (r.municipio, r.edital) == ("Barbacena", "198/2026")
    assert (r.inscricoes_inicio, r.inscricoes_fim) == (date(2026, 12, 11), date(2026, 12, 17))
    assert len(r.cargos) == 17
    assert all(c.vencimento is not None for c in r.cargos)
    g = r.cargos[0]
    assert (g.cargo, g.nivel, g.horas, g.quantidade, g.vencimento) == ("Médico Generalista", "MED I", 24, 4, Decimal("4806.16"))


def test_bambui_3_cargos():
    r = fhemig.interpretar(_ler("199"), "199")
    assert r is not None and r.municipio == "Bambuí"
    assert [(c.cargo, c.horas, c.vencimento) for c in r.cargos] == [
        ("Médico Generalista", 24, Decimal("4806.16")), ("Médico Clínico", 12, Decimal("3635.74")), ("Médico Clínico", 24, Decimal("7040.85")),
    ]


def test_sem_periodo_ou_sem_cargo_medico_devolve_none():
    assert fhemig.interpretar("Localidade: Belo Horizonte / Minas Gerais AGAS I / A 40h Assistente Social 01", "1") is None
    assert fhemig.interpretar("texto qualquer", "2") is None


def test_listar_regulamentos_pega_so_o_regulamento_e_nao_os_resultados():
    html = ('<a href="/files/3714/Regulamento-198/43288/Regulamento-nº-198/2026---CHB.pdf">r</a>'
            '<a href="/files/3714/Regulamento-198/43300/Resultado-Preliminar-da-1ª-Etapa.pdf">res</a>')
    achados = fhemig.listar_regulamentos(html)
    assert list(achados) == ["198"] and "%C2%BA" in achados["198"]


def test_sabara_nome_de_cargo_nao_engole_a_linha_seguinte():
    r = fhemig.interpretar(_ler("194"), "194")
    assert r is not None and r.municipio == "Sabará"
    nomes = [c.cargo for c in r.cargos]
    assert nomes[0] == "Médico Anestesiologista" and nomes[2] == "Médico Cirurgia da Mão"
    assert len(r.cargos) == 3 and all("Fisioterapeuta" not in n for n in nomes)
    assert (r.inscricoes_inicio, r.inscricoes_fim) == (date(2026, 12, 14), date(2026, 12, 18))


def test_cargo_so_com_vagas_imediatas_sem_cadastro_de_reserva():
    txt = ("Localidade: Sabará / Minas Gerais Período para recebimento das inscrições 14/12/2026 a 18/12/2026 "
           "MED I / A 24h Médico Generalista 02 vagas MED III / A 12h Médico Clínico 01 MED VI / A 24hs Médico Geriatra cadastro de reserva "
           "AGAS III 30H Fisioterapeuta 01 + cadastro de reserva 3. DAS ETAPAS "
           "MED I/ 24h / semanais – R$ 4.806,16 MED III/ 12h / semanais – R$ 3.635,74 MED VI/ 24h / semanais – R$ 13.212,64")
    r = fhemig.interpretar(txt, "9")
    assert r is not None
    assert [(c.cargo, c.quantidade) for c in r.cargos] == [("Médico Generalista", 2), ("Médico Clínico", 1), ("Médico Geriatra", None)]


def test_rodape_de_pagina_no_meio_da_tabela_nao_perde_cargo():
    txt = ("Localidade: Sabará / Minas Gerais Período para recebimento das inscrições 14/12/2026 a 18/12/2026 "
           "MED I / A 24h Médico Generalista 04 + cadastro de reserva "
           "Regulamento N° 198/2026 - CHB - MED (153544761) SEI 2270.01.0078438/2026-82 / pg. 2 "
           "MED III / A 12h Médico Clínico 01 + cadastro de reserva 3. DAS ETAPAS "
           "MED I/ 24h / semanais – R$ 4.806,16 MED III/ 12h / semanais – R$ 3.635,74")
    r = fhemig.interpretar(txt, "7")
    assert r is not None and [c.cargo for c in r.cargos] == ["Médico Generalista", "Médico Clínico"]


def test_listar_regulamentos_aceita_outro_ano():
    html = '<a href="/files/9/Regulamento-5/1/Regulamento-nº-5/2027---X.pdf">r</a>'
    assert list(fhemig.listar_regulamentos(html)) == ["5"]
