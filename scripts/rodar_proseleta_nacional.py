#!/usr/bin/env python3
"""TODAS as bancas da plataforma ProSeleta do Brasil, sem lista feita à mão (2027-01-01).

Cada cliente da plataforma tem um endereço numerado público (`ps-adm-<N>.selecao.net.br`; robots.txt libera). A rodada lê a listagem de cada número, fica com os
processos de inscrição aberta ou que abre em breve e grava os cargos médicos da tabela (cargo, salário, carga, vagas, taxa). Sem Serper, sem Gemini, só leitura de página.
RODA NO MAC, não no GitHub: o Cloudflare da plataforma bloqueia o IP do GitHub (por isso IGEDUC, ITAME, IPGE, Selecon-MT, Objetiva etc. estavam cadastradas e sem rodar).

    python scripts/rodar_proseleta_nacional.py [--dry-run] [--de 1 --ate 1000]
Processo com cargo médico que não deu para gravar (município/UF não identificado) sai em "PENDENTE" no fim. Requer DATABASE_URL.
"""

from __future__ import annotations

import argparse
import dataclasses
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).parent))

import requests

import rodar_proseleta_sul as base
from notifica_vagas_scraper import db
from notifica_vagas_scraper.classificar_medico import eh_medico_para_coleta
from notifica_vagas_scraper.fontes import proseleta
from notifica_vagas_scraper.fontes.proseleta import Tenant
from notifica_vagas_scraper.ufs import UFS_COLETA_BANCAS

MAX_TENANT = 1000  # em 01/01/2027 o maior com conteúdo era o 877; a folga pega os novos
TRABALHADORES = 8  # ~20 páginas por segundo no total, em um serviço grande; a rodada inteira leva ~2 min, 1 vez por dia
IGNORAR = {101}  # ambiente de demonstração da própria plataforma
#: número da plataforma -> chave já usada em `proseleta.TENANTS` (mantém o identificador e o parser próprio: nada é gravado em dobro)
CONHECIDOS = {
    770: "ipge", 797: "igeduc", 807: "itame", 781: "facet", 779: "seleconmt", 875: "inbraedem", 870: "talent", 820: "aplicativa", 851: "aigle",
    13: "acaobahia", 48: "icapto", 422: "access", 331: "ibdo", 815: "indepac", 301: "avancasp", **{t.tenant_id: c for c, t in proseleta.TENANTS.items() if t.tenant_id},
}
_ESTADOS = {
    "acre": "AC", "alagoas": "AL", "amapa": "AP", "amazonas": "AM", "bahia": "BA", "ceara": "CE", "distrito federal": "DF", "espirito santo": "ES", "goias": "GO",
    "maranhao": "MA", "mato grosso do sul": "MS", "mato grosso": "MT", "minas gerais": "MG", "para": "PA", "paraiba": "PB", "parana": "PR", "pernambuco": "PE",
    "piaui": "PI", "rio de janeiro": "RJ", "rio grande do norte": "RN", "rio grande do sul": "RS", "rondonia": "RO", "roraima": "RR", "santa catarina": "SC",
    "sao paulo": "SP", "sergipe": "SE", "tocantins": "TO",
}


def nome_do_site(html: str) -> str:
    m = re.search(r"(?is)<title>(.*?)</title>", html)
    return " ".join(re.sub(r"\s+", " ", m.group(1)).split())[:80] if m else ""


def montar_tenant(numero: int, nome: str) -> Tenant:
    """Banca conhecida mantém a chave e o parser próprios; as outras entram como genéricas, sem UF presumida."""
    if numero in CONHECIDOS:
        return proseleta.TENANTS[CONHECIDOS[numero]]
    nome = nome or f"ProSeleta {numero}"
    return Tenant(f"ps{numero}", nome, f"https://ps-adm-{numero}.selecao.net.br", numero, "generico", None, nome)


def municipio_do_inicio(titulo: str) -> str | None:
    """'FRANCA - CONCURSO PÚBLICO - 13/2026' (IBAM-SP): o município vem cru no começo, antes do tipo do processo."""
    m = re.match(r"^([A-ZÀ-Ý' ]{3,40}) - (?:CONCURSO|PROCESSO SELETIVO)\b", titulo)
    return proseleta._title_case_municipio(m.group(1)) if m and not proseleta._NAO_MUNICIPIO.search(m.group(1)) else None


