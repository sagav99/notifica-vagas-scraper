#!/usr/bin/env python3
"""Sonda SOMENTE LEITURA de tenants ProSeleta (selecao.net.br e similares) ainda
NÃO cadastrados em `proseleta.TENANTS`: responde se o tenant abre desta máquina,
se o parser genérico acha processos vigentes e se algum traz cargo médico.

Não usa banco (nem DATABASE_URL), não grava nada, sem Gemini/Serper. Serve para
decidir quais tenants podem entrar numa rodada futura (cadastro = 1 linha em
`TENANTS` + município das UFs novas + liberar `UFS_PROJETO`).

Uso: python scripts/sondar_tenants_proseleta.py [--tenant chave ...] [--max-processos N]
Contexto: docs/revisao_noite_2026-12-23/02_cobertura_concursos.md (repo principal), seção 4.
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import requests

from notifica_vagas_scraper.classificar_medico import eh_cargo_medico
from notifica_vagas_scraper.fontes import proseleta
from notifica_vagas_scraper.fontes.proseleta import Tenant

USER_AGENT = "Mozilla/5.0 (compatible; NotificaVagasBot/0.1; +https://github.com/sagav99/notifica-vagas-scraper)"
PAUSA = 1.0

#: candidatos (fora de `proseleta.TENANTS`). uf_padrao = UF típica da banca (pista, o título manda).
CANDIDATOS: dict[str, Tenant] = {
    "ipge": Tenant("ipge", "IPGE", "https://ipge.selecao.net.br", 0, "generico", None, "IPGE"),
    "igeduc": Tenant("igeduc", "IGEDUC", "https://igeduc.selecao.net.br", 0, "generico", "PE", "IGEDUC"),
    "itame": Tenant("itame", "ITAME", "https://itame.selecao.net.br", 0, "generico", "GO", "ITAME"),
    "facet": Tenant("facet", "Facet Concursos", "https://concursos.facetconcursos.com.br", 0, "generico", "PE", "Facet"),
    "selecon-mt": Tenant("selecon-mt", "Selecon-MT", "https://selecon-mt.selecao.net.br", 0, "generico", "MT", "Selecon-MT"),
    "acaobahia": Tenant("acaobahia", "Ação Bahia", "https://www.acaobahiaorganizacao.com.br", 0, "generico", "BA", "Ação Bahia"),
    "icap-to": Tenant("icap-to", "ICAP-TO", "https://concursos.icap-to.com.br", 0, "generico", "TO", "ICAP-TO"),
    "inbraedem": Tenant("inbraedem", "Inbraedem", "https://inbraedem.selecao.net.br", 0, "generico", "AL", "Inbraedem"),
    # extras apontados no mesmo relatório
    "talent": Tenant("talent", "Talent Concursos", "https://talentconcursos.selecao.net.br", 0, "generico", "SC", "Talent"),
    "aplicativa": Tenant("aplicativa", "Instituto Aplicativa", "https://institutoaplicativa.selecao.net.br", 0, "generico", None, "Instituto Aplicativa"),
    "aigle": Tenant("aigle", "Aigle", "https://aigle.selecao.net.br", 0, "generico", None, "Aigle"),
}


@dataclass
class ResultadoSonda:
    chave: str
    erro: str | None = None
    processos: int = 0
    vigentes: int = 0
    com_medico: int = 0
    detalhes: list[str] | None = None

    @property
    def pode_entrar(self) -> bool:
        return self.erro is None and self.com_medico > 0


def hoje_brasilia() -> date:
    return datetime.now(ZoneInfo("America/Sao_Paulo")).date()


def vigente(item: proseleta.ItemListagemTenant, hoje: date) -> bool:
    """Mesma regra de `rodar_proseleta_sul.deve_processar`."""
    if item.inscricoes_fim is not None:
        return item.inscricoes_fim >= hoje
    return item.em_abertos


def _baixar(sessao: requests.Session, url: str) -> str:
    resposta = sessao.get(url, timeout=30)
    resposta.raise_for_status()
    return proseleta.decodificar(resposta.content)


def sondar(tenant: Tenant, hoje: date, max_processos: int, sessao: requests.Session) -> ResultadoSonda:
    res = ResultadoSonda(chave=tenant.chave, detalhes=[])
    try:
        listas = []
        for caminho in proseleta.CAMINHOS_LISTAGEM:
            html = _baixar(sessao, f"{tenant.base_url}{caminho}")
            listas.append(proseleta.listar_processos_abertos(html, tenant, em_abertos=caminho == "/index/abertos/"))
            time.sleep(PAUSA)
        itens = proseleta.mesclar_listagens(*listas)
        res.processos = len(itens)
        vigentes = [i for i in itens if vigente(i, hoje)]
        res.vigentes = len(vigentes)
        for item in vigentes[:max_processos]:
            html = _baixar(sessao, item.url)
            time.sleep(PAUSA)
            medicas = [v for v in proseleta.listar_vagas_tabela(html) if eh_cargo_medico(v.cargo)]
            if medicas:
                res.com_medico += 1
                cargos = "; ".join(f"{v.cargo} (sal={v.salario})" for v in medicas[:3])
                res.detalhes.append(
                    f"{item.titulo[:110]} | mun={item.municipio or '?'} uf={item.uf or '?'} | "
                    f"{item.inscricoes_inicio}..{item.inscricoes_fim} | {item.url} | {cargos}"
                )
    except requests.RequestException as exc:
        res.erro = f"{type(exc).__name__}: {exc}"
    return res


def formatar(res: ResultadoSonda) -> str:
    if res.erro:
        return f"[{res.chave}] ERRO {res.erro}"
    linhas = [
        f"[{res.chave}] responde; {res.processos} processo(s) listado(s), {res.vigentes} vigente(s), "
        f"{res.com_medico} com cargo médico na tabela -> {'PODE ENTRAR' if res.pode_entrar else 'sem médico aberto agora'}"
    ]
    linhas += [f"    {d}" for d in res.detalhes or []]
    return "\n".join(linhas)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", action="append", choices=sorted(CANDIDATOS))
    parser.add_argument("--max-processos", type=int, default=15, help="teto de páginas de detalhe por tenant")
    args = parser.parse_args()
    chaves = args.tenant or list(CANDIDATOS)
    sessao = requests.Session()
    sessao.headers["User-Agent"] = USER_AGENT
    hoje = hoje_brasilia()
    for chave in chaves:
        print(formatar(sondar(CANDIDATOS[chave], hoje, args.max_processos, sessao)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
