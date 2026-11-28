"""Escrita direto no Postgres do Supabase via DATABASE_URL.

Mesmo padrão do runner de migrations do repo principal
(notifica-vagas/scripts/aplicar-migrations.mjs): conexão direta, dono da
tabela, ignora RLS — por isso nenhum client Supabase (supabase-py) é
necessário aqui, só psycopg.
"""

from __future__ import annotations

import os
import sys
import re
import traceback
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Iterator

import psycopg
from psycopg.types.json import Jsonb


def conectar() -> psycopg.Connection:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL não definida. Copie a connection string do Postgres "
            "(Supabase > Project Settings > Database) para o ambiente."
        )
    return psycopg.connect(database_url)


def listar_nomes_municipios(conn: psycopg.Connection, ufs: list[str] | None = None) -> list[tuple[str, str]]:
    """(nome, uf) de todo município cadastrado — usado por fontes sem
    metadado de localização (ex: FGV) pra casar contra o título do
    concurso."""
    with conn.cursor() as cur:
        if ufs:
            cur.execute("select nome, uf from public.municipios where uf = any(%s)", (ufs,))
        else:
            cur.execute("select nome, uf from public.municipios")
        return [(row[0], row[1]) for row in cur.fetchall()]


def listar_municipios_com_codigo(
    conn: psycopg.Connection, ufs: list[str] | None = None
) -> list[tuple[int, str, str]]:
    """(codigo_ibge, nome, uf) — usado por fonte de descoberta ampla
    (PCI Concursos, Google News RSS) que casa o título contra o nome do
    município (igual `listar_nomes_municipios`) mas depois precisa do
    código IBGE pra persistir o sinal, sem chamar a API externa do IBGE
    de novo pra um município que já está no nosso próprio cadastro."""
    with conn.cursor() as cur:
        if ufs:
            cur.execute("select codigo_ibge, nome, uf from public.municipios where uf = any(%s)", (ufs,))
        else:
            cur.execute("select codigo_ibge, nome, uf from public.municipios")
        return [(row[0], row[1], row[2]) for row in cur.fetchall()]


def _normalizar_nome_municipio(nome: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode("ascii")
    return sem_acento.strip().lower()


def _normalizar_texto_dedup(texto: str | None) -> str:
    """Mesmo tratamento de `_normalizar_nome_municipio` (sem acento,
    case-insensitive) + colapso de espaços (incl. os que cercam `/`) —
    usado pra comparar `orgao`/`cargo` na dedup de
    `inserir_vaga_com_evidencia`. Achado real (2026-09-12): duas fontes
    diferentes pra uma mesma vaga (Vigia Serper via notícia do PCI x parser
    oficial via PDF do edital) escreveram "Santa Bárbara" vs "Santa
    Barbara" e "Ginecologista/Obstetra" vs "Ginecologista / Obstetra" — com
    comparação de string exata isso virou 2 linhas de `vagas` pra mesma
    vaga real, uma delas (a que ficou visível no site) sem salário porque
    essa fonte não achou o valor no texto. Sem o `re.sub` ao redor de `/`,
    colapsar só espaço múltiplo não bastava: "ginecologista/obstetra" e
    "ginecologista / obstetra" continuavam diferentes."""
    if not texto:
        return ""
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    sem_espaco_na_barra = re.sub(r"\s*/\s*", "/", sem_acento)
    colapsado = " ".join(sem_espaco_na_barra.strip().lower().split())
    # "Prefeitura do Município de X" e "Prefeitura Municipal de X" são o mesmo órgão (Corumbataí/SP, 2026-09).
    return re.sub(r"\bprefeitura (?:do municipio|municipal) de\b", "prefeitura de", colapsado)


def _normalizar_orgao_dedup(orgao: str | None) -> str:
    """Só para `orgao` (nunca `cargo`, onde " - " é parte do nome): remove
    sufixo de secretaria/sigla ("Prefeitura de BH - SMSA") e trata
    "Secretaria Municipal de Saúde de X" como a prefeitura (BH, 2026-09)."""
    base = _normalizar_texto_dedup(orgao)
    base = re.sub(r"\s+[-–]\s+.*$", "", base)
    return re.sub(r"^secretaria municipal de saude de\b", "prefeitura de", base)


_cache_local_codigo_por_uf: dict[str, list[tuple[int, str]]] = {}


def buscar_codigo_ibge_local(conn: psycopg.Connection, nome: str, uf: str) -> int | None:
    """codigo_ibge de um município já cadastrado em `public.municipios`,
    por nome normalizado (sem acento/case) — evita bater na API externa
    do IBGE por item processado. Achado real (2026-09-09): a partir do
    runner do GitHub Actions, `servicodados.ibge.gov.br` passou a dar
    timeout de forma persistente (não esporádica) em pelo menos 3 crons
    diários seguidos (06-08/09), derrubando silenciosamente vaga já
    extraída via Gemini (FGV/IMESO/IMAM/Ache Concursos todos chamavam a
    API externa 1x por item, mesmo o município já estando no nosso
    próprio cadastro) — mesma rede funciona normal de fora do Actions.
    Cacheado em memória por UF dentro do processo, mesmo padrão de
    `ibge.listar_municipios`."""
    if uf not in _cache_local_codigo_por_uf:
        with conn.cursor() as cur:
            cur.execute("select codigo_ibge, nome from public.municipios where uf = %s", (uf,))
            _cache_local_codigo_por_uf[uf] = [(row[0], row[1]) for row in cur.fetchall()]

    alvo = _normalizar_nome_municipio(nome)
    for codigo, nome_db in _cache_local_codigo_por_uf[uf]:
        if _normalizar_nome_municipio(nome_db) == alvo:
            return codigo
    return None


def listar_dominios_fontes_conhecidas(conn: psycopg.Connection) -> set[str]:
    """Domínios (netloc) de toda `fontes.url` já cadastrada — usado por
    fonte de descoberta ampla pra decidir se um link externo citado numa
    notícia/RSS já é coberto por um parser oficial (mera confirmação) ou
    é candidato a fonte nova de verdade (ver `sinais_descoberta_externa`,
    migration 015)."""
    from urllib.parse import urlparse

    with conn.cursor() as cur:
        cur.execute("select url from public.fontes")
        return {urlparse(row[0]).netloc.lower() for row in cur.fetchall() if row[0]}


def listar_identificadores_processados(conn: psycopg.Connection, fonte_id: str) -> set[str]:
    """Todo `identificador_externo` já gravado em `vaga_evidencias` pra uma
    fonte — usado por fonte com listagem CUMULATIVA de histórico completo
    (ex: `fontes/pmjm_mg.py`, que expõe 1000+ processos desde 2011 numa
    página só, sem filtro nativo de "só o vigente") pra decidir quais itens
    pular ANTES de baixar PDF/chamar Gemini de novo, em vez de confiar só
    no `on conflict do nothing` de `inserir_vaga_com_evidencia` (que evita
    duplicar linha no banco, mas não evita o custo de rede/IA de
    reprocessar um item antigo a cada cron)."""
    with conn.cursor() as cur:
        cur.execute(
            "select identificador_externo from public.vaga_evidencias where fonte_id = %(fonte_id)s",
            {"fonte_id": fonte_id},
        )
        return {row[0] for row in cur.fetchall()}


def listar_identificadores_por_fonte_nome(conn: psycopg.Connection, nome_like: str) -> set[str]:
    """`identificador_externo` já gravado por qualquer fonte cujo nome case com
    `nome_like` (padrão SQL LIKE) — pra pular item já processado antes de
    baixar PDF/chamar Gemini (fontes com uma `fonte` por município)."""
    with conn.cursor() as cur:
        cur.execute(
            "select e.identificador_externo from public.vaga_evidencias e "
            "join public.fontes f on f.id = e.fonte_id where f.nome like %(nome)s",
            {"nome": nome_like},
        )
        return {row[0] for row in cur.fetchall()}


def url_ja_e_evidencia(conn: psycopg.Connection, urls: list[str | None]) -> bool:
    """True se alguma URL já é evidência de vaga. Evita gastar Gemini relendo
    um edital que outra fonte (ex.: O Concurso Médico) já importou."""
    validas = [u for u in urls if u]
    if not validas:
        return False
    with conn.cursor() as cur:
        cur.execute("select 1 from public.vaga_evidencias where url = any(%s) limit 1", (validas,))
        return cur.fetchone() is not None


def diario_sul_ja_visto(conn: psycopg.Connection, chave: str) -> bool:
    """Publicação de diário oficial do Sul já lida pelo Gemini (`public.diarios_sul_vistos`, migration 117)."""
    with conn.cursor() as cur:
        cur.execute("select 1 from public.diarios_sul_vistos where chave = %s", (chave,))
        return cur.fetchone() is not None


def registrar_diario_sul_visto(conn: psycopg.Connection, *, chave: str, uf: str, titulo: str, gerou_vaga: bool) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "insert into public.diarios_sul_vistos (chave, uf, titulo, gerou_vaga) values (%s, %s, %s, %s)"
            " on conflict (chave) do nothing",
            (chave, uf, titulo[:300], gerou_vaga),
        )