def uf_na_pagina(municipio: str, html: str) -> str | None:
    """UF escrita junto do nome do município ("Solânea/PB", "Solânea - PB") ou, na falta, o único "Estado de X" da página. Duas UFs diferentes = None."""
    texto = re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style|header|footer).*?</\1>", " ", html))
    texto = " ".join(proseleta._sem_acento(texto).split())
    nome = re.escape(proseleta._sem_acento(municipio))
    juntas = {u.upper() for u in re.findall(rf"(?i:{nome})\s*[/(–-]\s*([A-Z]{{2}})\b", texto)} & set(proseleta._UFS_VALIDAS)
    if juntas:
        return juntas.pop() if len(juntas) == 1 else None
    nomes = "|".join(sorted(_ESTADOS, key=len, reverse=True))
    estados = {_ESTADOS[e] for e in re.findall(rf"\bestado d[eoa]s? ({nomes})\b", texto.lower())}
    return estados.pop() if len(estados) == 1 else None


_PALAVRAS_FORA = {"medico", "medica", "medicos", "de", "do", "da", "dos", "das", "e", "em", "a", "o", "especialidade", "especialista", "cargo"}


def limpar_cargo(cargo: str, municipio: str, uf: str) -> str:
    """'MÉDICO AMBULATORIAL - Jurema - PE' -> 'MÉDICO AMBULATORIAL'; 'MÉDICO PLANTONISTA - Custódia (PE)' idem."""
    partes = re.split(r"\s+[-–—]\s+", cargo.strip())
    alvo = {proseleta._minusculo_sem_acento(x) for x in (municipio, uf, f"{municipio} ({uf})", f"{municipio}/{uf}")}
    while len(partes) > 1 and proseleta._minusculo_sem_acento(partes[-1]).strip() in alvo:
        partes.pop()
    return " - ".join(partes)


def chave_cargo(cargo: str) -> frozenset[str]:
    t = re.sub(r"\btraumato\b", "trauma", proseleta._minusculo_sem_acento(cargo))   # Italva/RJ: "Trauma-Ortopedista" = "Traumato-Ortopedista"
    return frozenset(re.findall(r"[a-z0-9]+", t)) - _PALAVRAS_FORA


def so_as_novas(medicas: list, existentes: list[str]) -> list:
    """Tira da tabela da banca o que já temos da mesma cidade e prazo. Cada vaga nossa "gasta" no máximo uma linha da banca: primeiro nome igual, depois um contido no outro."""
    livres = [chave_cargo(c) for c in existentes]
    sobra = []
    for v in medicas:
        k = chave_cargo(v.cargo)
        if k in livres:
            livres.remove(k)
        else:
            sobra.append(v)
    novas = []
    for v in sobra:
        k = chave_cargo(v.cargo)
        par = next((x for x in livres if x and k and (x <= k or k <= x)), None)
        if par is not None:
            livres.remove(par)
        else:
            novas.append(v)
    return novas


def filtro_do_banco(conn):
    def filtro(medicas: list, item) -> list:
        codigo = base._resolver_codigo_ibge(conn, item.municipio, item.uf)
        fim = item.inscricoes_fim
        linhas = conn.execute(
            "select cargo from vagas where municipio_id = %s and categoria_saude = 'medico' and inscricoes_fim is not null "
            "and (%s::date is null or abs(inscricoes_fim - %s::date) <= 10) and inscricoes_fim >= %s",
            (codigo, fim, fim, base.hoje_brasilia()),
        ).fetchall()
        existentes = [r["cargo"] if isinstance(r, dict) else r[0] for r in linhas]
        if any("varias especialidades" in proseleta._minusculo_sem_acento(c) for c in existentes):
            return []   # o site já tem a vaga "guarda-chuva" do edital; separar por cargo é do concursos_cargos.py
        limpas = [dataclasses.replace(v, cargo=limpar_cargo(v.cargo, item.municipio, item.uf)) for v in medicas]
        novas = so_as_novas(limpas, existentes)
        print(f"  já temos {len(existentes)} dessa cidade e prazo; novas: {len(novas)}")
        return novas
    return filtro


class Rede:
    """Páginas baixadas em paralelo, com memória da rodada. O processamento (que usa o banco) lê daqui, em série."""

    def __init__(self) -> None:
        self.paginas: dict[str, str] = {}
        self.falhas: list[str] = []
        self.sessao = requests.Session()
        self.sessao.headers["User-Agent"] = base.USER_AGENT

    def baixar(self, url: str) -> str:
        if url not in self.paginas:
            for tentativa in (1, 2):
                try:
                    r = self.sessao.get(url, timeout=25)
                    r.raise_for_status()
                    self.paginas[url] = proseleta.decodificar(r.content)
                    break
                except requests.RequestException:
                    if tentativa == 2:
                        self.falhas.append(url)
                        raise
                    time.sleep(2)
        return self.paginas[url]

    def tentar(self, url: str) -> str:
        try:
            return self.baixar(url)
        except requests.RequestException:
            return ""


