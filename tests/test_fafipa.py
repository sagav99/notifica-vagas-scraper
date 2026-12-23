from datetime import date
from pathlib import Path

from notifica_vagas_scraper.fontes import fafipa

FIX = Path(__file__).parent / "fixtures" / "fafipa"


def test_listar_concursos_da_home():
    ids = fafipa.listar_concursos((FIX / "home.html").read_text())
    assert 4240 in ids and "/concurso/4240-" in ids[4240]


def test_pagina_de_pinhais_cargos_prazo_local_e_edital():
    c = fafipa.interpretar_pagina((FIX / "concurso_4240.html").read_text(), 4240, "u")
    assert (c.municipio, c.uf, c.edital) == ("Pinhais", "PR", "004/2026")
    assert (c.inscricoes_inicio, c.inscricoes_fim) == (date(2026, 12, 7), date(2027, 1, 7))
    medicos = [(x.cargo, x.quantidade, x.horas) for x in c.cargos if x.cargo.startswith("Médico")]
    assert medicos == [("Médico da Família (20h)", 1, 20), ("Médico da Família (40h)", 1, 40)]
    assert c.url_edital and c.url_edital.endswith(".pdf")


def test_situacao_lida():
    c = fafipa.interpretar_pagina((FIX / "concurso_4240.html").read_text(), 4240, "u")
    assert c.situacao and "abertas" in c.situacao.lower()


def test_baixar_distingue_bloqueio_de_layout_mudou(monkeypatch):
    """Página de bloqueio do Cloudflare não pode virar '0 concursos (layout mudou?)'."""
    import pytest
    import rodar_fafipa as script

    class Resp:
        def __init__(self, status_code, text):
            self.status_code, self.text = status_code, text

    monkeypatch.setattr(script.requests, "get", lambda *a, **k: Resp(403, "<html>Just a moment...</html>"))
    with pytest.raises(RuntimeError, match="bloqueada"):
        script.baixar("https://fafipa.selecao.net.br/")
    monkeypatch.setattr(script.requests, "get", lambda *a, **k: Resp(403, "x" * 5000))
    with pytest.raises(RuntimeError, match="HTTP 403"):
        script.baixar("https://fafipa.selecao.net.br/")
    monkeypatch.setattr(script.requests, "get", lambda *a, **k: Resp(200, "<html>ok</html>"))
    assert script.baixar("u") == "<html>ok</html>"
