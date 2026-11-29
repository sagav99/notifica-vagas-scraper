"""Extração de cargo/salário/vagas de texto/HTML de publicação de
concurso público — usado pela fonte Instar (campo `descricao` do JSON de
dados abertos), onde o formato varia demais entre município pra um
parser HTML genérico e confiável (diferente de dom_amm_mg/IMESO, que têm
tabela com cabeçalho fixo). Mesmo padrão de uso do Gemini como camada de
extração sobre conteúdo não estruturado já usado em gemini_pdf.py pra
PDF — aqui é texto/HTML direto, sem PDF envolvido.

Cobre também o caso de o item não ser vaga de verdade (ex: eleição de
conselho tutelar, resultado de concurso antigo) — o prompt instrui o
Gemini a devolver `vagas: []` nesse caso, igual gemini_pdf.py já faz
pra PDF sem cargo/vaga real.
"""

from __future__ import annotations

import json
import os

from . import gemini_util, log_chamadas, quota_gemini

MODELO_PADRAO = quota_gemini.MODELO_PADRAO
URL_API = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"


PROMPT_TEMPLATE = """Você está lendo o texto de uma publicação de prefeitura brasileira, que \
pode ou não ser sobre um processo seletivo/concurso público para preenchimento de \
vaga (pode ser, por exemplo, eleição de conselho, resultado de concurso antigo, ou \
outro assunto administrativo sem vaga nenhuma — nesses casos devolva "vagas": []).

Título: {titulo}

Texto (HTML ou texto corrido, pode ter tabela):
{texto}

Extraia um objeto JSON com:
- numero_edital (string, ex: "01/2026", ou null)
- orgao (nome do órgão/secretaria responsável, string ou null)
- data_publicacao (data "AAAA-MM-DD" de publicação/abertura, ou null)
- inscricoes_inicio (data "AAAA-MM-DD" de início das inscrições, ou null)
- inscricoes_fim (data "AAAA-MM-DD" de fim das inscrições, ou null)
- taxa_inscricao (number, valor numérico em reais da taxa de inscrição, \
sem "R$", ou null se não informada/houver isenção total sem valor base — \
a taxa depende do nível de escolaridade do cargo: para vaga de MÉDICO use \
SEMPRE a do nível superior, nunca a mais comum nem a do nível fundamental/médio; \
se o texto não trouxer a do nível superior, devolva null; não invente um número)
- data_prova (data "AAAA-MM-DD" da prova objetiva/escrita principal, ou \
null se não informada ou "a definir")
- data_pagamento_taxa (data "AAAA-MM-DD" do último dia para pagar a taxa de
  inscrição — vencimento do boleto/Pix, que muitas vezes é depois do fim das
  inscrições — ou null se o documento não informar essa data de forma
  explícita; não deduza a partir do fim das inscrições)
- data_resultado (data "AAAA-MM-DD" prevista para divulgação do resultado
  (final ou da prova objetiva, a mais relevante), ou null se não informada ou
  "a definir"; não invente)
- tipo_oportunidade (classifique o processo como um destes valores fixos, \
baseado no que o texto diz sobre o vínculo — use null só se genuinamente não \
der pra determinar):
  - "concurso_efetivo": concurso público pra cargo efetivo/estatutário
  - "processo_seletivo_temporario": processo seletivo simplificado (PSS) pra \
contrato temporário
  - "credenciamento": credenciamento de prestador de serviço, sem vínculo \
empregatício
  - "contratacao_emergencial": contratação emergencial/urgente
  - "selecao_plantao": seleção específica pra plantonista/escala de plantão \
(só use esta se TODAS as vagas forem de plantão — se for um processo normal \
com só ALGUMAS vagas de plantão, use "concurso_efetivo"/"processo_seletivo_\
temporario" conforme o caso e marque salario_tipo="plantao" nas vagas \
específicas)
- banca_organizadora (string com o nome da banca/instituto que organiza o \
processo, ex: "Instar" — ou a string literal "própria" se o texto deixar claro \
que é a própria prefeitura/órgão conduzindo, sem banca terceirizada; null se \
não der pra determinar)
- tem_prova (true se exige prova objetiva/escrita como etapa da seleção, false \
se a seleção é só por análise de currículo/títulos sem prova, null se não der \
pra determinar)
- exige_curriculo (true se exige envio/análise de currículo ou títulos como \
etapa da seleção — mesmo que também tenha prova — false se não menciona essa \
etapa, null se não der pra determinar)
- vagas: lista de vagas REAIS de preenchimento de cargo (vazia se o texto não for \
sobre isso), cada uma com:
  - cargo (string — UM cargo por item da lista; se o texto listar mais de \
um cargo/especialidade junto, ex: "Enfermeiro, Médico Anestesiologista", crie \
um item separado na lista pra cada cargo, nunca concatene vários num único \
campo `cargo`)
  - vagas_qtd (int ou null)
  - salario (number, o valor numérico em reais, sem "R$", ou null — se a \
remuneração for por hora/unidade que não converte num valor fixo, deixe null, \
não invente)
  - salario_tipo ("mensal" se `salario` for remuneração fixa mensal, "plantao" \
se `salario` for valor por plantão/turno/escala, ou null se `salario` for null \
ou não der pra determinar qual dos dois é)
  - requisitos (string curta ou null)
  - carga_horaria (string ou null)
Responda APENAS com o objeto JSON, sem markdown, sem texto adicional."""


