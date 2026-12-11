#!/usr/bin/env python3
"""FHEMIG (MG): Processos Seletivos Simplificados de médico (regulamento em PDF, parser por regra, SEM Gemini).

Lê a página de editais, baixa cada regulamento ainda vigente (inscrição >= hoje, Brasília), grava 1 vaga por cargo médico
(nenhuma especialidade é descartada) com o PDF como evidência. Idempotente (`identificador_externo` por edital+nível+cargo).
Uso: python scripts/rodar_fhemig.py [--dry-run]   (requer DATABASE_URL)
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import requests

from notifica_vagas_scraper import db, ibge
from notifica_vagas_scraper.classificar_medico import eh_cargo_medico
from notifica_vagas_scraper.fontes import fhemig

USER_AGENT = "Mozilla/5.0 (compatible; NotificaVagasBot/0.1; +https://github.com/sagav99/notifica-vagas-scraper)"  # o site responde vazio sem UA de navegador
PAUSA = 1.0


def hoje_brasilia() -> date:
    return datetime.now(ZoneInfo("America/Sao_Paulo")).date()


def _baixar(url: str) -> bytes:
    r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=60)
    r.raise_for_status()
    if not r.content:
        raise RuntimeError(f"resposta vazia de {url}")
    return r.content


def nome_do_cargo(reg: fhemig.Regulamento, c: fhemig.CargoMedico) -> str:
    """O mesmo cargo com cargas diferentes (ex.: Clínico 12h e 24h, salários diferentes) vira 2 vagas: a dedup do banco usa o nome."""
    repetido = sum(1 for o in reg.cargos if o.cargo == c.cargo) > 1
    return f"{c.cargo} ({c.horas}h)" if repetido else c.cargo


def identificador(reg: fhemig.Regulamento, c: fhemig.CargoMedico) -> str:
    return f"fhemig-{reg.numero}-{c.nivel.replace(' ', '')}-{c.horas}h-{nome_do_cargo(reg, c)}"


def main(dry_run: bool) -> None:
    hoje = hoje_brasilia()
    regs: dict[str, str] = {}
    for ano in (hoje.year, hoje.year - 1):   # a página muda de URL a cada ano (editais-2026, editais-2027…)
        r = requests.get(fhemig.url_listagem(ano), headers={"User-Agent": USER_AGENT}, timeout=60)
        if r.ok:
            regs.update(fhemig.listar_regulamentos(r.text))
    print(f"{len(regs)} regulamento(s) na página.")
    if not regs:   # zero regulamentos = página mudou ou respondeu vazio: falha visível, nunca "Ok" calado
        raise SystemExit("ERRO: nenhum regulamento encontrado na página da FHEMIG (layout/URL mudou?)")
    conn = db.conectar()
    try:
        fonte_id = None
        ja: set[str] = set()
        if not dry_run:
            fonte_id = db.upsert_fonte(conn, nome="FHEMIG — processos seletivos simplificados", url=fhemig.URL_LISTAGEM, tipo="oficial", uf="MG")
            conn.commit()
            ja = db.listar_identificadores_processados(conn, fonte_id)
        total = 0
        for numero, url in sorted(regs.items()):
            time.sleep(PAUSA)
            try:
                reg = fhemig.interpretar(fhemig.texto_do_pdf(_baixar(url)), numero)
            except Exception as exc:  # 1 PDF ruim não derruba o lote
                print(f"  regulamento {numero}: ERRO {exc}")
                continue
            if reg is None:
                print(f"  regulamento {numero}: sem cargo médico ou sem período/localidade, pulando")
                continue
            if reg.inscricoes_fim < hoje:
                print(f"  regulamento {numero}: inscrições encerradas em {reg.inscricoes_fim}, pulando")
                continue
            codigo = db.buscar_codigo_ibge_local(conn, reg.municipio, "MG") or ibge.buscar_codigo_ibge(reg.municipio, "MG")
            if codigo is None:
                print(f"  regulamento {numero}: município '{reg.municipio}/MG' não encontrado no IBGE, pulando")
                continue
            print(f"  regulamento {numero} ({reg.unidade}) — {reg.municipio}: {len(reg.cargos)} cargo(s) médico(s), inscrições {reg.inscricoes_inicio} a {reg.inscricoes_fim}")
            if not dry_run and db.buscar_codigo_ibge_local(conn, reg.municipio, "MG") is None:   # não sobrescreve o nome do IBGE com a grafia do PDF
                db.upsert_municipio(conn, codigo_ibge=codigo, nome=reg.municipio, uf="MG")
            for c in reg.cargos:
                if not eh_cargo_medico(c.cargo):
                    continue
                ident = identificador(reg, c)
                if ident in ja:
                    continue
                if dry_run:
                    print(f"    [dry-run] {c.cargo} ({c.nivel}, {c.horas}h) vagas={c.quantidade} venc={c.vencimento} id={ident}")
                    total += 1
                    continue
                with conn.transaction():
                    res = db.inserir_vaga_com_evidencia(
                        conn, fonte_id=fonte_id, municipio_id=codigo, identificador_externo=ident,
                        orgao=f"{fhemig.ORGAO} — {reg.unidade}" if reg.unidade else fhemig.ORGAO,
                        cargo=nome_do_cargo(reg, c), salario=c.vencimento, salario_tipo="mensal" if c.vencimento is not None else None,
                        tipo_oportunidade="processo_seletivo_temporario", numero_edital=f"FHEMIG {reg.edital}" if reg.edital else None,
                        data_publicacao=None, inscricoes_inicio=reg.inscricoes_inicio, inscricoes_fim=reg.inscricoes_fim, status="aberta",
                        resumo=f"Processo Seletivo Simplificado FHEMIG {reg.edital or numero} — {c.cargo} ({c.nivel}, {c.horas}h semanais)"
                        + (f", {c.quantidade} vaga(s) (conforme o quadro do edital)." if c.quantidade else ", cadastro de reserva."),
                        url_evidencia=url, tipo_documento="pdf", texto_extraido=None, numero_vagas=c.quantidade,
                        carga_horaria=f"{c.horas}h semanais", banca_organizadora="FHEMIG (própria)", exige_curriculo=True,
                    )
                conn.commit()
                print(f"    {c.cargo}: vaga_id={res['vaga_id']}")
                total += 1
        print(f"Ok. {total} vaga(s) processada(s).")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--dry-run", action="store_true"); a = ap.parse_args()
    if a.dry_run:
        main(True)
    else:
        with db.rastrear_execucao("rodar_fhemig.py"):
            main(False)
