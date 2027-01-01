"""Revisão administrativa automática via Gemini — decide aprovar/rejeitar
uma vaga, 1 chamada por vaga, sem humano no loop (decisão do usuário,
2026-09-01 — cancelou o fluxo anterior de aprovar/rejeitar manual no
painel /admin do repo principal). Ver
docs/revisao_automatica_gemini.md no repo principal para o desenho
completo e como auditar uma decisão.

Limitação aceita nesta v1: nenhuma fonte grava `texto_extraido` hoje (ver
scripts/rodar*.py, sempre `None`) — o Gemini avalia só os campos
estruturados já extraídos (cargo/salário/edital/datas/município/resumo),
não lê o documento original de novo. Reavaliar se aprovação/rejeição
errada virar problema real na prática.

Em caso de qualquer erro ou resposta ambígua do Gemini, a decisão cai
para "rejeitada" (decisão explícita do usuário: nunca aprovar no escuro)
— mas só depois de tentar de novo em falha transitória (erro 5xx,
timeout, erro de conexão): rodando o backfill das 40 vagas reais em
produção (2026-09-01), 11 delas foram rejeitadas só por causa de
instabilidade momentânea da API (503 Service Unavailable, timeout), não
por problema real no dado — sem retry isso vira falso negativo (vaga boa
descartada por sorte de timing, não por conteúdo). Erro 4xx (chave
inválida, request malformado) não tenta de novo, não adianta.

Segundo achado do mesmo backfill: as 8 vagas da FGV (São José dos
Campos/SP) foram rejeitadas por um bug real de extração (`data_publicacao`
sempre `null`, corrigido em `gemini_pdf.py`/`rodar_fgv.py`), mas depois de
corrigir o dado o Gemini rejeitou de novo — dessa vez porque
`data_publicacao` (a retificação) é posterior ao início das inscrições
(do edital original), um padrão normal em edital retificado que o prompt
não explicava. PROMPT_TEMPLATE agora orienta explicitamente que isso não
é inconsistência sozinha.

Terceiro achado, mesmas 8 vagas (2026-09-01): mesmo com os 2 fixes acima,
o Gemini rejeitou de novo — dessa vez errando aritmética de data de
verdade (afirmou que 28/01/2026 é posterior a 03/02/2026, o que é falso).
Não dá pra confiar no modelo barato pra comparar datas. Corrigido
movendo a comparação cronológica entre `inscricoes_inicio`/
`inscricoes_fim` pra Python determinístico
(`scripts/revisar_vagas.py:checar_cronologia_inscricoes`), calculado
antes da chamada e injetado no payload como
`checagem_cronologica_pre_computada` — PROMPT_TEMPLATE instrui o Gemini
a usar esse resultado já pronto, nunca recalcular a comparação sozinho.

Quarto achado, analisando as 217 vagas rejeitadas em produção no mesmo
dia (quase todas da fonte Instar): a maioria caía só por `orgao` nulo ou
datas de inscrição ausentes — nenhum dos dois é sinal real de vaga falsa
quando `status` já é "aberta" (a plataforma é agregador que aponta pra
fonte oficial, não precisa ter o cronograma completo pra ser útil).
PROMPT_TEMPLATE agora trata isso como padrão aceitável, não motivo de
rejeição isolado; `orgao` nulo também ganhou fallback determinístico em
`rodar_instar.py` (nome da prefeitura do município, já conhecido).

Quinto achado, rodando o backfill de 209 vagas Instar contra produção com
os 4 fixes acima (2026-09-01): ~74% das primeiras dezenas processadas
ainda foram rejeitadas — motivo real dessa vez: o Gemini julgava o ano do
edital/vaga (2026) como "data futura implausível", porque seu corte de
treinamento é anterior à data real de hoje. Rejeitava vaga genuína só por
isso. Corrigido informando a data de hoje explicitamente no prompt
(`{data_referencia}`/`{ano_referencia}`, calculados em `decidir_revisao`
via `datetime.date.today()`), com instrução explícita pra não usar a
própria noção de "atual" do modelo.

Sexto achado (2026-09-10, achado pelo usuário conferindo o PDF real de
Embu das Artes/SP — INEPAM): vaga real de Médico Nefrologista/Médico do
Trabalho, extraída corretamente do PDF com `salario=125.20` e
`salario_tipo="plantao"` (valor por hora-plantão, não mensal — visível
no próprio PDF), foi rejeitada com motivo "salário implausível para
médico". Causa raiz: `salario_tipo` nunca ia pro payload de revisão
(`montar_dados_para_revisao`/`db.listar_vagas_pendentes` simplesmente
não selecionavam essa coluna), então o Gemini via só `salario=125.20`
sem contexto de unidade e julgava como se fosse salário mensal. Mesmas
~10 vagas médicas de Embu das Artes só ficaram visíveis porque o Vigia
(cross-check via Serper) capturou o mesmo edital por outro caminho e
aprovou — sem essa rede de segurança, teriam ficado 100% invisíveis
mesmo sendo dado real e fácil de conferir no PDF. Corrigido: `salario_tipo`
agora vai pro payload e o prompt explica que "plantao" é valor por
hora/plantão, não mensal.

Sétimo achado (2026-09-18, achado pelo usuário conferindo manualmente o
edital da Santa Casa de BH, 16 vagas): título/cargo com "fellowship" foi
aprovado pelo Gemini como concurso médico normal — mas é processo
seletivo de FORMAÇÃO (residência médica/fellowship/especialização), não
vaga de emprego, fora do objetivo do produto mesmo sendo cargo "médico"
de verdade e mesmo com dado bem extraído. PROMPT_TEMPLATE agora instrui
rejeição explícita quando o título/cargo/resumo indica residência
médica, fellowship ou programa de especialização/aperfeiçoamento restrito
a médico já formado que busca treinamento (não emprego efetivo) — distinto
de pós-graduação genérica de outra área, que não é o padrão em questão.

Terceira decisão possível, "incompleta" (decisão do usuário, 2026-09-01,
migration 012 do repo principal): vaga real (cargo/orgao identificam a
oportunidade) mas com incerteza genuína que merece revisão humana antes
de publicar — distinta de "rejeitada" (dado claramente ruim/inconsistente)
e de "aprovada" (dado bom o suficiente). Mesma visibilidade que
"rejeitada" hoje (RLS pública só libera `aprovada`), fica só numa fila
separada no painel /admin pra auditoria. Critério é deliberadamente
estreito no prompt — não é pra virar rota de escape mais suave que
"rejeitada" nos casos de erro claro.
"""

