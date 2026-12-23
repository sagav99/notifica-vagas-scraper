#!/usr/bin/env python3
"""Fundação FAFIPA (portal ProSeleta v2): concursos/seleções com cargo médico (sem Gemini; salário vem depois do PDF do edital).
Uso: python scripts/rodar_fafipa.py [--dry-run]   (requer DATABASE_URL)"""

from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import requests

from notifica_vagas_scraper import db, ibge
from notifica_vagas_scraper.deteccao_bloqueio import detectar_bloqueio_html
from notifica_vagas_scraper.classificar_medico import eh_cargo_medico
from notifica_vagas_scraper.fontes import fafipa
from notifica_vagas_scraper.ufs import UFS_PROJETO

UA = {"User-Agent": "Mozilla/5.0 (compatible; NotificaVagasBot/0.1; +https://github.com/sagav99/notifica-vagas-scraper)"}
PAUSA = 1.0


def hoje_brasilia() -> date:
    return datetime.now(ZoneInfo("America/Sao_Paulo")).date()


def tipo_oportunidade(tipo: str | None, titulo: str) -> str | None:
    t = f"{tipo or ''} {titulo}".lower()
    if "seletivo" in t:
        return "processo_seletivo_temporario"
    if "concurso" in t:
        return "concurso_efetivo"
    return None


def baixar(url: str) -> str:
    """GET que não confunde bloqueio anti-bot com "layout mudou": desde 2026-12-11 o Cloudflare
    devolve 403/desafio ao IP do GitHub Actions e a página de bloqueio chegava como se fosse a home
    (0 concursos). Levanta RuntimeError com o motivo."""
    resposta = requests.get(url, headers=UA, timeout=60)
    motivo = detectar_bloqueio_html(status_code=resposta.status_code, corpo=resposta.text)
    if motivo is None and resposta.status_code >= 400:
        motivo = f"HTTP {resposta.status_code}"
    if motivo:
        raise RuntimeError(f"{url} bloqueada/inacessível: {motivo}")
    return resposta.text


def main(dry_run: bool, tenant: str = "fafipa") -> None:
    hoje = hoje_brasilia()
    base, url_lista, banca = fafipa.TENANTS[tenant]
    try:
        home = baixar(url_lista)
    except RuntimeError as exc:
        raise SystemExit(f"ERRO: {exc}")
    ids = fafipa.listar_concursos(home, base)
    print(f"{len(ids)} concurso(s) na home.")
    if not ids:
        raise SystemExit(f"ERRO: nenhum concurso encontrado em {url_lista} (layout mudou?)")
    conn = db.conectar()
    try:
        fonte_id, ja = None, set()
        if not dry_run:
            fonte_id = db.upsert_fonte(conn, nome=f"{banca} (selecao.net.br)", url=base, tipo="oficial", uf="PR" if tenant == "fafipa" else "SC")
            conn.commit()
            ja = db.listar_identificadores_processados(conn, fonte_id)
        total = 0
        for cid, url in sorted(ids.items()):
            time.sleep(PAUSA)
            try:
                c = fafipa.interpretar_pagina(baixar(url), cid, url)
            except Exception as exc:
                print(f"  {cid}: ERRO {exc}")
                continue
            medicas = [x for x in c.cargos if eh_cargo_medico(x.cargo)]
            if not medicas:
                continue
            if c.situacao and re.search(r"suspens|cancel|anulad|revogad|homologad|finalizad|encerrad", c.situacao, re.I):
                print(f"  {cid} {c.titulo}: situação '{c.situacao}', pulando")
                continue
            if not (c.municipio and c.uf and c.inscricoes_fim and c.url_edital):
                print(f"  {cid} {c.titulo}: faltam município/UF/prazo/edital, pulando")
                continue
            if c.uf not in set(UFS_PROJETO) or c.inscricoes_fim < hoje:
                print(f"  {cid} {c.titulo}: fora do projeto ou encerrado, pulando")
                continue
            codigo = db.buscar_codigo_ibge_local(conn, c.municipio, c.uf) or ibge.buscar_codigo_ibge(c.municipio, c.uf)
            if codigo is None:
                print(f"  {cid}: município '{c.municipio}/{c.uf}' não achado no IBGE, pulando")
                continue
            print(f"  {cid} {c.titulo}: {len(medicas)} cargo(s) médico(s), inscrições até {c.inscricoes_fim}")
            if not dry_run and db.buscar_codigo_ibge_local(conn, c.municipio, c.uf) is None:   # não sobrescreve o nome do IBGE
                db.upsert_municipio(conn, codigo_ibge=codigo, nome=c.municipio, uf=c.uf)
            for x in medicas:
                ident = f"{tenant}-{cid}-{x.cargo}"
                if ident in ja:
                    continue
                if dry_run:
                    print(f"    [dry-run] {x.cargo} vagas={x.quantidade} id={ident}")
                    total += 1
                    continue
                with conn.transaction():
                    res = db.inserir_vaga_com_evidencia(
                        conn, fonte_id=fonte_id, municipio_id=codigo, identificador_externo=ident,
                        orgao=c.orgao, cargo=x.cargo, salario=None, salario_tipo=None,
                        tipo_oportunidade=tipo_oportunidade(c.tipo, c.titulo), numero_edital=c.edital, data_publicacao=None,
                        inscricoes_inicio=c.inscricoes_inicio, inscricoes_fim=c.inscricoes_fim, status="aberta",
                        resumo=f"{c.titulo} — edital {c.edital}: {x.cargo}" + (f" ({x.quantidade} vaga)." if x.quantidade else " (cadastro de reserva)."),
                        url_evidencia=c.url_edital, tipo_documento="pdf", texto_extraido=None, numero_vagas=x.quantidade,
                        carga_horaria=f"{x.horas}h semanais" if x.horas else None, banca_organizadora=banca,
                    )
                conn.commit()
                print(f"    {x.cargo}: vaga_id={res['vaga_id']}")
                total += 1
        print(f"Ok. {total} vaga(s) processada(s).")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--tenant", choices=sorted(fafipa.TENANTS), default="fafipa"); a = ap.parse_args()
    if a.dry_run:
        main(True, a.tenant)
    else:
        with db.rastrear_execucao("rodar_fafipa.py"):
            main(False, a.tenant)
