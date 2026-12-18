"""Gera o Excel da ultima simulacao/aplicacao do inventario geral no ERP
(lotes, produto a produto com o retorno do CPS, fora do envio e o retorno
bruto) em ~/simulacao_erp_<numero>.xlsx - baixar pela aba Files do
PythonAnywhere. So' le, nao altera nada. Uso:

    cd ~/conferencia_system && python scripts/inventario_geral_excel_simulacao.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Sem DATABASE_URL na frente: usa o do WSGI do site (o mesmo banco da tela).
WSGI = "/var/www/sync_columbiamachine_com_br_wsgi.py"
if not os.environ.get("DATABASE_URL") and os.path.exists(WSGI):
    for linha in open(WSGI, encoding="utf-8"):
        achado = re.search(r"""DATABASE_URL['"]\]?\s*[,=]\s*['"]([^'"]+)['"]""", linha)
        if achado and not linha.lstrip().startswith("#"):
            os.environ["DATABASE_URL"] = achado.group(1)
            break

from conferencia_app import create_app
from conferencia_app.extensions import db
from conferencia_app.models import InventarioGeral
from conferencia_app.services import inventario_geral_service as geral

app = create_app()
with app.app_context():
    if db.engine.url.drivername.startswith("sqlite") and "--local" not in sys.argv:
        sys.exit("Banco SQLite local: falta o DATABASE_URL de producao. Nada foi gerado.")
    inv = geral.inventario_ativo() or InventarioGeral.query.order_by(InventarioGeral.id.desc()).first()
    if not inv or not geral.envios_da_rodada(inv):
        sys.exit("Nenhuma simulacao no ERP para este inventario.")
    destino = os.path.join(os.path.expanduser("~"), f"simulacao_erp_{geral.numero(inv)}.xlsx")
    with open(destino, "wb") as fh:
        fh.write(geral.excel_simulacao(inv))
    lotes = geral.envios_da_rodada(inv)
    erros = [r for r, l in lotes.items() if l["simulacao"] and l["simulacao"].status != "SIMULADO_SEM_GRAVAR"]
    print(f"{geral.numero(inv)}: {len(lotes)} lote(s), {len(erros)} com erro na simulacao.")
    print(f"Excel gerado: {destino}")