def item_ja_processado(prefixo: str, identificadores: set[str]) -> bool:
    return any(i.startswith(prefixo) for i in identificadores)


def registrar_sinal_descoberta(
    conn: psycopg.Connection,
    *,
    fonte_descoberta: str,
    municipio_id: int,
    titulo: str,
    url: str,
    dominios_externos: list[str],
    coberto_por_fonte_oficial: bool,
) -> bool:
    """Grava 1 sinal de descoberta ampla (PCI Concursos, Google News RSS)
    em `sinais_descoberta_externa` (migration 015). Idempotente por `url`
    (on conflict do nothing) — devolve True só quando é sinal novo, pra
    quem chama poder logar "X novo(s) de Y encontrados" sem duplicar
    contagem em execuções repetidas do mesmo dia."""
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into public.sinais_descoberta_externa
                (fonte_descoberta, municipio_id, titulo, url, dominios_externos, coberto_por_fonte_oficial)
            values (%(fonte_descoberta)s, %(municipio_id)s, %(titulo)s, %(url)s,
                    %(dominios_externos)s, %(coberto_por_fonte_oficial)s)
            on conflict (url) do nothing
            returning id
            """,
            {
                "fonte_descoberta": fonte_descoberta,
                "municipio_id": municipio_id,
                "titulo": titulo,
                "url": url,
                "dominios_externos": dominios_externos,
                "coberto_por_fonte_oficial": coberto_por_fonte_oficial,
            },
        )
        return cur.fetchone() is not None


def marcar_bloqueio_sinal(conn: psycopg.Connection, *, url: str, motivo: str) -> None:
    """Marca um sinal já registrado (`registrar_sinal_descoberta`) como
    degradado por bloqueio anti-bot (migration 035) — `deteccao_bloqueio`
    detecta a assinatura, esta função só persiste o motivo pra virar fila
    de resolução assistida em vez de ficar indistinguível de "fonte sem
    esse dado"."""
    with conn.cursor() as cur:
        cur.execute(
            """
            update public.sinais_descoberta_externa
            set bloqueio_detectado = true, motivo_bloqueio = %(motivo)s
            where url = %(url)s
            """,
            {"url": url, "motivo": motivo},
        )


def upsert_municipio(
    conn: psycopg.Connection,
    *,
    codigo_ibge: int,
    nome: str,
    uf: str,
    latitude: float | None = None,
    longitude: float | None = None,
    url_prefeitura: str | None = None,
    url_diario_oficial: str | None = None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into public.municipios
                (codigo_ibge, nome, uf, latitude, longitude, url_prefeitura, url_diario_oficial)
            values (%(codigo_ibge)s, %(nome)s, %(uf)s, %(latitude)s, %(longitude)s,
                    %(url_prefeitura)s, %(url_diario_oficial)s)
            on conflict (codigo_ibge) do update set
                nome = excluded.nome,
                uf = excluded.uf,
                latitude = coalesce(excluded.latitude, public.municipios.latitude),
                longitude = coalesce(excluded.longitude, public.municipios.longitude),
                url_prefeitura = coalesce(excluded.url_prefeitura, public.municipios.url_prefeitura),
                url_diario_oficial = coalesce(excluded.url_diario_oficial, public.municipios.url_diario_oficial)
            """,
            {
                "codigo_ibge": codigo_ibge,
                "nome": nome,
                "uf": uf,
                "latitude": latitude,
                "longitude": longitude,
                "url_prefeitura": url_prefeitura,
                "url_diario_oficial": url_diario_oficial,
            },
        )


def upsert_fonte(
    conn: psycopg.Connection, *, nome: str, url: str, tipo: str, uf: str
) -> str:
    """tipo: 'indice' (agregador de descoberta) ou 'oficial' (fonte de verdade)."""
    with conn.cursor() as cur:
        cur.execute(
            "select id from public.fontes where nome = %(nome)s and url = %(url)s",
            {"nome": nome, "url": url},
        )
        row = cur.fetchone()
        if row:
            return str(row[0])

        cur.execute(
            """
            insert into public.fontes (nome, url, ativo, tipo, uf)
            values (%(nome)s, %(url)s, true, %(tipo)s, %(uf)s)
            returning id
            """,
            {"nome": nome, "url": url, "tipo": tipo, "uf": uf},
        )
        return str(cur.fetchone()[0])


def registrar_cobertura_municipio(
    conn: psycopg.Connection, *, fonte: str, municipio_id: int, status: str, detalhe: str | None = None
) -> None:
    """Grava/atualiza a linha de cobertura de 1 município numa fonte —
    migration 024, decisão do usuário 2026-09-11: banco vira fonte da
    verdade do roster (`municipios_instar.csv` etc. viram só cache local),
    destravando a view de cobertura do painel `/admin` (Next.js não lê
    arquivo do repo scraper em runtime na Vercel). `status`: 'coberto' (achou
    processo/edital nesta rodada), 'sem_dados' (endpoint respondeu, mas
    vazio) ou 'erro' (falha de rede/parsing, não dá pra saber se tem dado).
    Chamar 1x por município a cada rodada do script correspondente — a
    própria coluna `atualizado_em` funciona como "última checagem", sem
    precisar de tabela de execução separada pra isso."""
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into public.cobertura_municipios (fonte, municipio_id, status, detalhe, atualizado_em)
            values (%(fonte)s, %(municipio_id)s, %(status)s, %(detalhe)s, now())
            on conflict (fonte, municipio_id) do update set
                status = excluded.status,
                detalhe = excluded.detalhe,
                atualizado_em = excluded.atualizado_em
            """,
            {"fonte": fonte, "municipio_id": municipio_id, "status": status, "detalhe": detalhe},
        )