from __future__ import annotations

import json
import os
import time
from datetime import date

import requests

from . import gemini_util, quota_gemini
from .quota_gemini import CotaGeminiEsgotadaError

MODELO_PADRAO = quota_gemini.MODELO_PADRAO
URL_API = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
TENTATIVAS_MAX = 3
BACKOFF_INICIAL_S = 5.0

#: payload de revisão é pequeno (campos já extraídos, sem PDF) — bem
#: menor que gemini_pdf/gemini_texto, ver gemini_util.ESTIMATIVA_TOKENS_*.
ESTIMATIVA_TOKENS_REVISAO = 800


def _chamar_gemini(body: dict, *, chave: str, modelo: str) -> dict:
    """Chama a API do Gemini com retry em falha transitória (5xx, timeout,
    erro de conexão) — até TENTATIVAS_MAX vezes, com backoff crescente
    (BACKOFF_INICIAL_S * tentativa). Erro 4xx (chave inválida, request
    malformado) não tenta de novo — não adianta, o request não vai mudar.
    Levanta a última exceção se todas as tentativas falharem."""
    ultimo_erro: Exception | None = None
    for tentativa in range(TENTATIVAS_MAX):
        if tentativa > 0:
            time.sleep(BACKOFF_INICIAL_S * tentativa)
        try:
            resposta = gemini_util.chamar_api(
                URL_API.format(modelo=modelo),
                body,
                chave=chave,
                modelo=modelo,
                timeout=60,
                tokens_estimados=ESTIMATIVA_TOKENS_REVISAO,
            )
            resposta.raise_for_status()
            return resposta.json()
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            ultimo_erro = exc
        except requests.exceptions.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status is None or status < 500:
                raise
            ultimo_erro = exc
    assert ultimo_erro is not None
    raise ultimo_erro


