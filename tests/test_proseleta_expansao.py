"""Expansão de cobertura (2026-12-23): tenants ProSeleta de GO/MT/RJ/PE/BA/AL/MA/TO e bancas de SC/SP/MG que o parser genérico
não lia. Fixtures reais salvas por curl em 23/12/2026 (listagens `/index/abertos/` e `/index/1/`, detalhes com médico)."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

import rodar_proseleta_sul as script
from notifica_vagas_scraper.classificar_medico import eh_cargo_medico, eh_medico_para_coleta
from notifica_vagas_scraper.fontes import proseleta
from notifica_vagas_scraper.fontes.proseleta import TENANTS
from notifica_vagas_scraper.ufs import UFS_COLETA_BANCAS, UFS_EXPANSAO, UFS_PROJETO

FIX = Path(__file__).parent / "fixtures" / "proseleta_expansao"


def _ler(nome: str) -> str:
    return proseleta.decodificar((FIX / nome).read_bytes())


def _itens(chave: str) -> dict[int, proseleta.ItemListagemTenant]:
    listas = [
        proseleta.listar_processos_abertos(_ler(f"{chave}_abertos.html"), chave, em_abertos=True),
        proseleta.listar_processos_abertos(_ler(f"{chave}_andamento.html"), chave),
    ]
    return {i.processo_id: i for i in proseleta.mesclar_listagens(*listas)}


def _medicos(nome: str) -> list[proseleta.VagaTabela]:
    return [v for v in proseleta.listar_vagas_tabela(_ler(nome)) if eh_cargo_medico(v.cargo)]


GENERICO = TENANTS["ipge"]


@pytest.mark.parametrize(
    "titulo, esperado",
    [
        ("CONCURSO PÚBLICO - 001/2026 - PREFEITURA MUNICIPAL DE CANAPI - AL", ("Canapi", "AL", "Prefeitura Municipal de Canapi")),
        ("CONCURSO PÚBLICO - 001/2026 - PREFEITURA MUNICIPAL DE SERRINHA", ("Serrinha", None, "Prefeitura Municipal de Serrinha")),
        ("Concurso Público - 01/2026 - MUNICÍPIO DE CORUMBAÍBA", ("Corumbaíba", None, "Prefeitura Municipal de Corumbaíba")),
        ("Concurso Público - 01/26 - MUNICÍPIO PIRANHAS - GO", ("Piranhas", "GO", "Prefeitura Municipal de Piranhas")),
        (
            "Secretaria de Saúde de Bonito (PE) - 2026 Seleção pública simplificada para provimento de funções no âmbito da Secretaria de Saúde de Bonito (PE).",
            ("Bonito", "PE", "Secretaria Municipal de Saúde de Bonito"),
        ),
        (
            "Município de Custódia (PE) Concurso Público para o provimento de 384 vagas imediatas e a formação de cadastro de reserva com 819 vagas, totalizando 1.203 vagas",
            ("Custódia", "PE", "Prefeitura Municipal de Custódia"),
        ),
        (
            "Concurso Público - 001/2026 - Prefeitura de São Miguel dos Milagres AVISO IMPORTANTE  RETIFICAÇÃO DO EDITAL E REEMBOLSO",
            ("São Miguel dos Milagres", None, "Prefeitura Municipal de São Miguel dos Milagres"),
        ),
        ("Processo Seletivo - Prefeitura de Videira SC", ("Videira", "SC", "Prefeitura Municipal de Videira")),
        ("Processo Seletivo Professores - Prefeitura de Videira-SC", ("Videira", "SC", "Prefeitura Municipal de Videira")),
        ("Concurso Público 01/2026 - Prefeitura de Agronômica SC", ("Agronômica", "SC", "Prefeitura Municipal de Agronômica")),
        ("CONCURSO PÚBLICO - 001/2026 - SÃO PEDRO DA UNIÃO/MG", ("São Pedro da União", "MG", "Prefeitura Municipal de São Pedro da União")),
        ("Prefeitura Municipal de Santa Teresa/ES", ("Santa Teresa", "ES", "Prefeitura Municipal de Santa Teresa")),
        ("Concurso Público - 01/2026 - PREFEITURA MUNICIPAL DE JUREMA - PE", ("Jurema", "PE", "Prefeitura Municipal de Jurema")),
    ],
)
def test_titulo_generico_municipio_uf_orgao(titulo, esperado):
    assert proseleta.extrair_municipio_uf_orgao(titulo, GENERICO) == esperado


@pytest.mark.parametrize(
    "titulo",
    [
        "Concurso Público - 01/2026 - CÂMARA MUNICIPAL DE ITAPERUNA - RJ",
        "PROCURADORIA GERAL DO ESTADO DE PERNAMBUCO (PGE-PE) Seleção Pública para o provimento de 26 vagas de estágio",
        "Processo Seletivo - CONSMEPI",
        "Concurso Público - Edital nº 001/2026 - Secretaria Municipal de Educação, Esporte e Lazer Barra do Garças - MT",
    ],
)
def test_titulo_generico_que_nao_e_prefeitura_nao_vira_municipio(titulo):
    assert proseleta.extrair_municipio_uf_orgao(titulo, GENERICO)[0] is None


def test_tenants_novos_e_ufs_de_coleta():
    for chave in ("ipge", "igeduc", "itame", "facet", "seleconmt", "acaobahia", "icapto", "inbraedem", "talent", "aplicativa", "aigle", "access", "ibdo", "indepac"):
        assert chave in TENANTS
        assert TENANTS[chave].formato_titulo == "generico"
    assert set(UFS_EXPANSAO).isdisjoint(UFS_PROJETO)
    assert len(set(UFS_COLETA_BANCAS)) == 27  # as 22 UFs novas + as 5 do projeto = Brasil inteiro
    # a descoberta por Serper/OCM continua nas 5 UFs: não pode herdar a expansão
    assert set(UFS_PROJETO) == {"MG", "SP", "PR", "SC", "RS"}


def test_decodificar_cp1252_preserva_travessao():
    assert proseleta.decodificar("Clínico Geral – 20h".encode("cp1252")) == "Clínico Geral – 20h"


def test_ipge_listagem_serrinha_sem_uf_e_canapi_com_uf():
    itens = _itens("ipge")
    assert (itens[28].municipio, itens[28].uf) == ("Serrinha", None)
    assert (itens[27].municipio, itens[27].uf) == ("Canapi", "AL")
    assert itens[27].inscricoes_fim == date(2027, 1, 11)
    medicos = _medicos("ipge_detalhe_27.html")
    assert [(v.cargo, v.salario) for v in medicos] == [("Médico Clínico Geral", Decimal("2500.00"))]


def test_igeduc_titulos_com_uf_entre_parenteses():
    itens = _itens("igeduc")
    assert (itens[197].municipio, itens[197].uf) == ("Bonito", "PE")
    assert (itens[192].municipio, itens[192].uf) == ("Custódia", "PE")
    assert (itens[190].municipio, itens[190].uf) == ("Parnaíba", "PI")
    nomes = [v.cargo for v in _medicos("igeduc_detalhe_197.html")]
    assert any("PLANTONISTA" in n for n in nomes) and any("ATENÇÃO PRIMÁRIA" in n for n in nomes)
    custodia = _medicos("igeduc_detalhe_192.html")
    assert custodia and custodia[0].salario == Decimal("8000.00")


def test_itame_goias_uf_padrao_e_tres_cargos_medicos():
    itens = _itens("itame")
    assert (itens[40].municipio, itens[40].uf) == ("Corumbaíba", "GO")
    assert itens[40].inscricoes_inicio == date(2027, 1, 4)  # abre em breve: entra pela listagem "em andamento"
    assert len(_medicos("itame_detalhe_40.html")) == 3


def test_facet_pernambuco_salarios_por_especialidade():
    itens = _itens("facet")
    assert (itens[57].municipio, itens[57].uf) == ("Jurema", "PE")
    salarios = {v.cargo: v.salario for v in _medicos("facet_detalhe_57.html")}
    assert salarios["MÉDICO AMBULATORIAL - Jurema - PE"] == Decimal("8000.00")
    assert salarios["MÉDICO CARDIOLOGISTA - Jurema - PE"] == Decimal("6500.00")


def test_acaobahia_italva_rj():
    itens = _itens("acaobahia")
    assert (itens[66].municipio, itens[66].uf) == ("Italva", "RJ")
    assert itens[66].inscricoes_fim == date(2026, 12, 29)
    assert {v.cargo for v in _medicos("acaobahia_detalhe_66.html")} >= {"Médico ESF", "Médico Clínico-Geral- Plantonista"}


def test_coleta_nao_grava_cargo_tecnico_que_so_casa_por_raiz_de_especialidade():
    tabela = proseleta.listar_vagas_tabela(_ler("acaobahia_detalhe_66.html"))
    assert any(v.cargo == "Técnico em Imobilização Ortopédica" for v in tabela)
    assert eh_cargo_medico("Técnico em Imobilização Ortopédica")  # a regra espelhada do site deixa passar...
    assert not eh_medico_para_coleta("Técnico em Imobilização Ortopédica")  # ...a da coleta em lote não
    assert eh_medico_para_coleta("Médico Pediatra — Plantonista") and eh_medico_para_coleta("Cardiologista")


def test_icapto_sambaiba_ma():
    itens = _itens("icapto")
    assert (itens[212].municipio, itens[212].uf) == ("Sambaíba", "MA")
    assert {v.cargo for v in _medicos("icapto_detalhe_212.html")} >= {"Médico Clínico Geral", "Pediatra", "Ginecologista"}


def test_selecon_mt_layout_em_cartoes_e_cargo_no_titulo():
    itens = _itens("seleconmt")
    assert {105, 106, 108, 109} <= set(itens)
    barra = itens[106]
    assert (barra.municipio, barra.uf) == ("Barra do Garças", "MT")
    assert barra.numero_edital == "002/2026"
    assert itens[108].inscricoes_fim == date(2027, 1, 20)
    assert (itens[109].municipio, itens[109].uf) == ("Lucas do Rio Verde", "MT")
    # o detalhe do Selecon não tem tabela de cargos (só PDF): o cargo médico vem do título
    assert proseleta.listar_vagas_tabela(_ler("seleconmt_detalhe_106.html")) == []
    assert proseleta.cargo_medico_do_titulo(barra.titulo) == "Médico da Estratégia Saúde da Família - ESF"
    assert proseleta.cargo_medico_do_titulo(itens[108].titulo) is None


def test_talent_aplicativa_aigle_ampliam_sc_sp_mg():
    talent = _itens("talent")
    assert (talent[30].municipio, talent[30].uf) == ("Videira", "SC")
    assert {"Médico", "Médico Cardiologista"} <= {v.cargo for v in _medicos("talent_detalhe_30.html")}
    aplicativa = _itens("aplicativa")
    assert (aplicativa[55].municipio, aplicativa[55].uf) == ("Gastão Vidigal", "SP")
    assert (aplicativa[50].municipio, aplicativa[50].uf) == ("São Pedro da União", "MG")
    aigle = _itens("aigle")
    assert (aigle[35].municipio, aigle[35].uf) == ("Iomerê", "SC")
    assert all("\x96" not in v.cargo for v in _medicos("aigle_detalhe_35.html"))


def test_access_santa_teresa_es_e_ibdo_paraguacu_mg():
    access = _itens("access")
    assert (access[194].municipio, access[194].uf) == ("Santa Teresa", "ES")
    assert access[194].inscricoes_fim == date(2027, 1, 14)
    assert access[184].municipio is None and access[184].uf == "ES"  # Câmara Municipal: não vira município
    assert access[172].municipio is None  # Defensoria Pública do DF
    nomes = {v.cargo for v in _medicos("access_detalhe_194.html")}
    assert {"Médico Generalista", "Médico Cardiologista", "Médico Ginecologista/Obstetra"} <= nomes
    ibdo = _itens("ibdo")
    assert (ibdo[109].municipio, ibdo[109].uf) == ("Paraguaçu", "MG")
    assert any("ESF" in v.cargo and v.quantidade == 9 for v in _medicos("ibdo_detalhe_109.html"))
    indepac = _itens("indepac")
    assert (indepac[128].municipio, indepac[128].uf) == ("Divinolândia", "SP")
    assert indepac[133].municipio is None  # Instituto Municipal de Previdência


def test_inbraedem_retificacao_no_titulo_nao_vira_nome_de_municipio():
    itens = _itens("inbraedem")
    assert itens[4].municipio == "São Miguel dos Milagres"
    assert itens[4].uf == "AL"  # uf_padrao do tenant (banca de Alagoas)


def test_resolver_uf_por_nome_so_aceita_uf_unica(monkeypatch):
    achado = {("Serrinha", "BA"): 2930501, ("Serrinha", "RN"): 2412401, ("Canapi", "AL"): 2701308}
    monkeypatch.setattr(script, "_resolver_codigo_ibge", lambda conn, m, uf: achado.get((m, uf)))
    assert script._resolver_uf_por_nome(None, "Serrinha", ("BA", "AL", "SE", "PE")) == "BA"
    assert script._resolver_uf_por_nome(None, "Serrinha", ("BA", "RN")) is None  # homônimo: não chuta
    assert script._resolver_uf_por_nome(None, "Inexistente", ("BA", "AL")) is None


def test_processar_serrinha_resolve_uf_pelo_nome_e_grava_medico(monkeypatch):
    html = _ler("ipge_detalhe_28.html")
    monkeypatch.setattr(script, "_baixar", lambda url: html)
    monkeypatch.setattr(script.time, "sleep", lambda s: None)
    monkeypatch.setattr(script, "_resolver_codigo_ibge", lambda conn, m, uf: 2930501 if uf == "BA" else None)
    monkeypatch.setattr(script, "_nome_canonico", lambda codigo, uf, fallback: "Serrinha")
    gravados, municipios = [], []
    monkeypatch.setattr(script.db, "upsert_municipio", lambda conn, **k: municipios.append(k))
    monkeypatch.setattr(script.db, "inserir_vaga_com_evidencia", lambda conn, **k: gravados.append(k) or {"vaga_id": "v", "evidencia_id": "e"})
    item = _itens("ipge")[28]
    assert item.uf is None
    assert script.processar_processo(None, "fonte", TENANTS["ipge"], item, set()) >= 1
    assert municipios[0]["uf"] == "BA" and municipios[0]["codigo_ibge"] == 2930501
    assert gravados[0]["municipio_id"] == 2930501
    assert gravados[0]["banca_organizadora"] == "IPGE"
    assert gravados[0]["status"] == "aberta"
    assert gravados[0]["identificador_externo"].startswith("proseleta-ipge-28-")


def test_processar_selecon_sem_tabela_grava_cargo_do_titulo_sem_salario(monkeypatch):
    html = _ler("seleconmt_detalhe_106.html")
    monkeypatch.setattr(script, "_baixar", lambda url: html)
    monkeypatch.setattr(script.time, "sleep", lambda s: None)
    monkeypatch.setattr(script, "_resolver_codigo_ibge", lambda conn, m, uf: 5101803)
    monkeypatch.setattr(script, "_nome_canonico", lambda codigo, uf, fallback: "Barra do Garças")
    monkeypatch.setattr(script.db, "upsert_municipio", lambda conn, **k: None)
    gravados = []
    monkeypatch.setattr(script.db, "inserir_vaga_com_evidencia", lambda conn, **k: gravados.append(k) or {"vaga_id": "v", "evidencia_id": "e"})
    item = _itens("seleconmt")[106]
    assert script.processar_processo(None, "fonte", TENANTS["seleconmt"], item, set()) == 1
    assert gravados[0]["cargo"] == "Médico da Estratégia Saúde da Família - ESF"
    assert gravados[0]["salario"] is None
    assert gravados[0]["url_evidencia"].endswith(".pdf")


def test_processar_fora_das_ufs_de_coleta_continua_pulando(monkeypatch):
    item = proseleta.ItemListagemTenant(
        tenant="ipge", processo_id=1, url="https://x/1", titulo="t", tipo=None, numero_edital=None,
        inscricoes_inicio=None, inscricoes_fim=None, qtde_total=None, municipio="Lugar", uf="XX", orgao=None,
    )
    monkeypatch.setattr(script, "_baixar", lambda url: (_ for _ in ()).throw(AssertionError("baixou")))
    assert script.processar_processo(None, "fonte", TENANTS["ipge"], item, set()) == 0
