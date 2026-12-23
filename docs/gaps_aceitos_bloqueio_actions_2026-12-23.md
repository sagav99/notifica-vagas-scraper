# Gap aceito: tenants que o Cloudflare bloqueia no GitHub Actions (2026-12-23)

Origem: `docs/revisao_noite_2026-12-23/02_cobertura_concursos.md` (repo do site), achados A2 e seção 4.

## O que acontecia

`coleta-bancas-sul.yml` rodava 8 tenants ProSeleta + FAFIPA + Fucap com `|| echo "tenant X falhou"`.
O erro era engolido e o workflow terminava "success" com 6 fontes fora (nas 5 rodadas que li; o relatório de
cobertura aponta desde 11/12, e Objetiva/Univali já desde 13/11: não conferi essas datas).

| Tenant | URL | Erro no log do Actions | Rodadas conferidas |
|---|---|---|---|
| Objetiva | concursos.objetivas.com.br | `403 Client Error: Forbidden` | 15, 17, 18, 22 e 23/12 |
| Univali | univali.selecao.net.br | `403 Client Error: Forbidden` | idem |
| AvançaSP | avancasp.selecao.net.br | `403 Client Error: Forbidden` | idem |
| ABCP | abcp.selecao.net.br | `403 Client Error: Forbidden` | idem |
| FAFIPA | fafipa.selecao.net.br | `nenhum concurso encontrado (layout mudou?)` | idem |
| Fucap | institutofucap.selecao.net.br | `nenhum concurso encontrado (layout mudou?)` | idem |

Os runs (`gh run view <id> --log`): 49569067133 (15/12), 49949661282 (17/12), 50410221325 (18/12),
50949670190 (22/12) e 51205905700 (23/12): todos com as mesmas 6 linhas. O rodar_fafipa só imprime
"layout mudou?" para o fafipa nas rodadas lidas; o fucap aparece no log de 23/12.

## Causa provável (evidência)

1. Os 6 domínios estão atrás do Cloudflare (`server: cloudflare`, `cf-ray`); `selecao.net.br` e
   `objetivas.com.br` são zonas Cloudflare. Os tenants que funcionam no Actions (FURB, RM Concursos, IPELL,
   Instituto DOM) também estão atrás do Cloudflare, mas em zonas/domínios próprios: o bloqueio é por
   zona/configuração, não do Cloudflare em geral.
2. Da máquina do usuário (IP residencial), os 6 respondem 200 e o parser acha os processos, com ou sem
   User-Agent (`curl` sem UA e com o UA do robô: mesmos 200 e corpo do mesmo tamanho, diferença de até ~175 bytes).
   FAFIPA: 12 concursos na home; Fucap: 12 (parser `fafipa.listar_concursos`). Ou seja, o código está certo
   e o layout NÃO mudou.
3. Do Actions (IP de datacenter, provavelmente Azure) o mesmo pedido volta 403 (4 tenants que usam
   `raise_for_status`) ou uma página de bloqueio (FAFIPA/Fucap, cujo script não checava o status e
   interpretava a página de desafio como home sem concursos: daí "layout mudou?").
4. Conclusão: bloqueio por reputação de IP/ASN (Cloudflare Bot Fight / regra de WAF do cliente), não
   mudança de layout. Não há evidência de falha de User-Agent (com e sem UA dá igual de casa).

Não foi testada nenhuma forma de contornar a proteção, nem será: **gap aceito**, como as outras 6 fontes
bloqueadas (ACCESS, AvançaSP antigo, FUNDEP, IBAM-SP, JCM, Consulplan; migration 045 do repo do site).

## O que mudou no código (branch `noite-2026-12-23-cobertura`)

- `coleta-bancas-sul.yml`: os 6 tenants saíram da lista; cada passo tem `continue-on-error` e o passo final
  "Resumo das etapas" escreve em `$GITHUB_STEP_SUMMARY` o que falhou e falha o job. Nenhuma etapa derruba
  as outras.