def inserir_vaga_com_evidencia(
    conn: psycopg.Connection,
    *,
    fonte_id: str,
    municipio_id: int,
    identificador_externo: str,
    orgao: str | None,
    cargo: str,
    salario: Decimal | float | None,
    salario_tipo: str | None,
    tipo_oportunidade: str | None,
    numero_edital: str | None,
    data_publicacao: date | None,
    inscricoes_inicio: date | None,
    inscricoes_fim: date | None,
    status: str,
    resumo: str | None,
    url_evidencia: str,
    tipo_documento: str,
    texto_extraido: str | None,
    pagina_pdf: int | None = None,
    url_print_pagina: str | None = None,
    numero_vagas: int | None = None,
    taxa_inscricao: Decimal | float | None = None,
    carga_horaria: str | None = None,
    valor_hora: Decimal | float | None = None,
    data_prova: date | None = None,
    data_pagamento_taxa: date | None = None,
    data_resultado: date | None = None,
    requisitos: str | None = None,
    banca_organizadora: str | None = None,
    tem_prova: bool | None = None,
    exige_curriculo: bool | None = None,
    problema_conferencia: dict[str, Any] | None = None,
    atualizar_problema_conferencia: bool = False,
) -> dict[str, Any]:
    """Cria (ou reaproveita) a vaga canônica e sempre grava a evidência.

    Dedup: reaproveita vaga existente em match de
    (municipio_id, orgao, cargo, numero_edital) — `orgao`/`cargo` comparados
    via `_normalizar_texto_dedup` (sem acento/case, espaço colapsado), não
    string exata. A migration 002 documentou a regra sem `cargo`
    ("município+órgão+número de edital") pensando em evidências de fontes
    diferentes pra uma MESMA vaga — mas um edital real costuma listar vários
    cargos distintos (ex: ACS + ACE no mesmo Processo Seletivo nº 001/2026),
    e sem `cargo` na chave o segundo cargo era incorretamente absorvido pela
    vaga do primeiro. Ver TAREFAS.md.

    A comparação exata (`orgao = %(orgao)s`) foi trocada por normalizada
    depois de um achado real (2026-09-12): a mesma vaga de Santa Bárbara/MG
    virou 2 linhas porque uma fonte escreveu "Santa Bárbara" e outra "Santa
    Barbara" (idem "Ginecologista/Obstetra" x "Ginecologista / Obstetra") —
    o site acabou mostrando a linha incompleta (sem salário) enquanto a
    completa existia do lado, sem nunca ser vista.

    `numero_vagas`/`taxa_inscricao`/`carga_horaria`/`valor_hora`/
    `data_prova`/`requisitos` (migration 018, 2026-09-10) e
    `banca_organizadora`/`tem_prova`/`exige_curriculo` (migration 028,
    2026-09-12), junto com `salario`/`salario_tipo`/`tipo_oportunidade`/
    datas, são preenchidos por `coalesce` quando a vaga já existe (dedup) —
    uma extração melhor chegando depois de outra fonte agora completa o que
    estava faltando em vez de nunca tocar a linha. Nunca sobrescreve um
    valor já preenchido (mesmo que a fonte nova discorde), só preenche o
    que está `null`.

    `problema_conferencia` (migration 036, 2026-09-13) é diferente: só é
    tocado quando `atualizar_problema_conferencia=True` (quem chama
    acabou de rodar a 2ª rodada de conferência agora) — nesse caso
    SOBRESCREVE (não coalesce) com o valor passado, mesmo que seja `None`
    (problema resolvido numa releitura seguinte precisa poder sumir da
    fila). Chamada comum, sem 2ª rodada, não passa esse flag e a coluna
    fica como estava.
    """
    with conn.cursor() as cur:
        vaga_id = None
        vaga_criada = False
        if numero_edital:
            cur.execute(
                """
                select id, orgao, cargo from public.vagas
                where municipio_id = %(municipio_id)s
                  and numero_edital = %(numero_edital)s
                """,
                {"municipio_id": municipio_id, "numero_edital": numero_edital},
            )
            alvo_orgao = _normalizar_orgao_dedup(orgao)
            alvo_cargo = _normalizar_texto_dedup(cargo)
            for row_id, row_orgao, row_cargo in cur.fetchall():
                if (
                    _normalizar_orgao_dedup(row_orgao) == alvo_orgao
                    and _normalizar_texto_dedup(row_cargo) == alvo_cargo
                ):
                    vaga_id = row_id
                    break

        if vaga_id is None:
            cur.execute(
                """
                insert into public.vagas
                    (municipio_id, orgao, cargo, salario, salario_tipo, tipo_oportunidade,
                     numero_edital, data_publicacao, inscricoes_inicio, inscricoes_fim, status, resumo,
                     numero_vagas, taxa_inscricao, carga_horaria, valor_hora, data_prova,
                     data_pagamento_taxa, data_resultado, requisitos,
                     banca_organizadora, tem_prova, exige_curriculo, problema_conferencia)
                values (%(municipio_id)s, %(orgao)s, %(cargo)s, %(salario)s, %(salario_tipo)s,
                        %(tipo_oportunidade)s, %(numero_edital)s, %(data_publicacao)s,
                        %(inscricoes_inicio)s, %(inscricoes_fim)s, %(status)s, %(resumo)s,
                        %(numero_vagas)s, %(taxa_inscricao)s, %(carga_horaria)s, %(valor_hora)s,
                        %(data_prova)s, %(data_pagamento_taxa)s, %(data_resultado)s,
                        %(requisitos)s, %(banca_organizadora)s, %(tem_prova)s,
                        %(exige_curriculo)s, %(problema_conferencia)s)
                returning id
                """,
                {
                    "municipio_id": municipio_id,
                    "orgao": orgao,
                    "cargo": cargo,
                    "salario": salario,
                    "salario_tipo": salario_tipo,
                    "tipo_oportunidade": tipo_oportunidade,
                    "numero_edital": numero_edital,
                    "data_publicacao": data_publicacao,
                    "inscricoes_inicio": inscricoes_inicio,
                    "inscricoes_fim": inscricoes_fim,
                    "status": status,
                    "resumo": resumo,
                    "numero_vagas": numero_vagas,
                    "taxa_inscricao": taxa_inscricao,
                    "carga_horaria": carga_horaria,
                    "valor_hora": valor_hora,
                    "data_prova": data_prova,
                    "data_pagamento_taxa": data_pagamento_taxa,
                    "data_resultado": data_resultado,
                    "requisitos": requisitos,
                    "banca_organizadora": banca_organizadora,
                    "tem_prova": tem_prova,
                    "exige_curriculo": exige_curriculo,
                    "problema_conferencia": Jsonb(problema_conferencia) if problema_conferencia is not None else None,
                },
            )
            vaga_id = cur.fetchone()[0]
            vaga_criada = True
        else:
            # Vaga já existe (dedup) — só PREENCHE o que está `null`, nunca
            # sobrescreve um valor já gravado por outra fonte.
            # `problema_conferencia` é a exceção: só muda quando
            # `atualizar_problema_conferencia=True` (ver docstring).
            cur.execute(
                """
                update public.vagas set
                    salario = coalesce(salario, %(salario)s),
                    salario_tipo = coalesce(salario_tipo, %(salario_tipo)s),
                    tipo_oportunidade = coalesce(tipo_oportunidade, %(tipo_oportunidade)s),
                    data_publicacao = coalesce(data_publicacao, %(data_publicacao)s),
                    inscricoes_inicio = coalesce(inscricoes_inicio, %(inscricoes_inicio)s),
                    inscricoes_fim = coalesce(inscricoes_fim, %(inscricoes_fim)s),
                    numero_vagas = coalesce(numero_vagas, %(numero_vagas)s),
                    taxa_inscricao = coalesce(taxa_inscricao, %(taxa_inscricao)s),
                    carga_horaria = coalesce(carga_horaria, %(carga_horaria)s),
                    valor_hora = coalesce(valor_hora, %(valor_hora)s),
                    data_prova = coalesce(data_prova, %(data_prova)s),
                    data_pagamento_taxa = coalesce(data_pagamento_taxa, %(data_pagamento_taxa)s),
                    data_resultado = coalesce(data_resultado, %(data_resultado)s),
                    requisitos = coalesce(requisitos, %(requisitos)s),
                    banca_organizadora = coalesce(banca_organizadora, %(banca_organizadora)s),
                    tem_prova = coalesce(tem_prova, %(tem_prova)s),
                    exige_curriculo = coalesce(exige_curriculo, %(exige_curriculo)s),
                    problema_conferencia = case when %(atualizar_problema_conferencia)s
                        then %(problema_conferencia)s else problema_conferencia end
                where id = %(vaga_id)s
                """,
                {
                    "vaga_id": vaga_id,
                    "salario": salario,
                    "salario_tipo": salario_tipo,
                    "tipo_oportunidade": tipo_oportunidade,
                    "data_publicacao": data_publicacao,
                    "inscricoes_inicio": inscricoes_inicio,
                    "inscricoes_fim": inscricoes_fim,
                    "numero_vagas": numero_vagas,
                    "taxa_inscricao": taxa_inscricao,
                    "carga_horaria": carga_horaria,
                    "valor_hora": valor_hora,
                    "data_prova": data_prova,
                    "data_pagamento_taxa": data_pagamento_taxa,
                    "data_resultado": data_resultado,
                    "requisitos": requisitos,
                    "banca_organizadora": banca_organizadora,
                    "tem_prova": tem_prova,
                    "exige_curriculo": exige_curriculo,
                    "atualizar_problema_conferencia": atualizar_problema_conferencia,
                    "problema_conferencia": Jsonb(problema_conferencia) if problema_conferencia is not None else None,
                },
            )

        cur.execute(
            """
            insert into public.vaga_evidencias
                (vaga_id, fonte_id, identificador_externo, url, tipo_documento, texto_extraido,
                 verificado_por_ia, pagina_pdf, url_print_pagina)
            values (%(vaga_id)s, %(fonte_id)s, %(identificador_externo)s, %(url)s, %(tipo_documento)s,
                    %(texto_extraido)s, false, %(pagina_pdf)s, %(url_print_pagina)s)
            on conflict (fonte_id, identificador_externo) do nothing
            returning id
            """,
            {
                "vaga_id": vaga_id,
                "fonte_id": fonte_id,
                "identificador_externo": identificador_externo,
                "url": url_evidencia,
                "tipo_documento": tipo_documento,
                "texto_extraido": texto_extraido,
                "pagina_pdf": pagina_pdf,
                "url_print_pagina": url_print_pagina,
            },
        )
        evidencia_row = cur.fetchone()

    return {"vaga_id": vaga_id, "evidencia_id": evidencia_row[0] if evidencia_row else None, "vaga_criada": vaga_criada}


