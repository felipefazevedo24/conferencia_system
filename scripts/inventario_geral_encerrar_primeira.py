"""Encerra a 1a contagem do inventario geral por local mesmo com endereco do
GRV que ninguem contou (decisao da gestao 18/12/2026). O item que so' estava
nesses enderecos vai com 0 e cai na recontagem (Aguardando 3a). Local da 1a
ainda aberto impede, a menos de --finalizar-abertos: finaliza com o que ja'
foi lido nele (o que nao foi lido conta como nao encontrado).

Sem --aplicar so' mostra. Uso:

    cd ~/conferencia_system && DATABASE_URL='...' python scripts/inventario_geral_encerrar_primeira.py
    cd ~/conferencia_system && DATABASE_URL='...' python scripts/inventario_geral_encerrar_primeira.py --aplicar
    cd ~/conferencia_system && DATABASE_URL='...' python scripts/inventario_geral_encerrar_primeira.py --aplicar --finalizar-abertos
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Sem DATABASE_URL na frente: usa o do WSGI do site (o mesmo banco da tela).
WSGI = "/var/www/sync_columbiamachine_com_br_wsgi.py"
if not os.environ.get("DATABASE_URL") and os.path.exists(WSGI):
    import re
    for linha in open(WSGI, encoding="utf-8"):
        achado = re.search(r"""DATABASE_URL['"]\]?\s*[,=]\s*['"]([^'"]+)['"]""", linha)
        if achado and not linha.lstrip().startswith("#"):
            os.environ["DATABASE_URL"] = achado.group(1)
            break

from conferencia_app import create_app
from conferencia_app.extensions import db
from conferencia_app.services import inventario_geral_local_service as svc
from conferencia_app.services import inventario_geral_service as geral
from conferencia_app.tempo import agora_br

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
    abertas = [t for t in svc.tarefas(inv) if t.status in svc.ABERTAS and t.passada == 1]
    lidas = svc._leituras_por_tarefa([t.id for t in abertas])
    print(f"Inventario {geral.numero(inv)}")
    print(f"Enderecos do GRV sem contagem (seguem como nao encontrado): {len(enderecos)} - {', '.join(enderecos)}")
    print(f"Itens so' nesses enderecos: {len(faltam)}")
    for t in abertas:
        print(f"Local da 1a aberto: {t.local} - {t.conferente} ({t.status}), {len(lidas.get(t.id, []))} leitura(s)")
    finalizar = "--finalizar-abertos" in sys.argv
    if abertas and not finalizar:
        print("Locais abertos impedem. Para finalizar com o que ja' foi lido: --finalizar-abertos")
    if "--aplicar" not in sys.argv:
        print("Nada foi alterado. Rode de novo com --aplicar.")
        sys.exit(0)
    if finalizar:
        agora = agora_br()
        for t in abertas:
            t.status, t.finalizado_em = svc.Tarefa.CONTADO, agora
            t.iniciado_em = t.iniciado_em or agora
        db.session.commit()
    try:
        apurados = svc.encerrar_primeira(inv, USUARIO, sem_enderecos=True)
    except ValueError as exc:
        sys.exit(f"Nao encerrou: {exc}")
    print("1a contagem encerrada: " + ", ".join(f"{k}: {v}" for k, v in apurados.items()))
