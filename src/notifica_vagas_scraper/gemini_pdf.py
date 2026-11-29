"""Extração de cargo/salário/vagas de PDF de edital via Gemini.

Camada de auditoria/leitura sobre o que o scraper coletou, não o scraper em
si (decisão em CLAUDE.md do repo principal) — usada só para fontes onde a
informação básica não existe em HTML (ex: FGV, diferente da IMESO que já
expõe cargo/salário estruturado).

Modelo: Gemini 3.5 Flash-Lite/3.1 Flash-Lite (RPD 500, RPM 15, TPM 250k
CADA, independentes) — `quota_gemini.proximo_modelo()` intercala entre
os dois pelo de menor uso hoje (ver docstring de `quota_gemini.py`).
Chamada de verdade passa por `gemini_util.chamar_api`, que respeita RPM
E TPM por modelo (achado 2026-09-16: RPM sozinho não bastava — várias
chamadas de PDF grande em sequência estouravam TPM mesmo respeitando o
intervalo entre chamadas, causando 503/timeout em produção).
"""

from __future__ import annotations

import base64
import json
import os

from . import gemini_util, log_chamadas, quota_gemini

MODELO_PADRAO = quota_gemini.MODELO_PADRAO
URL_API = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"

PROMPT = """Você está lendo um edital de concurso público brasileiro em PDF.
Extraia um objeto JSON com:
- numero_edital (string, ex: "01/2026", ou null)
- orgao (nome do órgão/entidade que abriu o concurso, string ou null)
- data_publicacao (data "AAAA-MM-DD" de publicação do edital — se o
  documento for uma retificação, use a data da retificação mais recente
  indicada no cabeçalho ["Retificado em ..."], não a data do edital
  original; null se não encontrar nenhuma data de publicação/retificação)
- inscricoes_inicio (data "AAAA-MM-DD" de início das inscrições, ou null)
- inscricoes_fim (data "AAAA-MM-DD" de fim das inscrições, ou null)
- taxa_inscricao (number, valor numérico em reais da taxa de inscrição,
  sem "R$", ou null se não informada ou se houver isenção total sem valor
  base — a taxa depende do nível de escolaridade do cargo (fundamental,
  médio/técnico, superior): para vaga de MÉDICO use SEMPRE a taxa do nível
  superior, nunca a mais comum nem a do nível fundamental/médio; se o
  edital não trouxer a do nível superior, devolva null; não invente um
  número)
- data_prova (data "AAAA-MM-DD" da prova objetiva/escrita principal do
  concurso, ou null se não informada ou se ainda "a definir" — se houver
  provas em datas diferentes por cargo, use a data da prova objetiva
  comum a todos, se existir, senão null)
- data_pagamento_taxa (data "AAAA-MM-DD" do último dia para pagar a taxa de
  inscrição — vencimento do boleto/Pix, que muitas vezes é depois do fim das
  inscrições — ou null se o documento não informar essa data de forma
  explícita; não deduza a partir do fim das inscrições)
- data_resultado (data "AAAA-MM-DD" prevista para divulgação do resultado
  (final ou da prova objetiva, a mais relevante), ou null se não informada ou
  "a definir"; não invente)
- tipo_oportunidade (classifique o processo como um destes valores fixos,
  baseado no que o edital diz sobre o vínculo — use null só se genuinamente
  não der pra determinar):
  - "concurso_efetivo": concurso público pra cargo efetivo/estatutário
  - "processo_seletivo_temporario": processo seletivo simplificado (PSS)
    pra contrato temporário
  - "credenciamento": credenciamento de prestador de serviço, sem vínculo
    empregatício
  - "contratacao_emergencial": contratação emergencial/urgente
  - "selecao_plantao": seleção específica pra plantonista/escala de
    plantão (só use esta se TODAS as vagas do edital forem de plantão —
    se for um concurso normal com só ALGUMAS vagas de plantão, use
    "concurso_efetivo" e marque salario_tipo="plantao" nas vagas
    específicas)
- banca_organizadora (string com o nome da banca/instituto que organiza o
  processo seletivo, ex: "IBFC", "FGV Conhecimento" — ou a string literal
  "própria" se o edital deixar claro que é a própria prefeitura/órgão
  conduzindo, sem banca terceirizada; null só se genuinamente não der pra
  determinar)
- tem_prova (true se o edital exige prova objetiva/escrita como etapa da
  seleção, false se a seleção é só por análise de currículo/títulos sem
  nenhuma prova, null se não der pra determinar)
- exige_curriculo (true se o edital exige envio/análise de currículo ou
  títulos como etapa da seleção — mesmo que também tenha prova — false se
  não menciona essa etapa, null se não der pra determinar)
- vagas: lista de vagas, cada uma com:
  - cargo (string — UM cargo por item da lista; se o documento listar mais
    de um cargo/especialidade junto na mesma linha, ex: "Enfermeiro, Médico
    Anestesiologista", crie um item separado na lista pra cada cargo, nunca
    concatene vários num único campo `cargo`)
  - pagina (int, o número da página do PDF — primeira página é 1 — onde
    está a linha/tabela com esse cargo; null só se genuinamente não der
    pra identificar em qual página aparece)
  - vagas_qtd (int ou null)
  - salario (number, o valor numérico em reais, sem "R$", ou null — se a
    remuneração for por hora/aula ou outra unidade que não dá pra
    converter num valor fixo sem informação adicional, deixe null; não
    invente um valor a partir de uma taxa horária)
  - salario_tipo ("mensal" se `salario` for remuneração fixa mensal,
    "plantao" se `salario` for valor por plantão/turno/escala, ou null
    se `salario` for null ou não der pra determinar qual dos dois é)
  - requisitos (string curta ou null)
  - carga_horaria (string ou null)
Responda APENAS com o objeto JSON, sem markdown, sem texto adicional."""