def listar_vagas_pendentes(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Vagas com revisao_status='pendente', com dados de município e
    evidências — usado pela revisão automática via Gemini
    (revisao_ia.py + scripts/revisar_vagas.py)."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select v.id, v.orgao, v.cargo, v.salario, v.salario_tipo, v.numero_edital,
                   v.data_publicacao, v.inscricoes_inicio, v.inscricoes_fim,
                   v.status, v.resumo, m.nome, m.uf
            from public.vagas v
            join public.municipios m on m.codigo_ibge = v.municipio_id
            where v.revisao_status = 'pendente'
            order by v.detectada_em
            """
        )
        colunas = [
            "id", "orgao", "cargo", "salario", "salario_tipo", "numero_edital", "data_publicacao",
            "inscricoes_inicio", "inscricoes_fim", "status", "resumo",
            "municipio_nome", "municipio_uf",
        ]
        vagas = [dict(zip(colunas, row)) for row in cur.fetchall()]

    with conn.cursor() as cur:
        for vaga in vagas:
            cur.execute(
                """
                select ve.url, ve.tipo_documento, ve.texto_extraido, f.nome
                from public.vaga_evidencias ve
                join public.fontes f on f.id = ve.fonte_id
                where ve.vaga_id = %(vaga_id)s
                """,
                {"vaga_id": vaga["id"]},
            )
            vaga["evidencias"] = [
                {"url": row[0], "tipo_documento": row[1], "texto_extraido": row[2], "fonte": row[3]}
                for row in cur.fetchall()
            ]
    return vagas


def listar_vagas_revisadas_para_consistencia(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Vagas já revisadas (aprovada/rejeitada/incompleta), com os mesmos
    campos que `listar_vagas_pendentes` usa pra montar o payload de
    revisão, mais `fonte_id`/`municipio_id` — usado por
    `scripts/verificar_consistencia_revisao.py` pra agrupar "vagas irmãs"
    do mesmo edital real (mesma fonte + mesmo município + mesmo
    `numero_edital`) e achar decisão que diverge da maioria (achado da
    auditoria de revisão, 2026-09-11: a revisão não é determinística —
    mesmo dado de entrada, decisão diferente chamada a chamada). Só
    considera a PRIMEIRA evidência de cada vaga pra `fonte_id` — uma vaga
    tem no máximo 1 fonte na prática (achado confirmado em
    `aplicar_revisao`, que já marca toda evidência da vaga junto).

    Exclui vaga rejeitada pelo filtro determinístico de médico
    (`revisao_motivo` começando com `[filtro médico]`, ver
    `scripts/revisar_vagas.py`/`classificar_medico.py`, 2026-09-12): sem
    isso, um edital com vários cargos não-médico (maioria, sempre
    rejeitada por profissão) e 1 médico aprovado marcaria o médico como
    "divergente da maioria" e arriscaria reverter a aprovação real — essa
    2ª passada existe pra corrigir inconsistência do Gemini, não faz
    sentido pra decisão que nunca passou por ele.

    NÃO filtra mais por `numero_edital is not null` (removido 2026-09-14,
    achado da checagem externa de 2026-09-15 em `TAREFAS.md`): vaga sem
    número de edital — comum na descoberta via Vigia/Serper — ficava fora
    do agrupamento de "vagas irmãs" mesmo com mesma fonte+município+órgão,
    ponto cego que deixou 2 vagas médicas rejeitadas por não-determinismo
    do Gemini nunca entrarem no consenso. `consistencia_revisao.agrupar_por_edital`
    agora cai num fallback por `orgao` normalizado quando `numero_edital`
    é nulo."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select v.id, v.orgao, v.cargo, v.salario, v.salario_tipo, v.numero_edital,
                   v.data_publicacao, v.inscricoes_inicio, v.inscricoes_fim,
                   v.status, v.resumo, v.revisao_status, v.municipio_id, m.nome, m.uf,
                   (
                     select ve.fonte_id from public.vaga_evidencias ve
                     where ve.vaga_id = v.id
                     order by ve.detectada_em asc
                     limit 1
                   ) as fonte_id
            from public.vagas v
            join public.municipios m on m.codigo_ibge = v.municipio_id
            where v.revisao_status in ('aprovada', 'rejeitada', 'incompleta')
              and left(coalesce(v.revisao_motivo, ''), 15) != '[filtro médico]'
              and coalesce(v.revisao_motivo, '') not ilike 'a pedido do usu%'  -- aprovação/rejeição manual do usuário nunca é reavaliada
            order by v.municipio_id, v.numero_edital
            """
        )
        colunas = [
            "id", "orgao", "cargo", "salario", "salario_tipo", "numero_edital", "data_publicacao",
            "inscricoes_inicio", "inscricoes_fim", "status", "resumo", "revisao_status",
            "municipio_id", "municipio_nome", "municipio_uf", "fonte_id",
        ]
        vagas = [dict(zip(colunas, row)) for row in cur.fetchall()]

    with conn.cursor() as cur:
        for vaga in vagas:
            cur.execute(
                """
                select ve.url, ve.tipo_documento, ve.texto_extraido, f.nome
                from public.vaga_evidencias ve
                join public.fontes f on f.id = ve.fonte_id
                where ve.vaga_id = %(vaga_id)s
                """,
                {"vaga_id": vaga["id"]},
            )
            vaga["evidencias"] = [
                {"url": row[0], "tipo_documento": row[1], "texto_extraido": row[2], "fonte": row[3]}
                for row in cur.fetchall()
            ]
    return vagas