- `rodar_fafipa.py`: `baixar()` usa `deteccao_bloqueio` e levanta "bloqueada/inacessível: ..." em vez de
  "layout mudou?" (teste em `tests/test_fafipa.py`).

## Como religar (se o bloqueio cair ou se houver outro caminho)

1. Rodar os 6 de um lugar com IP residencial/fixo (launchd no Mac do usuário com `DATABASE_URL`), mesmo
   comando do workflow: `python scripts/rodar_proseleta_sul.py --tenant objetiva` etc. e
   `python scripts/rodar_fafipa.py --tenant fafipa|fucap`. Decisão do usuário (usa o banco real do Mac).
2. Ou recolocar no workflow depois de um teste manual do workflow (precisa de aprovação do usuário).

## Candidatos ProSeleta ainda fora de `proseleta.TENANTS` (sonda de 23/12, só leitura)

Script: `scripts/sondar_tenants_proseleta.py` (sem banco, sem Gemini/Serper, ~1 requisição/s). NENHUM destes
está em `proseleta.TENANTS` (o relatório de cobertura assumia que sim): cadastro = 1 linha em `TENANTS` +
`municipios` das UFs novas + liberar `UFS_PROJETO` (ver `scripts/preparar_ufs_22.py` no repo do site).

Resultado da sonda desta máquina (IP residencial; não prova que abrem no Actions):

| Tenant | Responde | Vigentes | Com médico | Observação para cadastrar |
|---|---|---|---|---|
| IPGE (AL/BA) | sim | 3 | 2 (Canapi/AL R$ 2.500; Serrinha/BA sem salário) | título sem UF em Serrinha: precisa UF padrão por processo; domínio selecao.net.br (provável 403 no Actions) |
| IGEDUC (PE) | sim | 10 | 2 (Bonito, Custódia R$ 8.000) | formato de título livre ("Município de X (PE) Concurso ..."): o parser `generico` NÃO extrai o município (devolve o texto inteiro); precisa formato novo |
| ITAME (GO) | sim | 3 | 1 (Corumbaíba, 3 cargos médicos, sem salário na tabela) | ok com `generico`; abre em 04/01 |
| Facet (PE) | sim | 2 | 1 (Jurema/PE, 3 cargos, R$ 6.500 a 8.000) | ok com `generico`; domínio próprio (chance melhor no Actions) |
| Selecon-MT | sim | 0 lidos | 0 | listagem em cards (`a.lista-concurso`), layout que o parser NÃO lê (0 processos lidos, mas há ao menos 2 no site, ex. Barra do Garças); precisa 3º layout |
| Ação Bahia (RJ/BA) | sim | 1 | 1 (Italva/RJ, 2 cargos médicos; fecha 29/12) | ok com `generico`; domínio próprio |
| ICAP-TO (MA/TO) | sim | 2 | 1 (Sambaíba/MA, 3 cargos médicos) | ok com `generico`; domínio próprio |
| Inbraedem (AL) | sim | 1 | 1 (São Miguel dos Milagres, fecha 23/12) | título com aviso embutido: município sai errado; precisa limpar título |

Extras que apareceram nos links do concorrente (também na sonda): Talent (`talentconcursos.selecao.net.br`,
Videira/SC com 3 cargos médicos, abre 22/12: está em UF coberta e hoje é lacuna), Instituto Aplicativa
(SP/MG, 2 processos com médico; município de "SÃO PEDRO DA UNIÃO/MG" não sai), Aigle (Iomerê/SC, 2 cargos
médicos).

Ordem sugerida para uma próxima rodada (sem ligar nada agora): (1) Talent e Aigle (UF coberta, SC;
selecao.net.br: testar no Actions primeiro), (2) Facet, Ação Bahia, ICAP-TO e ITAME (`generico` serve, só
valem depois de liberar as UFs), (3) IPGE (UF por processo), (4) IGEDUC/Inbraedem/Aplicativa (ajustar
`extrair_municipio_uf_orgao`), (5) Selecon-MT (layout novo).