PROMPT_TEMPLATE = """Você audita dados extraídos automaticamente sobre uma vaga de concurso \
público brasileiro, antes dela ficar visível para o usuário final de um site de \
notificação de vagas.

A data de hoje é {data_referencia}. Use isso como a data real de "agora" — o \
seu conhecimento de treinamento tem um corte anterior a essa data, então NÃO \
julgue um ano como "futuro implausível" ou "temporalmente inconsistente" só \
por ele ser posterior ao que você lembra como data atual. Ano de edital, \
publicação ou inscrição igual ou posterior a {ano_referencia} é normal e \
esperado — não é sinal de erro de extração.

Você NÃO tem acesso ao documento original — avalie só a qualidade e \
consistência interna dos dados abaixo: campos essenciais vazios (cargo \
ausente ou genérico demais, tipo "vaga" sem nome real de cargo), valores \
implausíveis (salário absurdo para cargo público, inscrição terminando \
antes de começar), ou cargo sem nenhuma relação plausível com concurso \
público (indício de erro de extração). Não afirme ter consultado a fonte \
original — você não tem esse acesso.

Cinco padrões legítimos e comuns em fonte oficial brasileira que NÃO são \
inconsistência, não rejeite só por causa deles: (1) `data_publicacao` \
posterior ao início das inscrições — é normal quando o documento é uma \
retificação publicada depois que as inscrições já abriram (corrige um \
detalhe do edital original, não reabre nem invalida o prazo já em curso); \
(2) `salario` nulo quando a remuneração é por hora/aula ou outra unidade \
que não converte num valor mensal fixo sem informação adicional — nulo \
aqui é a extração correta, não uma falha; (3) `salario_tipo` = "plantao" \
significa que `salario` é uma remuneração POR PLANTÃO/HORA, não mensal — \
bug real encontrado em produção (2026-09-10): vaga real de Médico \
Nefrologista/Médico do Trabalho com `salario=125.20` e \
`salario_tipo="plantao"` foi rejeitada por "salário implausível para \
médico", mas R$125,20 é um valor de plantão médico perfeitamente normal \
(compare com uma faixa ampla de R$40 a R$400+ por hora/plantão conforme \
especialidade e região, não com salário mensal); quando `salario_tipo` \
for "plantao", NUNCA julgue o valor pela régua de um salário mensal — \
avalie plausibilidade como valor de hora/plantão; (4) `inscricoes_inicio`, \
`inscricoes_fim` e/ou `numero_edital` nulos quando `status` já é \
"aberta" — mesmo os três ao mesmo tempo NÃO são motivo de rejeição \
sozinhos: `município` + `cargo` + `orgao` já identificam a oportunidade \
sem precisar desses campos, a plataforma é um agregador que aponta pra \
fonte oficial (o usuário sempre vê o link e confirma os detalhes lá, \
isso já fica explícito na tela), e o resumo publicado pela prefeitura \
às vezes não inclui o cronograma completo. Só rejeite por dado \
incompleto se `cargo` OU `orgao` também estiverem ausentes/vagos demais \
pra identificar a oportunidade — não pela ausência de edital/datas \
isolada; (5) `texto_extraido` nulo/ausente dentro de `evidencias` — \
nenhuma fonte grava o texto original bruto hoje (limitação conhecida do \
sistema inteiro, não é peculiaridade desta vaga específica), avalie só \
os campos estruturados como já instruído acima, isso não é sinal de \
vaga inexistente nem de baixa qualidade de dado.

Rejeite de verdade quando: `cargo` E `orgao` ausentes ou genéricos demais \
pra identificar a vaga (ex: cargo "vaga"/"diversos" sem órgão nenhum), \
valor implausível pro contexto (salário público absurdamente alto/baixo), \
qualquer sinal concreto de erro de extração (cargo sem relação \
nenhuma com concurso público, texto claramente cortado no meio de uma \
frase relevante), OU o processo é de RESIDÊNCIA MÉDICA/FELLOWSHIP/programa \
de especialização — título, cargo ou resumo mencionando "residência \
médica", "fellowship", "programa de residência", "R1"/"R2"/"R3" \
(nomenclatura de ano de residência) ou "especialização"/"aperfeiçoamento" \
voltado a médico já formado que busca TREINAMENTO, não uma vaga de \
emprego efetivo (achado real: edital da Santa Casa de BH aprovado por \
engano como concurso médico normal, era "fellowship" — 2026-09-18); é \
fora do objetivo do produto mesmo sendo cargo "médico" de verdade e \
mesmo com o resto do dado bem extraído. Só rejeite por residência médica/ \
fellowship/programa de especialização se o PRÓPRIO `cargo`, `orgao` ou \
`resumo` DESTA vaga mencionar isso explicitamente — nunca por associação \
com outra vaga do mesmo edital, outro edital que você lembre de ter \
avaliado, ou por "soar parecido" com um caso desse tipo. Especialidade \
médica comum em concurso normal (ex: "Medicina de Emergência", "Clínico \
Geral", "Cardiologista") não é indício de residência/fellowship por si só \
(achado real, 2026-09-19: "Médico - Medicina de Emergência" foi rejeitada \
citando "Residência Médica" por engano — motivo de um caso completamente \
diferente que vazou pra esta vaga; Medicina de Emergência é especialidade \
normal na rede pública, não residência). EXIGIR residência médica, RQE ou título de especialista COMO REQUISITO \
de um cargo remunerado NÃO é programa de residência: "Médico Especialista \
em Cardiologia" num processo seletivo com salário e contratação (CLT, \
estatutário, temporário) cujo requisito é "residência médica em \
Cardiologia" é vaga de emprego válida, mesmo exigindo residência (decisão \
do usuário; achado real, 2026-12-10: 9 vagas de especialista da Secretaria \
de Estado da Saúde de SC, R$ 10.581, rejeitadas por engano como \
"exige Residência Médica"). Só rejeite por residência quando a PRÓPRIA \
vaga FOR o programa de treinamento (bolsa, R1/R2/R3, "programa de \
residência médica" como curso, ensino em serviço). Não confunda com pós-graduação \
genérica de outra área nem com cargo efetivo que simplesmente exige \
alguma especialização como pré-requisito (isso continua vaga de emprego \
normal, não rejeite só por a palavra "especialização" aparecer). Contratação \
temporária (seleção pública simplificada, PSS, "prazo determinado", "necessidade \
temporária de excepcional interesse público") é vaga válida e NUNCA é motivo de \
rejeição (achado real, 2027-01-01: Bonito/PE, médico da atenção primária). Ausência \
isolada de campo opcional (datas de inscrição, número de edital, \
texto_extraido) enquanto `cargo` e `orgao` identificam a vaga não é, \
sozinha, motivo de rejeição.

Existe uma terceira decisão, "incompleta", pra quando `cargo` e `orgao` \
identificam a vaga (não é um erro de extração, não é pra rejeitar) mas \
tem alguma incerteza real que vale a pena um humano conferir antes de \
publicar — diferente dos padrões (1)-(5) acima, que JÁ são aceitáveis \
sozinhos e devem ser aprovados normalmente. Exemplos legítimos de \
"incompleta": cargo real mas genérico demais pra ser útil sem mais \
contexto (ex: "Estagiário" ou "Professor" sem área/nível, quando o \
resto do texto não esclarece); valor de salário presente mas \
destoante o bastante do resto do cargo pra gerar dúvida sem ser \
claramente implausível (não chega a ser "rejeite de verdade" acima, mas \
não é uma leitura confiante). Não use "incompleta" como forma mais \
suave de rejeitar o que já vira aprovada pelos padrões (1)-(5), nem como \
substituto de "rejeitada" nos casos claros de erro — é uma categoria \
estreita pra dúvida real, não uma saída fácil.

IMPORTANTE sobre `checagem_cronologica_pre_computada`: é um resultado já \
calculado em código (Python), não uma opinião — trata da ordem entre \
início e fim das inscrições. NÃO recalcule essa comparação de datas por \
conta própria nem a conteste: use exatamente o que esse campo diz. Só \
trate como inconsistência de datas se ele disser "INVÁLIDO" — se disser \
"Válido" ou "Sem data", a ordem cronológica das inscrições NÃO é motivo \
de rejeição.

{bloco_contexto_irmas}Se a seção "Contexto de vagas irmãs do mesmo edital" acima estiver \
presente, ela descreve como outras vagas do MESMO documento (mesma \
fonte, município e número de edital) já foram decididas — é sinal \
forte, não ordem cega: se o padrão de dado da vaga atual é equivalente \
ao das vagas já aprovadas (mesmo tipo de campo ausente, mesma faixa de \
salário, mesmo padrão de resumo), siga o consenso das irmãs em vez de \
tratar isso como inconsistência isolada. Só continue divergindo do \
consenso se a vaga atual tiver um problema REAL e específico que as \
outras não têm (cargo genuinamente diferente, dado concretamente \
quebrado). O contexto de irmãs acima é só CONTAGEM estatística (quantas \
foram aprovadas/rejeitadas) — nunca contém o motivo textual de nenhuma \
vaga irmã. O `motivo` que você escrever pra ESTA vaga tem que descrever \
um problema (ou a ausência dele) específico dela mesma, nunca uma frase \
copiada ou parafraseada de outro caso — nem de uma vaga irmã, nem de \
qualquer outro edital que você lembre de ter avaliado antes.

Dados extraídos:
{dados_json}

Responda APENAS com um objeto JSON, sem markdown, sem texto adicional:
{{"decisao": "aprovada", "rejeitada" ou "incompleta", "motivo": "uma \
frase curta em português explicando a decisão"}}.

Se tiver qualquer dúvida real sobre a qualidade dos dados que não se \
encaixe no critério estreito de "incompleta" acima, responda \
"rejeitada" — nunca aprove no escuro."""