def aplicar_revisao(conn: psycopg.Connection, *, vaga_id: str, decisao: str, motivo: str) -> None:
    """Grava o resultado da revisão automática via Gemini: revisao_status,
    revisao_motivo, revisado_em; revisado_por fica NULL (sem humano — ver
    docs/revisao_automatica_gemini.md no repo principal). Marca toda
    evidência da vaga como verificado_por_ia=true — o Gemini avaliou os
    dados extraídos de todas elas nesta mesma chamada. Também grava 1
    evento em `vagas_conferencias` (migration 037, repo principal) — log
    de auditoria, nunca sobrescreve nada."""
    with conn.cursor() as cur:
        cur.execute(
            """
            update public.vagas
            set revisao_status = %(decisao)s,
                revisao_motivo = %(motivo)s,
                revisado_em = now(),
                revisado_por = null
            where id = %(vaga_id)s
              and coalesce(revisao_motivo, '') not ilike 'a pedido do usu%%'  -- decisão manual do usuário nunca é sobrescrita pelo Gemini
            """,
            {"decisao": decisao, "motivo": motivo, "vaga_id": vaga_id},
        )
        cur.execute(
            "update public.vaga_evidencias set verificado_por_ia = true where vaga_id = %(vaga_id)s",
            {"vaga_id": vaga_id},
        )
    registrar_conferencia(
        conn, vaga_id=vaga_id, conferido_por="gemini_revisao_automatica", resultado=decisao, detalhe=motivo
    )


def listar_evidencias_pdf_sem_print(conn: psycopg.Connection, *, limite: int) -> list[dict[str, Any]]:
    """Evidência tipo `pdf` sem `pagina_pdf`/`url_print_pagina` gravados —
    backlog anterior a 2026-09-09 (campo `pagina` só passou a existir no
    prompt do Gemini nessa data, ver `evidencia_imagem.py`). Ordenado pela
    vaga mais recente primeiro (`vagas.detectada_em desc`), decisão do
    usuário 2026-09-10: priorizar vaga atual sobre backlog antigo.
    Usado por `scripts/backfill_print_evidencias.py`.

    Restrito a `categoria_saude = 'medico'` + `revisao_status = 'aprovada'`
    (achado real 2026-09-18: sem esse filtro, o orçamento diário de
    `LIMITE_TOTAL` era gasto em evidência de vaga rejeitada/outra
    profissão — 4337 evidência pendente no total, mas só 435 eram de
    vaga médica aprovada de verdade visível ao usuário; cobertura real
    travada em ~23% mesmo com o cron rodando com sucesso todo dia).
    Mesmo recorte de escopo já aplicado no resto do produto (`vagas_pagina`
    no repo principal, `listar_vagas_medicas_incompletas` aqui)."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select ve.id, ve.vaga_id, ve.url, v.cargo
            from public.vaga_evidencias ve
            join public.vagas v on v.id = ve.vaga_id
            where ve.tipo_documento = 'pdf'
              and ve.pagina_pdf is null
              and ve.url_print_pagina is null
              and ve.url is not null
              and v.categoria_saude = 'medico'
              and v.revisao_status = 'aprovada'
            order by v.detectada_em desc
            limit %(limite)s
            """,
            {"limite": limite},
        )
        colunas = ["id", "vaga_id", "url", "cargo"]
        return [dict(zip(colunas, row)) for row in cur.fetchall()]


def atualizar_print_evidencia(
    conn: psycopg.Connection, *, evidencia_id: str, pagina_pdf: int, url_print_pagina: str
) -> None:
    """Preenche `pagina_pdf`/`url_print_pagina` numa evidência já
    existente (backfill) — único ponto do código que faz `update` nesses
    2 campos; toda gravação nova continua passando por
    `inserir_vaga_com_evidencia`."""
    with conn.cursor() as cur:
        cur.execute(
            """
            update public.vaga_evidencias
            set pagina_pdf = %(pagina_pdf)s, url_print_pagina = %(url_print_pagina)s
            where id = %(evidencia_id)s
            """,
            {"evidencia_id": evidencia_id, "pagina_pdf": pagina_pdf, "url_print_pagina": url_print_pagina},
        )


#: Campos estruturados do edital (migrations 018/027/028 no repo
#: principal) que `scripts/auditar_completude_vagas.py` tenta preencher
#: numa vaga médica já aprovada mas incompleta — usado tanto pra achar
#: candidata (`listar_vagas_medicas_incompletas`) quanto como allowlist de
#: `atualizar_campos_vaga` (nunca aceita coluna fora desta lista, pra não
#: virar um update genérico arbitrário).
CAMPOS_COMPLETUDE = (
    "numero_vagas", "taxa_inscricao", "carga_horaria", "valor_hora",
    "data_prova", "requisitos", "banca_organizadora", "tem_prova",
    "exige_curriculo", "salario", "salario_tipo", "inscricoes_inicio", "inscricoes_fim",
)


