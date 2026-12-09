"""Marca "Desconsiderar da contabilidade" os itens do depósito 1 que a
contabilidade não considera estoque (planilha Estoque_retroativo_NOVEMBRO2026,
classificação "Não Considerado"): dispositivos de produção própria, CMS e
Palletizer de showroom/uso interno, GLP e o cabo de fibra do laser. A marca
tira o item do valor do estoque do painel; o planejamento de compra segue.

N-03 (produto em processo) não está na lista: é WIP e já saiu do valor pela visão.

Só liga a marca: o resto do ajuste de cada item fica como está. Sem
--aplicar só lista. Uso:

    cd ~/conferencia_system && DATABASE_URL='...' python scripts/desconsiderar_estoque_contabilidade.py
    cd ~/conferencia_system && DATABASE_URL='...' python scripts/desconsiderar_estoque_contabilidade.py --aplicar
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from conferencia_app import create_app
from conferencia_app.services import estoque_planejamento_service as svc

CODIGOS = [
    "19-01-00576",
    "23-01-03489", "23-03-00331", "23-03-00335", "23-03-00336", "23-03-00340", "23-03-00344",
    "23-03-00346", "23-03-00347", "23-03-00348", "23-03-00349", "23-03-00351", "23-03-00352",
    "23-03-00354", "23-03-00356", "23-03-00357", "23-03-00358", "23-03-00359", "23-03-00360",
    "23-03-00361", "23-03-00362", "23-03-00364", "23-03-00365", "23-03-00369", "23-03-00370",
    "23-04-00458", "23-04-00852", "23-04-01569", "23-04-01610", "23-04-01750", "23-04-01756",
    "23-04-01967", "23-04-01969", "23-04-01970", "23-04-01976", "23-04-02015", "23-04-02126",
    "23-04-02127", "23-04-02128", "23-04-02129", "23-04-02130", "23-04-02131", "23-04-02132",
    "23-04-02133", "23-04-02134", "23-04-02135", "23-04-02136", "23-04-02137", "23-04-02176",
    "23-04-02177", "23-04-02179", "23-04-02270", "23-04-02271", "23-04-02591", "23-04-02607",
    "23-04-02608", "23-04-02629", "23-04-02630", "23-04-02631", "23-04-02632", "23-04-02633",
    "23-04-02635", "23-04-02636", "23-04-02637", "23-04-02638", "23-04-02639", "23-04-02640",
    "23-04-02641", "23-04-02642", "23-04-02643", "23-04-02644", "23-04-02645",
    "23-05-00019", "23-05-00092", "23-05-00112", "23-05-00113", "23-05-00114", "23-05-00140",
    "23-05-00142", "23-05-00171", "23-05-00196", "23-05-00215", "23-05-00216", "23-05-00220",
    "23-05-00324", "23-05-00372", "23-05-00373", "23-05-00374", "23-05-00378",
    "28-12-00005", "28-16-00198",
]

app = create_app()
with app.app_context():
    ajustes = svc.obter_ajustes()
    ja = [c for c in CODIGOS if (ajustes.get(svc.chave_codigo(c)) or {}).get("desconsiderar_contabilidade")]
    faltam = [c for c in CODIGOS if c not in ja]
    print(f"Itens da lista: {len(CODIGOS)} | já desconsiderados: {len(ja)} | a marcar: {len(faltam)}")
    for c in faltam:
        print(f"  {c}")
    if "--aplicar" not in sys.argv:
        print("Nada foi alterado. Rode de novo com --aplicar.")
        sys.exit(0)
    if faltam:
        svc.salvar_ajuste_em_massa(faltam, {"desconsiderar_contabilidade": True}, "contabilidade nov/2026")
    print(f"Marcados: {len(faltam)}")
