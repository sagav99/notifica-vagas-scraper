"""Classifica se `vagas.cargo` é médico — porta em Python da mesma lógica
de `lib/admin/classificarSaude.ts` (repo principal, função
`categorizarCargoSaude`, categoria `"medico"`). Mudar um lado sem o outro
faz o pipeline (aqui) e o site (lá) divergirem sobre o que é vaga de
médico — manter as duas listas de raízes sincronizadas manualmente.

Usado por `scripts/revisar_vagas.py` (2026-09-12, rebrand Med Vagas,
escopo virou só médico) como filtro determinístico ANTES de gastar
chamada de Gemini: cargo que não é médico vira rejeitada sem custo de
API, mesma filosofia de "não confiar no modelo caro pra decisão que dá
pra resolver com Python determinístico" já usada nesse arquivo pra data.
"""

from __future__ import annotations

import re
import unicodedata

# Mesma rede de segurança de ESPECIALIDADES_MEDICAS_SEM_PREFIXO em
# classificarSaude.ts — cargo que descreve a especialidade sem repetir a
# palavra "médico". Termos ambíguos (plantonista, intensivista) ficam de
# fora de propósito.
_ESPECIALIDADES_SEM_PREFIXO = [
    "cardiolog", "pediatr", "psiquiatr", "ginecolog", "ortoped", "anestesiolog",
    "dermatolog", "oftalmolog", "urolog", "endocrinolog", "hematolog", "oncolog",
    "otorrino", "pneumolog", "reumatolog", "geriatr", "infectolog", "mastolog",
    "angiolog", "gastroenterolog", "nefrolog", "clinica medica", "cirurgia geral",
    "cirurgia vascular", "cirurgiao geral", "medicina intensiva", "medicina de familia",
    "medicina do trabalho", "medicina de emergencia",
    # espelho do lado TS (2026-10-30)
    "cirurgiao vascular", "neurocirurg", "medicina hospitalar", "arritmolog", "cirurgia plastica",
    "cirurgiao plastico", "cirurgia refrativa", "ceratocone", "radiologia e diagnostico por imagem",
    "hebiatr", "medicina da adolescencia",
]

# Profissão de saúde não-médica cujo nome colide por substring com uma
# raiz de `_ESPECIALIDADES_SEM_PREFIXO` (achado real: "Fisioterapeuta
# Geriátrico" virava "médico" por engano — "geriatrico" contém a raiz
# "geriatr"). Presença de um destes bloqueia o match por especialidade,
# a não ser que o cargo também tenha a palavra "médico"/"médica" de
# verdade (ex: cargo composto real, prioriza o prefixo explícito).
_PROFISSOES_NAO_MEDICAS_QUE_COLIDEM_COM_ESPECIALIDADE = [
    "fisioterapeut", "odonto", "dentist", "enfermag", "enfermeir",
]


def _normalizar(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFD", texto)
    sem_acento = "".join(c for c in sem_acento if unicodedata.category(c) != "Mn")
    return sem_acento.strip().lower()


def eh_cargo_medico(cargo: str | None) -> bool:
    """Mesma regra de `categorizarCargoSaude` == "medico": exige a
    palavra completa "médico"/"médica" (prefixo `medic`) ou uma
    especialidade da lista acima, e exclui "médico veterinário"/"medicina
    veterinária" (categoria própria, fora do escopo do produto). Evita os
    2 falsos positivos reais já encontrados no lado TS: "Estagiário -
    Medicina" e "Biomedicina" não viram médico só por conterem o radical
    "medic". Também evita "Fisioterapeuta Geriátrico" virar médico só
    porque "geriatrico" contém a raiz de especialidade "geriatr" — ver
    `_PROFISSOES_NAO_MEDICAS_QUE_COLIDEM_COM_ESPECIALIDADE`."""
    if not cargo:
        return False
    normalizado = _normalizar(cargo)
    palavras = normalizado.split()

    eh_veterinario = "veterinari" in normalizado
    if eh_veterinario:
        return False

    # Docência (achado de 12/12: 110 vagas "Professor: <especialidade>" da USCS entravam como médico): se a PRIMEIRA palavra do cargo é de docência,
    # não é vaga assistencial. "Médico Professor"/"Médico Preceptor" (médico na frente) seguem como médico. Espelha `categorizarCargoSaude` (TS).
    primeira = next((p for p in palavras if re.search(r"[a-z]", p)), None)
    if primeira and re.fullmatch(r"(professor(a|es|as)?|docente(s)?|docencia|magisterio|instrutor(a|es|as)?|preceptor(a|es|as)?|tutor(a|es|as)?|monitor(a|es|as)?|orientador(a|es|as)?|catedratic[oa]s?)",
                                 re.sub(r"[^a-z]", "", primeira)):
        return False

    tem_prefixo_medico = any(p.startswith("medico") or p.startswith("medica") for p in palavras)
    if tem_prefixo_medico:
        # Função de apoio na 1ª palavra ("Técnico Auxiliar de Regulação Médica", "Secretária Médica"): "médica" é adjetivo.
        return not re.match(r"(tecnic[oa]s?|auxiliar(es)?|atendente|secretari[oa]|recepcionista|agente|motorista|servente|tecnolog[oa]|escriturari[oa]|operador(a)?)$", palavras[0])

    eh_profissao_nao_medica_colidente = any(
        raiz in normalizado for raiz in _PROFISSOES_NAO_MEDICAS_QUE_COLIDEM_COM_ESPECIALIDADE
    )
    if eh_profissao_nao_medica_colidente:
        return False

    return any(raiz in normalizado for raiz in _ESPECIALIDADES_SEM_PREFIXO)


_APOIO_NA_PRIMEIRA_PALAVRA = ("tecnic", "auxiliar", "assistente", "tecnolog", "atendente")


def eh_medico_para_coleta(cargo: str | None) -> bool:
    """`eh_cargo_medico` + corte dos cargos de apoio que só casam por uma raiz de especialidade ("Técnico em Imobilização
    Ortopédica", "Auxiliar de Radiologia"): os coletores de banca em lote (ProSeleta, ACT) usam esta para não gravar
    a lista inteira de cargos de nível técnico de um edital grande. Não altera `eh_cargo_medico` (espelhada no lado TS)."""
    if not eh_cargo_medico(cargo):
        return False
    primeira = _normalizar(cargo or "").split(" ")[0]
    return not primeira.startswith(_APOIO_NA_PRIMEIRA_PALAVRA)