#: Vaga que a auditoria releu sem achar nada novo (o edital simplesmente não traz o
#: campo) só volta à fila depois destes dias. Medido em 2026-10-28: 233 vagas
#: relidas ~3x em 5 dias, 90% `sem_alteracao` — ~170 chamadas/dia de Gemini quase
#: sem ganho, e o job estourava o timeout de 90 min todo dia.
DIAS_CARENCIA_AUDITORIA = 10


def listar_vagas_medicas_incompletas(
    conn: psycopg.Connection, *, minimo_campos_faltando: int = 3, limite: int,
    dias_carencia: int = DIAS_CARENCIA_AUDITORIA,
) -> list[dict[str, Any]]:
    """Vaga médica já aprovada e visível ao usuário (mesma regra de
    `vagas_pagina` no repo principal: `revisao_status = 'aprovada'` +
    `categoria_saude = 'medico'`) com pelo menos `minimo_campos_faltando`
    dos campos de `CAMPOS_COMPLETUDE` nulos — candidata a reprocessamento
    por `scripts/auditar_completude_vagas.py` (objetivo do usuário,
    2026-09-12: vaga aprovada com informação incompleta obriga quem usa o
    site a abrir o edital original pra descobrir o básico). Só considera
    a PRIMEIRA evidência de cada vaga pra reler o link — mesma limitação
    documentada em `listar_vagas_revisadas_para_consistencia` (1 fonte por
    vaga na prática)."""
    campos_nulos_sql = " + ".join(f"(v.{campo} is null)::int" for campo in CAMPOS_COMPLETUDE)
    with conn.cursor() as cur:
        cur.execute(
            f"""
            select v.id, v.cargo, v.orgao, v.numero_edital, v.municipio_id, m.nome, m.uf,
                   v.numero_vagas, v.taxa_inscricao, v.carga_horaria, v.valor_hora,
                   v.data_prova, v.requisitos, v.banca_organizadora, v.tem_prova,
                   v.exige_curriculo, v.salario, v.salario_tipo, v.inscricoes_inicio, v.inscricoes_fim,
                   ev.id as evidencia_id, ev.fonte_id, ev.url, ev.tipo_documento
            from public.vagas v
            join public.municipios m on m.codigo_ibge = v.municipio_id
            join lateral (
                select ve.id, ve.fonte_id, ve.url, ve.tipo_documento
                from public.vaga_evidencias ve
                where ve.vaga_id = v.id
                order by ve.detectada_em asc
                limit 1
            ) ev on true
            where v.revisao_status = 'aprovada'
              and v.categoria_saude = 'medico'
              and ({campos_nulos_sql}) >= %(minimo)s
              and not exists (
                select 1 from public.vagas_conferencias c
                where c.vaga_id = v.id
                  and c.conferido_por = 'auditoria_completude'
                  and c.resultado in ('sem_alteracao', 'releitura_falhou')
                  and c.conferido_em > now() - make_interval(days => %(carencia)s)
              )
            order by coalesce(v.inscricoes_fim >= current_date, false) desc, v.detectada_em desc
            limit %(limite)s
            """,
            {"minimo": minimo_campos_faltando, "limite": limite, "carencia": dias_carencia},
        )
        colunas = [coluna.name for coluna in cur.description]
        return [dict(zip(colunas, row)) for row in cur.fetchall()]


def listar_vagas_medicas_so_fonte_indice(conn: psycopg.Connection, *, limite: int) -> list[dict[str, Any]]:
    """Vaga médica já aprovada cuja ÚNICA evidência salva vem de fonte
    `tipo = 'indice'` (Vigia/Serper, Google News RSS — descoberta ampla,
    não a banca/prefeitura de verdade) — nunca achamos o link do edital
    oficial em si, só a notícia/índice que apontou pra existência da
    vaga. Pedido do usuário (2026-09-28): mostrar um 2º link "edital
    oficial" ao lado do link da fonte sempre que possível — esta função
    seleciona quem ainda não tem esse 2º link pra `auditar_completude_
    vagas.py` tentar achar via busca (mesmo orçamento de Serper já usado
    pra reparar link quebrado, ver `LIMITE_SERPER_POR_EXECUCAO`).
    `not exists` evidência de fonte oficial = nunca achamos o edital
    ainda (não reprocessa vaga que já tem as duas)."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select v.id, v.cargo, v.orgao, v.numero_edital, v.municipio_id, m.nome, m.uf,
                   ev.id as evidencia_id, ev.fonte_id, ev.url, ev.tipo_documento
            from public.vagas v
            join public.municipios m on m.codigo_ibge = v.municipio_id
            join lateral (
                select ve.id, ve.fonte_id, ve.url, ve.tipo_documento
                from public.vaga_evidencias ve
                where ve.vaga_id = v.id
                order by ve.detectada_em asc
                limit 1
            ) ev on true
            where v.revisao_status = 'aprovada'
              and v.categoria_saude = 'medico'
              and exists (
                select 1 from public.vaga_evidencias ve2
                join public.fontes f on f.id = ve2.fonte_id
                where ve2.vaga_id = v.id and f.tipo = 'indice'
              )
              and not exists (
                select 1 from public.vaga_evidencias ve3
                join public.fontes f on f.id = ve3.fonte_id
                where ve3.vaga_id = v.id and f.tipo = 'oficial'
              )
            order by v.detectada_em desc
            limit %(limite)s
            """,
            {"limite": limite},
        )
        colunas = [coluna.name for coluna in cur.description]
        return [dict(zip(colunas, row)) for row in cur.fetchall()]


def listar_vagas_medicas_para_completude_gemini(conn: psycopg.Connection, *, limite: int) -> list[dict[str, Any]]:
    """Vaga médica já aprovada que `completude_gemini.py` ainda NUNCA
    conferiu (`not exists` em `vagas_conferencias` com
    `conferido_por='completude_gemini'`) — diferente de
    `listar_vagas_medicas_incompletas`, não exige campo faltando: a
    conferência de natureza (é concurso/PSS de emprego, ou residência
    médica/fellowship disfarçado de vaga? — achado real 2026-09-18, Santa
    Casa de BH) vale a pena mesmo em vaga com todo campo já preenchido.
    Cada vaga é conferida no máximo 1x por este módulo (registra em
    `vagas_conferencias` mesmo quando `resultado='sem_alteracao'`) —
    nunca reprocessa a mesma vaga em execução seguinte, pra não gastar
    cota do Gemini de novo sem necessidade.

    Ordena vaga com evidência já em PDF primeiro (achado real,
    2026-09-23: `completude_gemini.consultar` só precisa da tool
    `google_search` — cota própria, separada e bem mais escassa que o
    resto — quando a evidência NÃO é PDF, ver `precisa_link_pdf`; vaga
    com PDF resolve só com `url_context`). Processa o máximo de vaga
    "barata" antes de esbarrar na cota de busca, em vez de travar o lote
    inteiro logo na 1ª vaga que exige busca."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select v.id, v.cargo, v.orgao, v.numero_edital, v.municipio_id, m.nome, m.uf,
                   v.numero_vagas, v.taxa_inscricao, v.carga_horaria, v.valor_hora,
                   v.data_prova, v.requisitos, v.banca_organizadora, v.tem_prova,
                   v.exige_curriculo, v.salario, v.salario_tipo, v.inscricoes_inicio, v.inscricoes_fim,
                   ev.id as evidencia_id, ev.fonte_id, ev.url, ev.tipo_documento
            from public.vagas v
            join public.municipios m on m.codigo_ibge = v.municipio_id
            join lateral (
                select ve.id, ve.fonte_id, ve.url, ve.tipo_documento
                from public.vaga_evidencias ve
                where ve.vaga_id = v.id
                order by ve.detectada_em asc
                limit 1
            ) ev on true
            where v.revisao_status = 'aprovada'
              and v.categoria_saude = 'medico'
              and not exists (
                select 1 from public.vagas_conferencias vc
                where vc.vaga_id = v.id and vc.conferido_por = 'completude_gemini'
              )
            order by (ev.tipo_documento = 'pdf') desc, v.detectada_em desc
            limit %(limite)s
            """,
            {"limite": limite},
        )
        colunas = [coluna.name for coluna in cur.description]
        return [dict(zip(colunas, row)) for row in cur.fetchall()]