class ErroExtracaoGemini(Exception):
    pass


def extrair_vagas_de_pdf(
    pdf_bytes: bytes, *, api_key: str | None = None, modelo: str | None = None
) -> dict:
    """Retorna {"numero_edital", "orgao", "data_publicacao",
    "inscricoes_inicio", "inscricoes_fim", "taxa_inscricao", "data_prova",
    "data_pagamento_taxa", "data_resultado",
    "tipo_oportunidade", "banca_organizadora", "tem_prova",
    "exige_curriculo", "vagas": [{"cargo", "pagina", "vagas_qtd",
    "salario", "salario_tipo", "requisitos", "carga_horaria"}, ...]} —
    ver PROMPT.

    `modelo=None` (padrão) resolve dinamicamente via `quota_gemini`: usa
    gemini-3.5-flash-lite até ~470 chamadas no dia (entre todos os
    módulos que chamam Gemini), depois troca pra gemini-3.1-flash-lite
    (cota diária separada) — decisão do usuário, 2026-09-01."""
    chave = api_key or os.environ.get("GEMINI_API_KEY")
    if not chave:
        raise ErroExtracaoGemini("GEMINI_API_KEY não definida.")
    modelo = modelo or quota_gemini.proximo_modelo()

    body = {
        "contents": [
            {
                "parts": [
                    {"text": PROMPT},
                    {
                        "inline_data": {
                            "mime_type": "application/pdf",
                            "data": base64.b64encode(pdf_bytes).decode(),
                        }
                    },
                ]
            }
        ],
        "generationConfig": {"temperature": 0},
    }

    resposta = gemini_util.chamar_api(
        URL_API.format(modelo=modelo),
        body,
        chave=chave,
        modelo=modelo,
        timeout=90,
        tokens_estimados=gemini_util.ESTIMATIVA_TOKENS_PDF,
    )
    resposta.raise_for_status()
    dados = resposta.json()

    try:
        texto = dados["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError) as exc:
        raise ErroExtracaoGemini(f"Resposta inesperada do Gemini: {dados}") from exc

    try:
        extraido = gemini_util.parsear_json_resposta(texto)
    except json.JSONDecodeError as exc:
        raise ErroExtracaoGemini(f"JSON inválido do Gemini: {texto[:500]}") from exc
    log_chamadas.registrar_campos_uteis(extraido)
    return extraido


PROMPT_CONFERENCIA = """Você é uma segunda camada de conferência sobre vagas de concurso
público brasileiro já extraídas por uma leitura automática anterior do MESMO documento em anexo.
Seu trabalho não é extrair do zero — é caçar especificamente o que ficou faltando ou pode estar
errado.

Vagas já registradas deste documento, cada uma com os dados já conhecidos (JSON):
{vagas_atuais}

Para CADA vaga da lista acima, releia o documento inteiro (não só a página/linha onde o cargo
aparece — salário/taxa/prazo às vezes ficam em anexo separado, rodapé ou tabela remissiva no fim)
procurando:
1. Qualquer campo `null`/vazio no JSON: salario, salario_tipo, vagas_qtd, requisitos,
   carga_horaria, numero_edital, data_publicacao, inscricoes_inicio, inscricoes_fim, data_prova,
   taxa_inscricao, banca_organizadora, tem_prova, exige_curriculo.
2. Inconsistência entre o que já está registrado e o que o documento realmente diz (cargo com
   nome diferente do esperado, salário que parece ser de outro cargo, prazo já vencido marcado
   como aberto).

Responda APENAS um objeto JSON no formato:
{{"resultados": [
  {{
    "cargo": "<cargo exatamente como na lista de entrada>",
    "campos_encontrados": {{"<campo>": <valor>, ...}},
    "inconsistencias": [{{"campo": "...", "valor_registrado": ..., "valor_no_documento": ...,
                          "detalhe": "..."}}],
    "problema": null | {{"tipo": "documento_ilegivel" | "documento_nao_corresponde_ao_cargo" |
                          "campo_critico_ausente_mesmo_apos_releitura" | "outro",
                          "detalhe": "..."}}
  }}, ...
]}}

Regras:
- Nunca invente valor. Campo que você não conseguiu confirmar fica de fora de
  `campos_encontrados` — não repita o que já estava no JSON de entrada, não escreva null
  explícito.
- `problema` só é preenchido quando a conferência EM SI falhou ou achou algo preocupante. Se o
  campo genuinamente não consta no edital (ex: taxa de inscrição com isenção total), isso NÃO é
  problema — só deixe esse campo fora de `campos_encontrados`.
- Se o documento não corresponde a alguma vaga da lista (cargo errado, virou página de
  erro/bloqueio em vez do PDF), marque o `problema` dessa vaga especificamente — as outras da
  mesma lista podem estar OK.
Responda só o JSON, sem markdown, sem texto adicional."""


def conferir_vagas_de_pdf(
    pdf_bytes: bytes, vagas_atuais: list[dict], *, api_key: str | None = None, modelo: str | None = None
) -> dict:
    """2ª rodada de conferência (decisão do usuário, 2026-09-13): releitura
    do MESMO PDF focada em caçar campo faltando/inconsistência nas vagas
    já extraídas por `extrair_vagas_de_pdf`, em vez de aceitar a 1ª
    extração como definitiva. 1 chamada por DOCUMENTO (não por vaga) —
    `vagas_atuais` é a lista inteira das vagas daquele documento que
    precisam de conferência, pra não multiplicar consumo de cota.

    Retorna {"resultados": [{"cargo", "campos_encontrados",
    "inconsistencias", "problema"}, ...]} — ver `PROMPT_CONFERENCIA`.
    `problema` (quando não `null`) é {"tipo", "detalhe"}."""
    chave = api_key or os.environ.get("GEMINI_API_KEY")
    if not chave:
        raise ErroExtracaoGemini("GEMINI_API_KEY não definida.")
    modelo = modelo or quota_gemini.proximo_modelo()

    body = {
        "contents": [
            {
                "parts": [
                    {"text": PROMPT_CONFERENCIA.format(vagas_atuais=json.dumps(vagas_atuais, ensure_ascii=False))},
                    {
                        "inline_data": {
                            "mime_type": "application/pdf",
                            "data": base64.b64encode(pdf_bytes).decode(),
                        }
                    },
                ]
            }
        ],
        "generationConfig": {"temperature": 0},
    }

    resposta = gemini_util.chamar_api(
        URL_API.format(modelo=modelo),
        body,
        chave=chave,
        modelo=modelo,
        timeout=90,
        tokens_estimados=gemini_util.ESTIMATIVA_TOKENS_PDF,
    )
    resposta.raise_for_status()
    dados = resposta.json()

    try:
        texto = dados["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError) as exc:
        raise ErroExtracaoGemini(f"Resposta inesperada do Gemini: {dados}") from exc

    try:
        return gemini_util.parsear_json_resposta(texto)
    except json.JSONDecodeError as exc:
        raise ErroExtracaoGemini(f"JSON inválido do Gemini: {texto[:500]}") from exc


PROMPT_LOCALIZAR_PAGINA = """Este PDF é um edital de concurso público brasileiro. Em que \
página está o cargo "{cargo}" (a linha/tabela que lista esse cargo especificamente, com \
vagas/salário/requisitos dele)? Primeira página é 1. Responda APENAS um objeto JSON \
{{"pagina": <número inteiro> ou null se não encontrar}}, sem markdown, sem texto adicional."""


def localizar_pagina_cargo(
    pdf_bytes: bytes, cargo: str, *, api_key: str | None = None, modelo: str | None = None
) -> int | None:
    """Pergunta só a página onde um cargo específico aparece — prompt bem
    mais barato que `extrair_vagas_de_pdf` (não pede pra reler o edital
    inteiro cargo a cargo), usado só pelo backfill de print de evidência
    antiga (`scripts/backfill_print_evidencias.py`) quando a busca de
    texto sem IA (`pdfplumber`, sem custo) não acha o cargo numa página
    única — decisão do usuário 2026-09-10: gastar pouca cota de Gemini
    nisso, capada por execução (ver `LIMITE_IA` no script)."""
    chave = api_key or os.environ.get("GEMINI_API_KEY")
    if not chave:
        raise ErroExtracaoGemini("GEMINI_API_KEY não definida.")
    modelo = modelo or quota_gemini.proximo_modelo()

    body = {
        "contents": [
            {
                "parts": [
                    {"text": PROMPT_LOCALIZAR_PAGINA.format(cargo=cargo)},
                    {"inline_data": {"mime_type": "application/pdf", "data": base64.b64encode(pdf_bytes).decode()}},
                ]
            }
        ],
        "generationConfig": {"temperature": 0},
    }

    resposta = gemini_util.chamar_api(
        URL_API.format(modelo=modelo),
        body,
        chave=chave,
        modelo=modelo,
        timeout=90,
        tokens_estimados=gemini_util.ESTIMATIVA_TOKENS_PDF,
    )
    resposta.raise_for_status()
    dados = resposta.json()

    try:
        texto = dados["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError) as exc:
        raise ErroExtracaoGemini(f"Resposta inesperada do Gemini: {dados}") from exc

    try:
        resultado = gemini_util.parsear_json_resposta(texto)
    except json.JSONDecodeError as exc:
        raise ErroExtracaoGemini(f"JSON inválido do Gemini: {texto[:500]}") from exc

    pagina = resultado.get("pagina")
    return int(pagina) if isinstance(pagina, (int, float)) else None