PROMPT_CONFERENCIA_TEMPLATE = """Você é uma segunda camada de conferência sobre vagas de concurso
público brasileiro já extraídas por uma leitura automática anterior do MESMO texto abaixo. Seu
trabalho não é extrair do zero — é caçar especificamente o que ficou faltando ou pode estar errado.

Texto (HTML ou texto corrido, pode ter tabela):
{texto}

Vagas já registradas deste texto, cada uma com os dados já conhecidos (JSON):
{vagas_atuais}

Para CADA vaga da lista acima, releia o texto inteiro (não só o trecho onde o cargo aparece —
salário/taxa/prazo às vezes ficam em outro parágrafo/tabela) procurando:
1. Qualquer campo `null`/vazio no JSON: salario, salario_tipo, vagas_qtd, requisitos,
   carga_horaria, numero_edital, data_publicacao, inscricoes_inicio, inscricoes_fim, data_prova,
   taxa_inscricao, banca_organizadora, tem_prova, exige_curriculo.
2. Inconsistência entre o que já está registrado e o que o texto realmente diz (cargo com nome
   diferente do esperado, salário que parece ser de outro cargo, prazo já vencido marcado como
   aberto).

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
  campo genuinamente não consta no texto (ex: taxa de inscrição com isenção total), isso NÃO é
  problema — só deixe esse campo fora de `campos_encontrados`.
- Se o texto não corresponde a alguma vaga da lista (cargo errado, virou página de erro/bloqueio
  em vez do conteúdo real), marque o `problema` dessa vaga especificamente — as outras da mesma
  lista podem estar OK.
Responda só o JSON, sem markdown, sem texto adicional."""


class ErroExtracaoGemini(Exception):
    pass


def extrair_vagas_de_texto(
    titulo: str, texto: str, *, api_key: str | None = None, modelo: str | None = None
) -> dict:
    """Retorna {"numero_edital", "orgao", "data_publicacao",
    "inscricoes_inicio", "inscricoes_fim", "taxa_inscricao", "data_prova",
    "data_pagamento_taxa", "data_resultado",
    "tipo_oportunidade", "banca_organizadora", "tem_prova",
    "exige_curriculo", "vagas": [{"cargo", "vagas_qtd", "salario",
    "salario_tipo", "requisitos", "carga_horaria"}, ...]} — ver
    PROMPT_TEMPLATE.

    `modelo=None` (padrão) resolve dinamicamente via `quota_gemini`: ver
    docstring de `gemini_pdf.extrair_vagas_de_pdf`."""
    chave = api_key or os.environ.get("GEMINI_API_KEY")
    if not chave:
        raise ErroExtracaoGemini("GEMINI_API_KEY não definida.")
    modelo = modelo or quota_gemini.proximo_modelo()

    body = {
        "contents": [{"parts": [{"text": PROMPT_TEMPLATE.format(titulo=titulo, texto=texto)}]}],
        "generationConfig": {"temperature": 0},
    }

    resposta = gemini_util.chamar_api(
        URL_API.format(modelo=modelo),
        body,
        chave=chave,
        modelo=modelo,
        timeout=60,
        tokens_estimados=max(gemini_util.ESTIMATIVA_TOKENS_TEXTO, len(texto) // 4),
    )
    resposta.raise_for_status()
    dados = resposta.json()

    try:
        texto_resposta = dados["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError) as exc:
        raise ErroExtracaoGemini(f"Resposta inesperada do Gemini: {dados}") from exc

    try:
        extraido = gemini_util.parsear_json_resposta(texto_resposta)
    except json.JSONDecodeError as exc:
        raise ErroExtracaoGemini(f"JSON inválido do Gemini: {texto_resposta[:500]}") from exc
    log_chamadas.registrar_campos_uteis(extraido)
    return extraido


def conferir_vagas_de_texto(
    texto: str, vagas_atuais: list[dict], *, api_key: str | None = None, modelo: str | None = None
) -> dict:
    """Equivalente de `gemini_pdf.conferir_vagas_de_pdf` pra fonte sem
    PDF (texto/HTML já extraído) — 2ª rodada de conferência, 1 chamada
    por documento cobrindo todas as vagas dele que precisam de
    conferência. Ver `PROMPT_CONFERENCIA_TEMPLATE`."""
    chave = api_key or os.environ.get("GEMINI_API_KEY")
    if not chave:
        raise ErroExtracaoGemini("GEMINI_API_KEY não definida.")
    modelo = modelo or quota_gemini.proximo_modelo()

    prompt = PROMPT_CONFERENCIA_TEMPLATE.format(
        texto=texto, vagas_atuais=json.dumps(vagas_atuais, ensure_ascii=False)
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0},
    }

    resposta = gemini_util.chamar_api(
        URL_API.format(modelo=modelo),
        body,
        chave=chave,
        modelo=modelo,
        timeout=60,
        tokens_estimados=max(gemini_util.ESTIMATIVA_TOKENS_TEXTO, len(prompt) // 4),
    )
    resposta.raise_for_status()
    dados = resposta.json()

    try:
        texto_resposta = dados["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError) as exc:
        raise ErroExtracaoGemini(f"Resposta inesperada do Gemini: {dados}") from exc

    try:
        return gemini_util.parsear_json_resposta(texto_resposta)
    except json.JSONDecodeError as exc:
        raise ErroExtracaoGemini(f"JSON inválido do Gemini: {texto_resposta[:500]}") from exc
