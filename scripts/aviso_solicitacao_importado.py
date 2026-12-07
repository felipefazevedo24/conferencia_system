"""Aviso de solicitação de compra de item importado (07/12/2026).

Olha as solicitações abertas no GRV (as mesmas do painel Compras ›
Solicitações de compra) e avisa no grupo de Supply Chain do Teams as de
item importado que ainda não foram avisadas. Importado = última NF de
entrada do item com CFOP 3.xxx. Cada linha de solicitação vai uma vez só.

Uma scheduled task de hora em hora na aba "Tasks" do PythonAnywhere:

    cd ~/conferencia_system && source ~/estoque_alerta_env.sh && <python do venv> scripts/aviso_solicitacao_importado.py

O ~/estoque_alerta_env.sh precisa do DATABASE_URL e da configuração do
bridge (ERP_LANCAMENTO_API_URL e ERP_LANCAMENTO_API_TOKEN, os mesmos do
arquivo WSGI). O webhook vem de TEAMS_WEBHOOK_SUPPLY_CHAIN_URL ou da chave
"webhook_supply_chain" do instance/teams_config.json.

--simular: mostra o que avisaria, sem enviar nem gravar.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from conferencia_app import create_app
from conferencia_app.services import compras_solicitacoes_service as svc

simular = "--simular" in sys.argv

app = create_app()
with app.app_context():
    try:
        r = svc.avisar_importados(simular=simular)
    except ValueError as exc:
        print(exc)
        sys.exit(1)
    if simular:
        print(f"{r['novas']} solicitação(ões) de importado para avisar:")
        for linha in r["linhas"]:
            print(" -", linha)
    else:
        print(f"{r['novas']} nova(s), {r['enviadas']} avisada(s).")
        if r["enviadas"] < r["novas"]:
            sys.exit(1)
