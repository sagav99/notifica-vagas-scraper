"""FHEMIG (Fundação Hospitalar do Estado de MG): Processos Seletivos Simplificados publicados como regulamento em PDF.

Sem Gemini: o regulamento traz tabela de cargos ("MED I / A 24hs Médico Generalista 04 + cadastro de reserva"),
vencimento básico por nível/carga ("MED I/ 24h / semanais – R$ 4.806,16"), localidade e cronograma de inscrição.
Página de listagem: https://www.fhemig.mg.gov.br/como-ingressar-na-fhemig/selecao-simplificada/editais-2026
(descoberta 2026-12-11: o MNI lista Barbacena e Bambuí, que só existem aqui).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from urllib.parse import quote, urljoin

BASE = "https://www.fhemig.mg.gov.br"
def url_listagem(ano: int) -> str:
    return f"{BASE}/como-ingressar-na-fhemig/selecao-simplificada/editais-{ano}"


URL_LISTAGEM = url_listagem(2026)
ORGAO = "Fundação Hospitalar do Estado de Minas Gerais (FHEMIG)"

_RE_LINK = re.compile(r'href="([^"]*?/files/\d+/Regulamento-(\d+)/\d+/Regulamento-n[^"]*?/20\d\d[^"]*?\.pdf)"', re.I)
_RE_CARGO = re.compile(
    # "MED I / A 24hs Médico Generalista 04 + cadastro de reserva" | "... 02 vagas" | "... 02" | "... cadastro de reserva" (só reserva)
    r"(MED\s+[IVX]+)\s*/\s*A\s*(\d+)\s*h[sS]?\s+(M[ée]dic[oa][^\d]*?)\s+(?:(\d+)(?:\s*\+\s*cadastro\s+de\s+reserva|\s+vagas?)?|cadastro\s+de\s+reserva)(?=\s+(?:MED|AGAS|[A-Z]{2,5}\s+[IVX]+)\b|\s+\d+\.|\s*$)",
    re.I,
)
_RE_VENC = re.compile(r"(MED\s+[IVX]+)\s*/\s*(\d+)\s*h[sS]?\s*/\s*semanais\s*[–-]\s*R\$\s*([\d.]+,\d{2})", re.I)
_RE_PERIODO = re.compile(r"recebimento\s+das\s+inscri[çc][õo]es.{0,120}?(\d{2}/\d{2}/\d{4})\s*a\s*(\d{2}/\d{2}/\d{4})", re.I | re.S)
_RE_RODAPE = re.compile(r"Regulamento N[º°o]?\s*\d+/\d{4}\s*-[^|]{0,120}?SEI\s*[\d./-]+\s*/\s*pg\.\s*\d+", re.I)
_RE_LOCAL = re.compile(r"Localidade:\s*([^/\n]+?)\s*/\s*Minas Gerais", re.I)
_RE_EDITAL = re.compile(r"EDITAL\s+FHEMIG\s+(\d+/\d{4})", re.I)
_RE_UNIDADE = re.compile(r"REGULAMENTO PARA PROCESSO SELETIVO SIMPLIFICADO\s+(.{3,160}?)\s+Localidade:", re.I | re.S)


@dataclass(frozen=True)
class CargoMedico:
    nivel: str          # "MED I"
    horas: int          # semanais
    cargo: str          # "Médico Generalista"
    quantidade: int | None   # None = só cadastro de reserva
    vencimento: Decimal | None


@dataclass(frozen=True)
class Regulamento:
    numero: str
    edital: str | None
    unidade: str | None
    municipio: str
    inscricoes_inicio: date
    inscricoes_fim: date
    cargos: list[CargoMedico]


def listar_regulamentos(html: str) -> dict[str, str]:
    """{numero: url do PDF do regulamento (não dos resultados)}; mantém a primeira ocorrência."""
    achados: dict[str, str] = {}
    for url, numero in _RE_LINK.findall(html):
        achados.setdefault(numero, quote(urljoin(BASE, url).replace("&amp;", "&"), safe=":/?=&%"))
    return achados


def _data(txt: str) -> date:
    d, m, a = txt.split("/")
    return date(int(a), int(m), int(d))


def _dinheiro(txt: str) -> Decimal:
    return Decimal(txt.replace(".", "").replace(",", "."))


def interpretar(texto_pdf: str, numero: str) -> Regulamento | None:
    """None se não for PSS com cargo médico ou se faltar município/período (nunca chuta)."""
    t = re.sub(r"\s+", " ", texto_pdf)
    t = _RE_RODAPE.sub(" ", t)   # "Regulamento N° 198/2026 - CHB - MED (…) SEI … / pg. 2" cai no meio da tabela quando ela cruza páginas
    local = _RE_LOCAL.search(t)
    periodo = _RE_PERIODO.search(t)
    if not local or not periodo:
        return None
    venc = {(n.upper().replace("  ", " "), int(h)): _dinheiro(v) for n, h, v in _RE_VENC.findall(t)}
    cargos: list[CargoMedico] = []
    for nivel, horas, nome, qtd in _RE_CARGO.findall(t):
        nivel_n = re.sub(r"\s+", " ", nivel.upper())
        cargos.append(CargoMedico(nivel_n, int(horas), re.sub(r"\s+", " ", nome).strip(), int(qtd) if qtd else None, venc.get((nivel_n, int(horas)))))
    if not cargos:
        return None
    ed = _RE_EDITAL.search(t)
    un = _RE_UNIDADE.search(t)
    return Regulamento(numero, ed.group(1) if ed else None, un.group(1).strip() if un else None, local.group(1).strip(),
                       _data(periodo.group(1)), _data(periodo.group(2)), cargos)


def texto_do_pdf(conteudo: bytes) -> str:
    """Texto do PDF na ordem de leitura (`use_text_flow`: sem isso o pdfplumber embaralha as células da tabela de cargos)."""
    import io

    import pdfplumber

    with pdfplumber.open(io.BytesIO(conteudo)) as pdf:
        return "\n".join((pg.extract_text(use_text_flow=True) or "") for pg in pdf.pages)
