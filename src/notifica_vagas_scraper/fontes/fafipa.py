"""Fundação FAFIPA (PR/SC): portal ProSeleta "v2" (fafipa.selecao.net.br/concurso/<id>-<slug>), sem Gemini.

Diferente do ProSeleta antigo (`proseleta.py`): a listagem é a home (JSON-LD/links `/concurso/<id>-slug`) e a página traz
"Cargos e vagas" como `<div class="det-row"><span>cargo</span><b>1 vaga</b></div>`, SEM salário (o valor está só no edital em PDF;
a vaga entra sem salário e a etapa de completude/revisão lê o PDF). Descoberta: 2026-12-11 (Pinhais/PR, MNI cobre, nós não).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from urllib.parse import urljoin

from bs4 import BeautifulSoup

BASE = "https://fafipa.selecao.net.br"
#: tenants do template ProSeleta v2 (mesma página de detalhe): chave -> (base do portal, página de listagem, nome da banca)
TENANTS = {
    "fafipa": (BASE, BASE + "/", "Fundação FAFIPA"),
    "fucap": ("https://institutofucap.selecao.net.br", "https://www.institutofucap.org.br/concursos", "Instituto Fucap"),
}
_RE_DATA = r"(\d{2}/\d{2}/\d{4})"


@dataclass(frozen=True)
class CargoVaga:
    cargo: str
    quantidade: int | None   # None = cadastro de reserva
    horas: int | None


@dataclass(frozen=True)
class Concurso:
    concurso_id: int
    url: str
    titulo: str
    orgao: str | None
    edital: str | None
    tipo: str | None
    inscricoes_inicio: date | None
    inscricoes_fim: date | None
    municipio: str | None
    uf: str | None
    cargos: list[CargoVaga]
    url_edital: str | None
    situacao: str | None = None


def listar_concursos(html_home: str, base: str = BASE) -> dict[int, str]:
    achados: dict[int, str] = {}
    for m in re.finditer(re.escape(base) + r"/concurso/(\d+)-[a-z0-9-]+", html_home):
        achados.setdefault(int(m.group(1)), m.group(0))
    return achados


def _data(txt: str) -> date:
    d, m, a = txt.split("/")
    return date(int(a), int(m), int(d))


def interpretar_pagina(html: str, concurso_id: int, url: str) -> Concurso:
    soup = BeautifulSoup(html, "html.parser")
    titulo = (soup.find("h1").get_text(" ", strip=True) if soup.find("h1") else "") or ""
    texto = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))

    def campo(rotulo: str, ate: str) -> str | None:
        m = re.search(rf"{rotulo}\s+(.+?)\s+(?:{ate})", texto)
        return m.group(1).strip() if m else None

    orgao = campo("Órgão", "Edital nº")
    ed = re.search(r"Edital nº\s*([\d./]+)", texto)
    tipo = campo("Tipo", "Inscrições")
    insc = re.search(rf"Inscrições\s+{_RE_DATA}\s+a\s+{_RE_DATA}", texto)
    sit = campo("Situação", "Local")
    local = re.search(r"Local\s+(.+?)\s*·\s*([A-Z]{2})\b", texto)
    cargos: list[CargoVaga] = []
    painel = soup.find("div", attrs={"data-aba": "cargos"})
    for linha in (painel.find_all("div", class_="det-row") if painel else []):
        nome = linha.find("span").get_text(" ", strip=True) if linha.find("span") else ""
        qtd_txt = linha.find("b").get_text(" ", strip=True) if linha.find("b") else ""
        q = re.match(r"(\d+)\s+vaga", qtd_txt)
        h = re.search(r"\((\d+)\s*h\)", nome)
        if nome:
            cargos.append(CargoVaga(nome, int(q.group(1)) if q else None, int(h.group(1)) if h else None))
    pdf = None
    docs = soup.find("div", attrs={"data-aba": "documentos"})
    if docs:
        # o cartão "Editais" vem antes de retificações/resultados: pega o 1º PDF dele (não o 1º de toda a aba) e resolve link relativo
        titulo_ed = next((h for h in docs.find_all(["h3", "h2"]) if h.get_text(strip=True).lower().startswith("edital")), None)
        a = (titulo_ed.find_next("a", href=re.compile(r"\.pdf", re.I)) if titulo_ed else None) or docs.find("a", href=re.compile(r"\.pdf", re.I))
        pdf = urljoin(url, a["href"]) if a else None
    return Concurso(concurso_id, url, titulo, orgao, ed.group(1) if ed else None, tipo,
                    _data(insc.group(1)) if insc else None, _data(insc.group(2)) if insc else None,
                    local.group(1).strip() if local else None, local.group(2) if local else None, cargos, pdf, sit)
