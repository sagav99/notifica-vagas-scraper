"""UFs no escopo do produto. Sul (PR/SC/RS) entra no lançamento de 2026-10-31."""

UFS_BASE = ("MG", "SP")
UFS_SUL = ("PR", "SC", "RS")
UFS_PROJETO = UFS_BASE + UFS_SUL

# Expansão de cobertura (decisão do usuário, 2026-12-23): Sudeste inteiro, Centro-Oeste inteiro e, por prioridade de DDD
# dos assinantes e população, BA PB AM PE CE PA primeiro; depois as demais UFs.
UFS_EXPANSAO_PRIORIDADE = ("RJ", "ES", "GO", "MT", "MS", "DF", "BA", "PB", "AM", "PE", "CE", "PA")
UFS_EXPANSAO_DEMAIS = ("AL", "MA", "PI", "RN", "SE", "AC", "AP", "RO", "RR", "TO")
UFS_EXPANSAO = UFS_EXPANSAO_PRIORIDADE + UFS_EXPANSAO_DEMAIS

#: UFs aceitas pelos coletores de BANCA (ProSeleta, ACT Sistemas, Access): as 5 do projeto + a expansão. A descoberta
#: por Serper/Google, o O Concurso Médico, o Fundatec etc. continuam em `UFS_PROJETO` (cota de busca é única).
UFS_COLETA_BANCAS = UFS_PROJETO + UFS_EXPANSAO