#: Datas extraídas só em rotina separada (`scripts/completude_datas_extras.py`),
#: fora de `CAMPOS_COMPLETUDE` de propósito: edital sem essas datas é normal e
#: não pode contar como "vaga incompleta" (senão a completude reprocessaria
#: todas as vagas pra sempre e gastaria cota do Gemini).
CAMPOS_DATAS_EXTRAS = ("data_pagamento_taxa", "data_resultado")


def listar_vagas_abertas_para_datas_extras(conn: psycopg.Connection, *, limite: int) -> list[dict[str, Any]]:
    """Vaga médica aprovada, aberta hoje, com evidência em PDF e sem nenhuma
    das duas datas extras, que `completude_datas_extras.py` ainda NUNCA
    conferiu (`vagas_conferencias.conferido_por = 'datas_extras_gemini'`).
    Só PDF de propósito: `completude_gemini.consultar` então usa só
    `url_context` (sem `google_search`, cota escassa)."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select v.id, v.cargo, v.orgao, v.numero_edital, m.nome, m.uf,
                   v.data_pagamento_taxa, v.data_resultado,
                   ev.url, ev.tipo_documento
            from public.vagas v
            join public.municipios m on m.codigo_ibge = v.municipio_id
            join lateral (
                select ve.url, ve.tipo_documento
                from public.vaga_evidencias ve
                where ve.vaga_id = v.id and ve.tipo_documento = 'pdf' and ve.url is not null
                order by ve.detectada_em asc
                limit 1
            ) ev on true
            where v.revisao_status = 'aprovada'
              and v.categoria_saude = 'medico'
              and (v.inscricoes_inicio is not null or v.inscricoes_fim is not null)
              and (v.inscricoes_fim is null or v.inscricoes_fim >= current_date)
              and (v.inscricoes_inicio is null or v.inscricoes_inicio <= current_date)
              and v.data_pagamento_taxa is null and v.data_resultado is null
              and not exists (
                select 1 from public.vagas_conferencias vc
                where vc.vaga_id = v.id and vc.conferido_por = 'datas_extras_gemini'
              )
            order by v.inscricoes_fim asc nulls last, v.detectada_em desc
            limit %(limite)s
            """,
            {"limite": limite},
        )
        colunas = [coluna.name for coluna in cur.description]
        return [dict(zip(colunas, row)) for row in cur.fetchall()]


def atualizar_datas_extras(conn: psycopg.Connection, *, vaga_id: str, campos: dict[str, Any]) -> None:
    """Grava só `data_pagamento_taxa`/`data_resultado` (nunca sobrescreve valor existente)."""
    invalidos = set(campos) - set(CAMPOS_DATAS_EXTRAS)
    if invalidos:
        raise ValueError(f"Campo não permitido em atualizar_datas_extras: {sorted(invalidos)}")
    if not campos:
        return
    atribuicoes = ", ".join(f"{coluna} = coalesce({coluna}, %({coluna})s)" for coluna in campos)
    with conn.cursor() as cur:
        cur.execute(f"update public.vagas set {atribuicoes} where id = %(vaga_id)s", {**campos, "vaga_id": vaga_id})


def atualizar_campos_vaga(conn: psycopg.Connection, *, vaga_id: str, campos: dict[str, Any]) -> None:
    """Preenche só os campos passados em `campos` (subconjunto de
    `CAMPOS_COMPLETUDE`) — usado por `scripts/auditar_completude_vagas.py`
    pra completar dado que faltava numa vaga já aprovada. Quem decide o
    que entra em `campos` é o chamador: só o que estava `null` e foi
    encontrado de novo — esta função nunca sobrescreve um campo que já
    tinha valor porque nunca recebe esse campo no dicionário pra começo
    de conversa. `campos` vazio é no-op (evita gerar `update` sem
    `set`)."""
    campos_invalidos = set(campos) - set(CAMPOS_COMPLETUDE)
    if campos_invalidos:
        raise ValueError(f"Campo não permitido em atualizar_campos_vaga: {sorted(campos_invalidos)}")
    if not campos:
        return
    atribuicoes = ", ".join(f"{coluna} = %({coluna})s" for coluna in campos)
    with conn.cursor() as cur:
        cur.execute(
            f"update public.vagas set {atribuicoes} where id = %(vaga_id)s",
            {**campos, "vaga_id": vaga_id},
        )


def marcar_nao_e_vaga_de_emprego(conn: psycopg.Connection, *, vaga_id: str, motivo: str) -> None:
    """Reverte uma vaga já `aprovada` pra `rejeitada` quando a conferência
    de completude (`completude_gemini.py`) descobre, pesquisando o edital
    de verdade, que não é uma vaga de emprego via concurso/PSS — é
    residência médica, fellowship, estágio ou outro processo de formação.
    Achado real 2026-09-18: edital "de fellowship" da Santa Casa de
    Misericórdia de BH (16 vagas) passou pela revisão normal do Gemini
    (que só vê campo estruturado, não lê o edital) e só foi pego na
    conferência manual do usuário. Mesmo formato de
    `aplicar_revisao` (revisao_status/motivo/revisado_em), mas
    `conferido_por='completude_gemini'` no log de auditoria, não
    `'gemini_revisao_automatica'` — decisão veio da conferência
    posterior, não da 1ª revisão."""
    with conn.cursor() as cur:
        cur.execute(
            """
            update public.vagas
            set revisao_status = 'rejeitada', revisao_motivo = %(motivo)s,
                revisado_em = now(), revisado_por = null
            where id = %(vaga_id)s
              and coalesce(revisao_motivo, '') not ilike 'a pedido do usu%%'  -- decisão manual do usuário nunca é sobrescrita
            """,
            {"motivo": motivo, "vaga_id": vaga_id},
        )
    registrar_conferencia(
        conn, vaga_id=vaga_id, conferido_por="completude_gemini",
        resultado="rejeitada_nao_e_concurso", detalhe=motivo,
    )


