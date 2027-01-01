"""Coletor nacional ProSeleta (2027-01-01): títulos e páginas reais vistos na varredura de 01/01/2027."""

import pytest

import rodar_proseleta_nacional as script
from notifica_vagas_scraper.fontes import proseleta


@pytest.mark.parametrize(
    "titulo, municipio, uf",
    [
        ("Concurso Público - 002/2026 - PREFEITURA DO MUNICÍPIO DE BORBOREMA - SP", "Borborema", "SP"),
        ("Concurso Público - 001/2026 - PREFEITURA MUNICIPAL DE MESÓPOLIS-SP", "Mesópolis", "SP"),
        ("Prefeitura Municipal de Patis/MG", "Patis", "MG"),
        ("Concurso Público - 01/2026 - Prefeitura Municipal de Santa Luzia - PB", "Santa Luzia", "PB"),
    ],
)
def test_municipio_e_uf_do_titulo(titulo, municipio, uf):
    assert proseleta.extrair_municipio_uf_orgao(titulo, script.montar_tenant(846, "COTEC"))[:2] == (municipio, uf)


def test_banca_conhecida_mantem_a_chave_para_nao_gravar_em_dobro():
    assert script.montar_tenant(797, "qualquer").chave == "igeduc"
    assert script.montar_tenant(361, "qualquer").chave == "objetiva"
    assert script.montar_tenant(13, "qualquer").chave == "acaobahia"
    assert script.montar_tenant(877, "NOVARE").chave == "ps877"


def test_municipio_cru_no_inicio():
    assert script.municipio_do_inicio("FRANCA - CONCURSO PÚBLICO - 13/2026") == "Franca"
    assert script.municipio_do_inicio("VESTIBULAR - FACULDADE DE CIÊNCIAS MÉDICAS") is None


def test_uf_escrita_na_pagina():
    assert script.uf_na_pagina("Solânea", "<p>Município de Solânea/PB</p>") == "PB"
    assert script.uf_na_pagina("Bonito", "<p>Bonito - PE</p><p>Bonito/MS</p>") is None  # duas UFs: não chuta
    assert script.uf_na_pagina("Serrinha", "<p>Prefeitura de Serrinha, Estado da Bahia</p>") == "BA"
    assert script.uf_na_pagina("Serrinha", "<p>Prefeitura de Serrinha</p>") is None


def _v(cargo):
    return proseleta.VagaTabela(None, cargo, None, None, None, None, None, True, None)


def test_cargo_sem_a_cidade_colada():
    assert script.limpar_cargo("MÉDICO AMBULATORIAL - Jurema - PE", "Jurema", "PE") == "MÉDICO AMBULATORIAL"
    assert script.limpar_cargo("MÉDICO PLANTONISTA - Custódia (PE)", "Custódia", "PE") == "MÉDICO PLANTONISTA"
    assert script.limpar_cargo("Médico - ESF - PATIS", "Patis", "MG") == "Médico - ESF"


def test_so_grava_o_que_falta():
    novas = script.so_as_novas([_v("Médico Clínico Geral – 20h"), _v("Médico Clínico Geral – 40h")], ["Médico Clínico Geral (40h)"])
    assert [v.cargo for v in novas] == ["Médico Clínico Geral – 20h"]
    assert script.so_as_novas([_v("MÉDICO PSIQUIATRA")], ["Médico - Psiquiatra"]) == []
    assert script.so_as_novas([_v("Médico Trauma-Ortopedista")], ["Médico Traumato-Ortopedista"]) == []
    # "Médico" puro não engole as especialidades, e cada vaga nossa gasta uma linha só
    assert len(script.so_as_novas([_v("Médico"), _v("Médico Pediatra"), _v("Médico Pediatra Plantonista")], ["Médico", "Médico Pediatra"])) == 1
