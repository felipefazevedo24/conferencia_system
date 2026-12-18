"""Encerra a 1a contagem do inventario geral por local mesmo com endereco do
GRV que ninguem contou (decisao da gestao 18/12/2026). O item que so' estava
nesses enderecos vai com 0 e cai na recontagem (Aguardando 3a). Local ainda
aberto continua impedindo: a contagem dele se perderia.

Sem --aplicar so' mostra. Uso:

    cd ~/conferencia_system && DATABASE_URL='...' python scripts/inventario_geral_encerrar_primeira.py
    cd ~/conferencia_system && DATABASE_URL='...' python scripts/inventario_geral_encerrar_primeira.py --aplicar
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from conferencia_app import create_app
from conferencia_app.extensions import db
from conferencia_app.services import inventario_geral_local_service as svc
from conferencia_app.services import inventario_geral_service as geral

USUARIO = "GESTAO (encerrou sem os enderecos nao contados)"

app = create_app()
with app.app_context():
    if db.engine.url.drivername.startswith("sqlite") and "--local" not in sys.argv:
        sys.exit("Banco SQLite local: falta o DATABASE_URL de producao na frente do comando. Nada foi alterado.")
    inv = geral.inventario_ativo()
    if not inv or not svc.por_local(inv):
        sys.exit("Nenhum inventario geral por local em andamento. Nada foi alterado.")
    faltam = svc.sem_contagem_1a(inv)
    enderecos = sorted({e for f in faltam for e in f["enderecos"]})
    abertas = [t.local for t in svc.tarefas(inv) if t.status in svc.ABERTAS and t.passada == 1]
    print(f"Inventario {geral.numero(inv)}")
    print(f"Enderecos do GRV sem contagem (seguem como nao encontrado): {len(enderecos)} - {', '.join(enderecos)}")
    print(f"Itens so' nesses enderecos: {len(faltam)}")
    if abertas:
        print(f"Locais da 1a ainda abertos (impedem): {', '.join(sorted(abertas))}")
    if "--aplicar" not in sys.argv:
        print("Nada foi alterado. Rode de novo com --aplicar.")
        sys.exit(0)
    try:
        apurados = svc.encerrar_primeira(inv, USUARIO, sem_enderecos=True)
    except ValueError as exc:
        sys.exit(f"Nao encerrou: {exc}")
    print("1a contagem encerrada: " + ", ".join(f"{k}: {v}" for k, v in apurados.items()))
