"""Expansão dos diários SIGPub (2026-12-23): UFs além de PR/RS, retry em 429 e município via IBGE quando `municipios` não tem a UF."""

from datetime import date

import pytest
import requests

import rodar_diarios_sul as script
from notifica_vagas_scraper.fontes import diarios_sul as d


class _Resposta:
    def __init__(self, status: int, texto: str = "<html></html>") -> None:
        self.status_code = status
        self.text = texto

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)  # type: ignore[arg-type]


class _Sessao:
    def __init__(self, *status: int) -> None:
        self._status = list(status)
        self.urls: list[str] = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        return _Resposta(self._status.pop(0))


def test_slugs_da_expansao_so_das_ufs_com_busca_por_materia():
    assert set(d.SLUG_SIGPUB_EXPANSAO) == {"RJ", "GO", "PB", "AM", "PE", "CE", "PA", "AL", "RN", "RR"}
    assert d.SLUG_SIGPUB["PR"] == "amp" and d.SLUG_SIGPUB["RS"] == "famurs"  # o Sul não mudou
    # ES, MT, MS, BA, PI, SE, RO: o SIGPub deles só tem edição em PDF (busca por matéria devolve 0): não entram
    assert not {"ES", "MT", "MS", "BA", "PI", "SE", "RO"} & set(d.SLUG_SIGPUB)
    for uf, slug in d.SLUG_SIGPUB_EXPANSAO.items():
        assert script.FONTES[uf][1] == f"https://www.diariomunicipal.com.br/{slug}/"
        assert uf in script.FONTES and "Diário Oficial dos Municípios" in script.FONTES[uf][0]


def test_buscar_sigpub_usa_o_slug_da_uf(monkeypatch):
    monkeypatch.setattr(d.time, "sleep", lambda s: None)
    sessao = _Sessao(200)
    d.buscar_sigpub(sessao, "GO", "médico", date(2026, 12, 22), date(2026, 12, 22))
    assert sessao.urls == ["https://www.diariomunicipal.com.br/agm/pesquisar"]


def test_buscar_sigpub_tenta_de_novo_em_429(monkeypatch):
    esperas: list[float] = []
    monkeypatch.setattr(d.time, "sleep", lambda s: esperas.append(s))
    sessao = _Sessao(429, 429, 200)
    assert d.buscar_sigpub(sessao, "PE", "médico", date(2026, 12, 22), date(2026, 12, 22)) == "<html></html>"
    assert len(sessao.urls) == 3
    assert esperas == [0, 20, 60]


def test_buscar_sigpub_429_persistente_falha_alto(monkeypatch):
    monkeypatch.setattr(d.time, "sleep", lambda s: None)
    sessao = _Sessao(429, 429, 429, 429)
    with pytest.raises(requests.HTTPError):
        d.buscar_sigpub(sessao, "AM", "médico", date(2026, 12, 22), date(2026, 12, 22))
    assert len(sessao.urls) == 4


def test_buscar_sigpub_erro_4xx_nao_repete(monkeypatch):
    monkeypatch.setattr(d.time, "sleep", lambda s: None)
    sessao = _Sessao(404)
    with pytest.raises(requests.HTTPError):
        d.buscar_sigpub(sessao, "CE", "médico", date(2026, 12, 22), date(2026, 12, 22))
    assert len(sessao.urls) == 1


def test_codigo_municipio_cai_no_ibge_quando_o_cadastro_local_nao_tem_a_uf(monkeypatch):
    monkeypatch.setattr(script.db, "buscar_codigo_ibge_local", lambda conn, nome, uf: None)
    monkeypatch.setattr(script.ibge, "buscar_codigo_ibge", lambda nome, uf: 5208707 if (nome, uf) == ("Goiânia", "GO") else None)
    assert script.codigo_municipio(None, "Goiânia", "GO") == 5208707
    assert script.codigo_municipio(None, "Inexistente", "GO") is None
    monkeypatch.setattr(script.db, "buscar_codigo_ibge_local", lambda conn, nome, uf: 4106902)
    assert script.codigo_municipio(None, "Curitiba", "PR") == 4106902  # cadastro local primeiro (UFs antigas não mudam)


def test_nome_oficial_do_ibge_corrige_caixa_alta_do_diario(monkeypatch):
    from notifica_vagas_scraper import ibge

    monkeypatch.setattr(ibge, "listar_municipios", lambda uf: [{"codigo_ibge": 2514107, "nome": "Uiraúna"}])
    assert ibge.nome_oficial(2514107, "PB") == "Uiraúna"
    assert ibge.nome_oficial(1, "PB") is None

    def _fora(uf):
        raise requests.ConnectionError("IBGE fora")

    monkeypatch.setattr(ibge, "listar_municipios", _fora)
    assert ibge.nome_oficial(2514107, "PB") is None