class ErroRevisaoGemini(Exception):
    pass




def _montar_bloco_contexto_irmas(contexto_irmas: str | None) -> str:
    if not contexto_irmas:
        return ""
    return f"\nContexto de vagas irmãs do mesmo edital:\n{contexto_irmas}\n"


def decidir_revisao(
    dados: dict, *, api_key: str | None = None, modelo: str | None = None, contexto_irmas: str | None = None
) -> dict:
    """dados: campos estruturados da vaga (ver
    scripts/revisar_vagas.py:montar_dados_para_revisao).

    Retorna {"decisao": "aprovada"|"rejeitada"|"incompleta"|"pendente", "motivo": str}.
    "pendente" = falha técnica (rede, 5xx, resposta ambígua/inválida, chave
    ausente): sem decisão real do Gemini a vaga nem é aprovada nem rejeitada,
    segue pendente (decisão do usuário, 2026-10-14; antes virava "rejeitada",
    o que perdeu vaga real quando a cota acabou). Cota esgotada (429 ou teto
    local) levanta `CotaGeminiEsgotadaError` pra quem chama parar o lote.

    `modelo=None` (padrão) resolve dinamicamente via `quota_gemini`: ver
    docstring de `gemini_pdf.extrair_vagas_de_pdf`.

    `contexto_irmas`: texto opcional descrevendo o consenso de outras
    vagas do MESMO edital (mesma fonte+município+número), usado só pela
    2ª passada de `scripts/verificar_consistencia_revisao.py` (achado da
    auditoria de revisão, 2026-09-11: 1 chamada por vaga, sem esse
    contexto, produz decisão diferente pra dado de entrada idêntico). A
    1ª passada normal (`scripts/revisar_vagas.py`) nunca passa isso —
    fica vazio, prompt igual a antes.
    """
    chave = api_key or os.environ.get("GEMINI_API_KEY")
    if not chave:
        return _sem_decisao("GEMINI_API_KEY não configurada.")
    modelo = modelo or quota_gemini.proximo_modelo()
    hoje = date.today()

    body = {
        "contents": [
            {
                "parts": [
                    {
                        "text": PROMPT_TEMPLATE.format(
                            data_referencia=hoje.isoformat(),
                            ano_referencia=hoje.year,
                            bloco_contexto_irmas=_montar_bloco_contexto_irmas(contexto_irmas),
                            dados_json=json.dumps(dados, ensure_ascii=False, default=str),
                        )
                    }
                ]
            }
        ],
        "generationConfig": {"temperature": 0},
    }

    try:
        corpo = _chamar_gemini(body, chave=chave, modelo=modelo)
        texto = corpo["candidates"][0]["content"]["parts"][0]["text"]
        resultado = gemini_util.parsear_json_resposta(texto)
    except CotaGeminiEsgotadaError:
        # Teto local de folga (`quota_gemini.garantir_folga_diaria`) e 429 já
        # convertido: a cota acabou, não a vaga. Tem que chegar em quem chama
        # (que para o lote). Achado em produção, 2026-10-08: sem este `except`,
        # o `except Exception` abaixo engolia o teto e rejeitava 19 vagas
        # abertas (15 delas de São Joaquim da Barra) por falta de cota.
        raise
    except requests.exceptions.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 429:
            # Cota esgotada não é "erro nesta vaga" — é "toda chamada
            # seguinte vai falhar igual". Propaga em vez de rejeitar, pra
            # quem chama parar o lote (ver CotaGeminiEsgotadaError).
            raise CotaGeminiEsgotadaError(str(exc)) from exc
        return _sem_decisao(f"Erro ao consultar o Gemini: {exc}")
    except Exception as exc:
        # Captura ampla e intencional pro resto dos casos (rede, formato de
        # resposta, JSON inválido): nunca uma exceção que aborta o lote
        # inteiro de revisão. Mas também nunca uma rejeição: sem decisão real
        # do Gemini a vaga fica pendente e é revisada na próxima execução.
        return _sem_decisao(f"Erro ao consultar o Gemini: {exc}")

    decisao = resultado.get("decisao")
    motivo = resultado.get("motivo") or "Sem motivo informado pelo Gemini."
    if decisao not in ("aprovada", "rejeitada", "incompleta"):
        return _sem_decisao(f"Resposta do Gemini fora do formato esperado: {resultado!r}")

    return {"decisao": decisao, "motivo": motivo}


def _sem_decisao(detalhe: str) -> dict:
    """Falha técnica (rede, 5xx, 4xx, JSON/formato inválido, chave ausente): NÃO é
    decisão sobre a vaga. Decisão do usuário (2026-10-14): vaga só é rejeitada por
    decisão real do Gemini; sem ela fica `pendente` (quem chama não grava nada e
    tenta de novo na próxima execução). O prefixo "[revisão automática]" é usado
    por `verificar_consistencia_revisao.py` para reconhecer falha técnica."""
    return {"decisao": "pendente", "motivo": f"[revisão automática] {detalhe}"}