def registrar_evidencia_adicional(
    conn: psycopg.Connection,
    *,
    vaga_id: str,
    fonte_id: str,
    identificador_externo: str,
    url: str,
    tipo_documento: str,
) -> str | None:
    """Adiciona uma evidência EXTRA a uma vaga já existente — nunca troca
    nem apaga a evidência original, só soma (`vaga_evidencias.vaga_id` já
    é 1:N por design). Usado quando
    `scripts/auditar_completude_vagas.py` acha um link mais atual/correto
    pro mesmo edital via busca, porque o link original está quebrado ou
    não abre a página certa (achado que motivou esta rotina, 2026-09-12).
    `verificado_por_ia=false`: achar um link não é o mesmo que confirmar
    que o conteúdo bate — fica pendente de conferência, mesmo tratamento
    que toda evidência nova recebe no resto do pipeline. Devolve `None`
    (sem erro) se o mesmo `(fonte_id, identificador_externo)` já existir
    (dedup igual a `inserir_vaga_com_evidencia`)."""
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into public.vaga_evidencias
                (vaga_id, fonte_id, identificador_externo, url, tipo_documento, verificado_por_ia)
            values (%(vaga_id)s, %(fonte_id)s, %(identificador_externo)s, %(url)s, %(tipo_documento)s, false)
            on conflict (fonte_id, identificador_externo) do nothing
            returning id
            """,
            {
                "vaga_id": vaga_id,
                "fonte_id": fonte_id,
                "identificador_externo": identificador_externo,
                "url": url,
                "tipo_documento": tipo_documento,
            },
        )
        row = cur.fetchone()
        return row[0] if row else None


def registrar_consulta_serper(
    conn: psycopg.Connection,
    *,
    origem: str,
    consulta: str,
    resultados: int,
    links_novos_na_execucao: int = 0,
    casados: int = 0,
    sinais_novos: int = 0,
    vagas_extraidas: int = 0,
    vagas_criadas: int = 0,
    vagas_medicas_criadas: int = 0,
    erro: str | None = None,
) -> None:
    """1 linha em `public.serper_consultas_log` (migration 071, repo principal)
    por consulta paga à Serper. Best-effort: falha de log nunca derruba a coleta."""
    try:
        with conn.transaction():
            conn.execute(
                "insert into public.serper_consultas_log (origem, consulta, resultados, links_novos_na_execucao,"
                " casados, sinais_novos, vagas_extraidas, vagas_criadas, vagas_medicas_criadas, erro)"
                " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (origem, consulta, resultados, links_novos_na_execucao, casados, sinais_novos,
                 vagas_extraidas, vagas_criadas, vagas_medicas_criadas, erro),
            )
    except Exception as exc:
        print(f"aviso: não consegui registrar consulta Serper no log: {exc}", file=sys.stderr)


def registrar_conferencia(
    conn: psycopg.Connection,
    *,
    vaga_id: str,
    conferido_por: str,
    resultado: str,
    detalhe: str | None = None,
) -> None:
    """Grava 1 evento em `public.vagas_conferencias` (migration 037, repo
    principal) — log só-insert de auditoria: quem conferiu a vaga, quando,
    com que resultado. Nunca sobrescreve evento anterior, só soma; "quantas
    vezes uma vaga foi conferida" é só `count(*)` sobre isto.
    `conferido_por` é restrito pelo CHECK da tabela ('gemini_revisao_automatica',
    'auditoria_completude', 'checagem_externa_google')."""
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into public.vagas_conferencias (vaga_id, conferido_por, resultado, detalhe)
            values (%(vaga_id)s, %(conferido_por)s, %(resultado)s, %(detalhe)s)
            """,
            {"vaga_id": vaga_id, "conferido_por": conferido_por, "resultado": resultado, "detalhe": detalhe},
        )


def _gravar_execucao(
    script: str, *, iniciado_em: datetime, status: str, detalhe: str | None
) -> None:
    with conectar() as conn, conn.cursor() as cur:
        cur.execute(
            """
            insert into public.execucoes_scraper (script, iniciado_em, status, detalhe)
            values (%(script)s, %(iniciado_em)s, %(status)s, %(detalhe)s)
            """,
            {"script": script, "iniciado_em": iniciado_em, "status": status, "detalhe": detalhe},
        )
        conn.commit()


def registrar_execucao_interrompida(script: str, *, motivo: str) -> None:
    """Grava `status='falha'` em `public.execucoes_scraper` pra uma
    execução que nem chegou a rodar dentro de `db.rastrear_execucao`
    (ex: job do GitHub Actions cancelado por estourar `timeout-minutes`)
    — sem isso, essa falha só existia no histórico de runs do GitHub
    Actions, que expira, sem deixar rastro consultável (achado real:
    workflow `scrape-diario.yml` já estourou o timeout mais de uma vez
    sem gravar nada no banco). Usa o mesmo status `'falha'` que
    `rastrear_execucao` já usa pra erro genérico (`status` tem CHECK
    restrito a `'sucesso'`/`'falha'`, migration 011 — não criar valor
    novo sem migration) — `motivo` no `detalhe` distingue o caso de
    timeout/cancelamento de um erro de código normal.

    `iniciado_em`/`finalizado_em` ficam iguais a "agora": não dá pra
    saber quando o job cancelado de verdade começou a partir daqui (isso
    fica no histórico do GitHub Actions), só que ele não terminou."""
    _gravar_execucao(script, iniciado_em=datetime.now(timezone.utc), status="falha", detalhe=motivo)


class ContextoExecucao:
    """Devolvido por `rastrear_execucao` pra quem quiser anotar um
    resumo (ex: "avaliadas=200 alteradas=5") no `detalhe` gravado em
    caso de sucesso — opcional, `detalhe` fica `None` se ninguém setar."""

    def __init__(self) -> None:
        self.detalhe: str | None = None


@contextmanager
def rastrear_execucao(script: str) -> Iterator[ContextoExecucao]:
    """Registra em `public.execucoes_scraper` o resultado de rodar um
    `scripts/rodar_*.py`/`revisar_vagas.py` inteiro — resolve item
    pendente do TAREFAS.md ("Acompanhar falhas de monitoramento"): antes
    disso, uma falha (ex: canário do DOM/AMM-MG abortando por
    throttling, timeout do IMESO no IBGE) só existia no log do GitHub
    Actions, sem histórico consultável.

    Uso: `with db.rastrear_execucao("rodar_instar.py"): ...corpo do
    main()...`. Grava "sucesso" se o bloco terminar sem levantar,
    "falha" com o traceback (truncado) se levantar — e sempre relança a
    exceção original, nunca a engole (quem chama continua decidindo o
    que fazer com a falha, ex: não derrubar os outros steps do cron).

    O objeto cedido (`as execucao`) deixa quem chama setar
    `execucao.detalhe` antes do bloco terminar, pra gravar um resumo
    junto do `status='sucesso'` — sem isso, "rodou e não achou nada pra
    fazer" e "rodou e não conseguiu nada silenciosamente" ficam
    indistinguíveis só olhando `execucoes_scraper`."""
    inicio = datetime.now(timezone.utc)
    contexto = ContextoExecucao()
    try:
        yield contexto
    except Exception:
        _gravar_execucao(script, iniciado_em=inicio, status="falha", detalhe=traceback.format_exc()[-4000:])
        raise
    else:
        _gravar_execucao(script, iniciado_em=inicio, status="sucesso", detalhe=contexto.detalhe)
