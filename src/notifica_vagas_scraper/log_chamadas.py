"""Log por chamada de leitura de documento (migration 142, `gemini_chamadas_log`).

Só mede: nunca muda o comportamento da leitura. Tudo aqui é best-effort — sem
`DATABASE_URL`, em teste (`PYTEST_CURRENT_TEST`) ou com `GEMINI_LOG_DESLIGADO=1`
vira no-op, e qualquer erro de banco é engolido (log nunca derruba nem atrasa o
workflow além de uma gravação curta). Sem texto de vaga nem dado pessoal: guarda
tamanho, tokens, tempo, hash e só os NOMES dos campos extraídos.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from typing import Any

import psycopg

from . import quota_gemini

_CAMPOS_EDITAL = (
    "numero_edital", "orgao", "data_publicacao", "inscricoes_inicio", "inscricoes_fim", "taxa_inscricao",
    "data_prova", "data_pagamento_taxa", "data_resultado", "tipo_oportunidade", "banca_organizadora",
)
_CAMPOS_VAGA = ("cargo", "vagas_qtd", "salario", "salario_tipo", "requisitos", "carga_horaria")

_ultimo_id: int | None = None
_paginas_por_hash: dict[str, int | None] = {}


def _ativo() -> bool:
    return bool(os.environ.get("DATABASE_URL")) and not os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("GEMINI_LOG_DESLIGADO")


def _contar_paginas(pdf: bytes, hash_pdf: str) -> int | None:
    if hash_pdf not in _paginas_por_hash:
        try:
            import pdfplumber

            with pdfplumber.open(io.BytesIO(pdf)) as doc:
                _paginas_por_hash[hash_pdf] = len(doc.pages)
        except Exception:  # noqa: BLE001 - medir nunca pode quebrar a leitura
            _paginas_por_hash[hash_pdf] = None
    return _paginas_por_hash[hash_pdf]


def analisar_body(body: dict) -> dict[str, Any]:
    """tipo_entrada, bytes, páginas e hash do que vai na requisição."""
    tipo, total, hash_entrada, paginas = "texto", 0, None, None
    try:
        for conteudo in body.get("contents", []):
            for parte in conteudo.get("parts", []):
                if "inline_data" in parte:
                    pdf = base64.b64decode(parte["inline_data"].get("data", ""))
                    tipo, total = "pdf", total + len(pdf)
                    hash_entrada = hashlib.sha256(pdf).hexdigest()
                    paginas = _contar_paginas(pdf, hash_entrada)
                elif "text" in parte:
                    total += len(parte["text"].encode())
        if tipo == "texto":
            hash_entrada = hashlib.sha256(json.dumps(body.get("contents"), sort_keys=True).encode()).hexdigest()
    except Exception:  # noqa: BLE001
        pass
    if any("url_context" in str(f) for f in body.get("tools", [])):
        tipo = "url"
    return {"tipo_entrada": tipo, "bytes_enviados": total, "paginas": paginas, "hash_entrada": hash_entrada}


def _inserir(valores: dict[str, Any]) -> int | None:
    global _ultimo_id
    if not _ativo():
        return None
    _ultimo_id = None
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as conn, conn.cursor() as cur:
            cur.execute(
                "select exists(select 1 from public.gemini_chamadas_log where hash_entrada = %(h)s)", {"h": valores.get("hash_entrada")}
            )
            valores["repetida"] = bool(valores.get("hash_entrada")) and bool(cur.fetchone()[0])
            colunas = ", ".join(valores)
            marcadores = ", ".join(f"%({c})s" for c in valores)
            cur.execute(f"insert into public.gemini_chamadas_log ({colunas}) values ({marcadores}) returning id", valores)
            _ultimo_id = cur.fetchone()[0]
            conn.commit()
            return _ultimo_id
    except Exception:  # noqa: BLE001
        return None


def registrar_gemini(modelo: str, body: dict, resposta: Any, duracao_ms: int) -> None:
    uso: dict = {}
    try:
        uso = resposta.json().get("usageMetadata", {}) or {}
    except Exception:  # noqa: BLE001
        pass
    entrada = (uso.get("promptTokenCount") or 0) + (uso.get("toolUsePromptTokenCount") or 0)
    _inserir({
        "origem": quota_gemini.origem_atual(), "metodo": "gemini", "modelo": modelo, **analisar_body(body),
        "tokens_entrada": entrada or None, "tokens_saida": uso.get("candidatesTokenCount"),
        "tokens_total": uso.get("totalTokenCount"), "duracao_ms": duracao_ms, "status_http": getattr(resposta, "status_code", None),
    })


def registrar_erro_rede(modelo: str, body: dict, duracao_ms: int) -> None:
    _inserir({"origem": quota_gemini.origem_atual(), "metodo": "gemini", "modelo": modelo, **analisar_body(body), "duracao_ms": duracao_ms, "status_http": 0})


def registrar_sem_ia(metodo: str, *, tipo_entrada: str = "nenhuma", bytes_enviados: int | None = None, paginas: int | None = None,
                     hash_entrada: str | None = None, duracao_ms: int | None = None, campos: list[str] | None = None) -> None:
    """Leitura que NÃO usa IA (regra, parser, cache), para comparar custo x qualidade."""
    _inserir({
        "origem": quota_gemini.origem_atual(), "metodo": metodo, "tipo_entrada": tipo_entrada, "bytes_enviados": bytes_enviados,
        "paginas": paginas, "hash_entrada": hash_entrada, "duracao_ms": duracao_ms, "tokens_total": 0,
        "campos_extraidos": json.dumps({"edital": campos or [], "vagas": None}),
    })


def registrar_campos_uteis(extraido: dict) -> None:
    """Depois do parse: quais campos a IA realmente trouxe e em que páginas estavam as vagas."""
    if not _ativo() or _ultimo_id is None or not isinstance(extraido, dict):
        return
    try:
        vagas = [v for v in (extraido.get("vagas") or []) if isinstance(v, dict)]
        campos = {
            "edital": [c for c in _CAMPOS_EDITAL if extraido.get(c) not in (None, "")],
            "vagas": len(vagas),
            "por_vaga": [c for c in _CAMPOS_VAGA if any(v.get(c) not in (None, "") for v in vagas)],
        }
        paginas = sorted({int(v["pagina"]) for v in vagas if str(v.get("pagina") or "").isdigit()})
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as conn, conn.cursor() as cur:
            cur.execute(
                "update public.gemini_chamadas_log set campos_extraidos = %(c)s, paginas_dos_campos = %(p)s where id = %(id)s",
                {"c": json.dumps(campos), "p": paginas or None, "id": _ultimo_id},
            )
            conn.commit()
    except Exception:  # noqa: BLE001
        pass
