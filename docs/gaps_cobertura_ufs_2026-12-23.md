# Cobertura de concursos médicos fora das 5 UFs do projeto: o que entrou e o que ficou de fora (2026-12-23)

Pedido do usuário (23/12): coletar concursos de médico do Sudeste inteiro (faltavam RJ e ES), Centro-Oeste inteiro
(GO, MT, MS, DF) e depois, por DDD dos assinantes e população, BA, PB, AM, PE, CE, PA. Origem do diagnóstico:
`docs/revisao_noite_2026-12-23/02_cobertura_concursos.md` e `03_concorrentes.md` (repo do site). Os concorrentes
só serviram de PISTA de quais bancas importam; nenhum texto ou link deles foi usado, e cada fonte foi conferida
por `curl` nas páginas oficiais das bancas/diários.

## Como funciona agora

- `ufs.UFS_COLETA_BANCAS` = as 5 UFs do projeto + as 22 novas (`UFS_EXPANSAO`). Vale só para os coletores de banca em lote
  (ProSeleta, ACT, diários SIGPub). Descoberta por Serper/Google, O Concurso Médico, Fundatec etc. seguem em `UFS_PROJETO`
  (a cota de busca é única).
- Município de UF nova: não precisa da tabela `municipios` já carregada. O coletor acha o código no IBGE
  (`ibge.buscar_codigo_ibge`) e faz `upsert_municipio` com o nome oficial. (A migration em massa das 22 UFs, gerada em
  dry-run por `scripts/preparar_ufs_22.py` no repo do site, continua útil para FGV/Ache/Fundatec/Descoberta, que
  cruzam nome de município com a tabela local.)
- Toda vaga entra `pendente` e passa pela revisão automática normal. Zero Gemini e zero Serper na coleta, exceto o passo
  de leitura de texto dos diários SIGPub (1 chamada por candidata, teto por UF no workflow `diarios-sul.yml`).

## Fontes novas (conferidas com curl e dry-run contra o banco em 23/12)

| Fonte | UFs | Editais com médico hoje | Onde roda |
|---|---|---|---|
| ProSeleta: ACCESS | ES/RJ/MG/SP | Santa Teresa/ES (9 cargos) | `coleta-bancas-sul.yml` (expansão) |
| ProSeleta: IBDO | MG/RJ | Paraguaçu/MG (3) | idem |
| ProSeleta: Facet | PE/PB/RN | Jurema/PE (4) | idem |
| ProSeleta: Ação Bahia | BA/RJ | Italva/RJ (11) | idem |
| ProSeleta: ICAP-TO | TO/MA/PA | Sambaíba/MA (4) | idem |
| ProSeleta: IPGE | BA/AL/SE/PE | Canapi/AL (1), Serrinha/BA (1) | Mac (`rodar_expansao_local.sh`) |
| ProSeleta: IGEDUC | PE/PI/AL/PB | Bonito/PE (2), Custódia/PE (1) | idem |
| ProSeleta: ITAME | GO | Corumbaíba/GO (3) | idem |
| ProSeleta: Selecon-MT | MT | Barra do Garças/MT (1; só PDF, cargo vem do título) | idem |
| ProSeleta: Inbraedem | AL | São Miguel dos Milagres/AL (1) | idem |
| ProSeleta: Talent, Aplicativa, Aigle, INDEPAC | SC/SP/MG/MT | Videira/SC (6), Iomerê/SC (2), Gastão Vidigal/SP (3), São Pedro da União/MG (1) | idem |
| ACT: Versátil | GO | São Francisco de Goiás/GO (1, R$ 10.500) | `coleta-bancas-sul.yml` (passo ACT) |
| ACT: Império | MT/MS | nenhum médico hoje (Terra Nova do Norte/MT só tem Nutricionista) | idem |
| ACT: GL Consultoria | SP/MG | São Francisco/SP, Paraíso/SP | idem |
| Diários SIGPub (matéria) | RJ GO PB AM PE CE PA AL RN RR | 3 candidatas em PE e 1 em GO na janela testada (filtro sem IA) | `diarios-sul.yml` por input `ufs_expansao` |

Os `*.selecao.net.br` ficam fora do Actions de propósito: a zona devolve 403 do Cloudflare aos runners (ver
`gaps_aceitos_bloqueio_actions_2026-12-23.md`). Ainda não testado do Actions: access, ibdo, facet, acaobahia, icapto e os
3 portais ACT novos; o passo da expansão não derruba o job até a primeira rodada verde.

## Ficou de fora, e por quê

- **DF**: sem fonte determinística. IGESDF responde 403 em `/processos-seletivos`; AOCP e IBFC também 403; Cebraspe
  publica em SPA (Mais Médicos e seleções avulsas); SES-DF não achei página de edital estática. Candidatos vistos mas
  não coletados: IGESDF 133/2026 (Urologista) e SES-DF.
- **ES, MT, MS, BA, PI, SE, RO nos diários**: o `diariomunicipal.com.br` dessas associações (`amunes`, `amm-mt`, `ms`,
  `bahia`, `appm`, `sergipe`, `arom`) só publica a edição em PDF; a busca por matéria devolve 0 mesmo com termo genérico e
  meses de janela. Precisam de leitor de PDF (Gemini) por edição inteira; não é barato. ES hoje só entra pelo ACCESS
  (Santa Teresa); MT por Selecon/Império; MS sem nada aberto (só Tacuru/ACT sem médico).
- **Objetiva (PB/RS), FUCAP/FAFIPA, AvançaSP, ABCP, Univali**: bloqueio já registrado; rodar do Mac como os outros
  `selecao.net.br` quando o usuário decidir.
- **IDIB (CE/RN)**: SPA (Angular), sem HTML com a lista. **Legatus e Instituto IBED (PI)**, **Consulpam (CE/PI)**,
  **Educa PB**: sites próprios, cada um exige parser novo (PI/CE são prioridade baixa pela lista do usuário).
  **AOCP (GO/RJ/DF)**, **Cebraspe**, **FGV** (RJ), **Quadrix**: JS/403 ou dependem de leitura de PDF com Gemini; não mexi
  nos scripts `rodar_fgv`/`rodar_instituto_mais`/`rodar_ibgp`/`rodar_access` (Gemini + `UFS_PROJETO` + cruzamento com a
  tabela `municipios`), porque ampliar as UFs deles gasta cota do Gemini e depende da carga da tabela.
- **Concursos grandes só em PDF** (Selecon Lucas do Rio Verde/MT, Selecon Educação etc.): sem tabela de cargos no HTML; só
  entra quando o título nomeia o cargo médico.
- **Diários SIGPub não deram fixture real**: o site devolveu 429 por IP depois das rodadas seguidas de dry-run de teste;
  a lógica nova (slug por UF, retry em 429/5xx, IBGE) está coberta por teste com sessão falsa. Repetir 1 busca
  real por UF e salvar fixture quando o limite passar.
- **Pistas Google/PCI** (Campo Maior/PI, Cuiabá/MT PSS etc.) não foram conferidas: Serper não foi usado (0 de 30).

## Efeito no site (fora deste repo)

O site só lista UF coberta: a RPC `concursos_publicos` e `/vagas/<uf>` hoje mostram "ainda não monitoramos" para as
22 UFs. Para as vagas coletadas aparecerem é preciso liberar essas UFs lá (decisão do repo do site).