def descobrir(rede: Rede, numeros: list[int]) -> list[tuple[Tenant, list[proseleta.ItemListagemTenant]]]:
    hoje = base.hoje_brasilia()

    def um(n: int):
        raiz = f"https://ps-adm-{n}.selecao.net.br"
        paginas = [rede.tentar(raiz + c) for c in proseleta.CAMINHOS_LISTAGEM]
        if not any("/informacoes/" in p for p in paginas):
            return None
        tenant = montar_tenant(n, nome_do_site(paginas[0] or paginas[1]))
        listas = [proseleta.listar_processos_abertos(p, tenant, em_abertos=c == "/index/abertos/") for p, c in zip(paginas, proseleta.CAMINHOS_LISTAGEM) if p]
        itens = [i for i in proseleta.mesclar_listagens(*listas) if base.deve_processar(i, hoje)]
        for i in itens:  # o detalhe é lido pelo endereço numerado (o domínio próprio de algumas bancas tem bloqueio à parte)
            rede.paginas[i.url] = rede.tentar(f"{raiz}/informacoes/{i.processo_id}/")
        return (tenant, itens) if itens else None

    with ThreadPoolExecutor(TRABALHADORES) as ex:
        return [x for x in ex.map(um, numeros) if x]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--de", type=int, default=1)
    ap.add_argument("--ate", type=int, default=MAX_TENANT)
    a = ap.parse_args()
    rede = Rede()
    achados = descobrir(rede, [n for n in range(a.de, a.ate + 1) if n not in IGNORAR])
    print(f"bancas com processo aberto ou por abrir: {len(achados)} | processos: {sum(len(i) for _, i in achados)} | páginas que falharam: {len(rede.falhas)}")
    if not achados or len(rede.falhas) > 200:
        print("ERRO: a plataforma não respondeu (bloqueio ou mudança de endereço?)")
        return 1
    base._baixar, base.PAUSA_ENTRE_REQUISICOES = rede.baixar, 0
    pendentes: list[str] = []
    total = 0
    conn = db.conectar()
    filtro = filtro_do_banco(conn)
    try:
        for tenant, itens in achados:
            medicos = []
            for i in itens:
                html = rede.paginas.get(i.url) or ""
                if any(eh_medico_para_coleta(v.cargo) for v in proseleta.listar_vagas_tabela(html)) or proseleta.cargo_medico_do_titulo(i.titulo):
                    medicos.append(i)
            if not medicos:
                continue
            print(f"== {tenant.nome_fonte} ({tenant.chave}) ==")
            fonte_id, ja = None, set()
            for i in medicos:
                if not i.municipio:
                    i.municipio = municipio_do_inicio(i.titulo)
                    i.orgao = f"Prefeitura Municipal de {i.municipio}" if i.municipio else i.orgao
                if i.municipio and not i.uf:
                    i.uf = uf_na_pagina(i.municipio, rede.paginas[i.url]) or base._resolver_uf_por_nome(conn, i.municipio, tenant.ufs_provaveis or UFS_COLETA_BANCAS)
                if not i.municipio or not i.uf:
                    pendentes.append(f"{tenant.nome_fonte} | {i.titulo[:150]} | {i.inscricoes_inicio}..{i.inscricoes_fim} | {i.url}")
                    continue
                if fonte_id is None and not a.dry_run:
                    fonte_id = db.upsert_fonte(conn, nome=tenant.nome_fonte, url=tenant.base_url, tipo="oficial", uf=tenant.uf_padrao or i.uf)
                    conn.commit()
                    ja = db.listar_identificadores_processados(conn, fonte_id)
                print(f"{i.municipio}/{i.uf} | {i.inscricoes_inicio}..{i.inscricoes_fim} | {i.titulo[:110]} | {i.url}")
                try:
                    if a.dry_run:
                        total += base.processar_processo(conn, fonte_id, tenant, i, ja, dry_run=True, filtro=filtro)
                    else:
                        with conn.transaction():
                            total += base.processar_processo(conn, fonte_id, tenant, i, ja, filtro=filtro)
                        conn.commit()
                except Exception as exc:  # noqa: BLE001: um processo não derruba o lote
                    pendentes.append(f"{tenant.nome_fonte} | {i.titulo[:120]} | ERRO {exc}")
    finally:
        conn.close()
    for p in pendentes:
        print("PENDENTE", p)
    print(f"vagas médicas novas: {total} | pendentes: {len(pendentes)}")
    return 0


if __name__ == "__main__":
    if "--dry-run" in sys.argv:
        sys.exit(main())
    with db.rastrear_execucao("rodar_proseleta_nacional.py"):
        codigo = main()
    sys.exit(codigo)
