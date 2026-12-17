"""Acerta o inventario geral em andamento (por local): item ja' fechado e
contado de novo em outro local depois passa a valer so' a contagem nova
tambem na soma da tela e no Excel (17/12/2026 - perfis contados em CH-BR-xx
e de novo em BR-xx apareciam com o total dobrado). Roda sozinho a cada local
finalizado; o script so' antecipa. Pode rodar mais de uma vez.

    cd ~/conferencia_system && DATABASE_URL='...' python scripts/inventario_geral_reapurar.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from conferencia_app import create_app
from conferencia_app.services import inventario_geral_local_service as loc
from conferencia_app.services import inventario_geral_service as geral

app = create_app()
with app.app_context():
    inv = geral.inventario_ativo()
    if not inv or not loc.por_local(inv):
        print("Nenhum inventário geral por local em andamento.")
        sys.exit(0)
    print(f"{geral.numero(inv)}: {loc.reapurar_lidos_depois(inv)} acerto(s).")
