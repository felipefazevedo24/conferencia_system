"""Inventario geral IG-2026-0001: itens da familia N-04 (PRODUTOS) que
ninguem contou entram como contados com o saldo do sistema - decisao da
gestao em 18/12/2026 (planilha inventario_geral_IG-2026-0001 (10).xlsx,
filtro Familia N-04 + 1a contagem vazia, 100 itens).

Usa o local de ajuste (InventarioGeralLocalAjuste): cria o local
AJUSTE-SISTEMA com uma leitura por item = saldo do sistema e marca como
ajuste. O item fecha Confere e o Excel mostra "Ajuste em AJUSTE-SISTEMA".
Rodar de novo nao duplica. Sem --aplicar so' lista. Uso:

    cd ~/conferencia_system && DATABASE_URL='...' python scripts/inventario_geral_n04_como_sistema.py
    cd ~/conferencia_system && DATABASE_URL='...' python scripts/inventario_geral_n04_como_sistema.py --aplicar
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from conferencia_app import create_app
from conferencia_app.extensions import db
from conferencia_app.models import (
    InventarioGeralItem as Item,
    InventarioGeralLeitura as Leitura,
    InventarioGeralLeituraTarefa as LeituraTarefa,
    InventarioGeralLocalAjuste as LocalAjuste,
    InventarioGeralLocalTarefa as Tarefa,
)
from conferencia_app.services import inventario_geral_local_service as svc
from conferencia_app.services import inventario_geral_service as geral
from conferencia_app.tempo import agora_br

NUMERO = "IG-2026-0001"
LOCAL = "AJUSTE-SISTEMA"
USUARIO = "GESTAO (saldo do sistema)"
# (codigo, saldo do sistema na planilha) - o que entra e' o saldo do banco;
# a planilha so' confere que nada mudou desde a exportacao.
ITENS = [
    ("23-01-04754", 1), ("23-01-01791", 1), ("23-01-05272", 1), ("23-01-05491", 1),
    ("23-01-04330", 1), ("23-01-04992", 1), ("23-01-01792", 1), ("23-01-05739", 1),
    ("20-03-00366", 1), ("23-01-01361", 1), ("23-01-02811", 1), ("23-01-05752", 1),
    ("23-01-05701", 2), ("23-05-00167", 2), ("23-01-05616", 2), ("23-01-02553", 1),
    ("23-01-05713", 1), ("23-01-05870", 2), ("23-01-05868", 2), ("23-01-05869", 2),
    ("23-01-05867", 2), ("23-01-01670", 6), ("23-04-02127", 1), ("23-01-02548", 6),
    ("23-01-04846", 4), ("23-01-05736", 20), ("23-04-02128", 1), ("23-04-02778", 1),
    ("23-01-05618", 2), ("23-04-02126", 1), ("23-01-04850", 4), ("23-03-00378", 1),
    ("23-01-04858", 5), ("23-01-05474", 10), ("23-04-02896", 1), ("23-01-05748", 4),
    ("23-01-05195", 12), ("23-01-05619", 4), ("23-01-05079", 2), ("23-01-04867", 4),
    ("23-01-05464", 2), ("23-01-05078", 2), ("23-01-05080", 2), ("23-01-05972", 2),
    ("23-01-04553", 2), ("23-04-02136", 1), ("23-01-05749", 2), ("23-01-05836", 3),
    ("23-04-02137", 1), ("23-01-02551", 14), ("23-01-05630", 2), ("23-01-05463", 2),
    ("23-01-05462", 2), ("23-04-01750", 1), ("23-01-05461", 2), ("23-01-05827", 1),
    ("23-01-05219", 4), ("23-01-04412", 3), ("23-01-05731", 4), ("23-01-05493", 25),
    ("23-04-01598", 2), ("23-01-04720", 1), ("23-04-02179", 5), ("23-04-02015", 2),
    ("23-04-01599", 7), ("23-04-02177", 5), ("23-04-02176", 1), ("23-04-02134", 5),
    ("23-04-02271", 1), ("23-04-02591", 1), ("23-01-04551", 2), ("23-04-02270", 1),
    ("23-04-02129", 2), ("23-04-02131", 10), ("23-04-02135", 1), ("23-04-02130", 2),
    ("23-04-00889", 460), ("23-04-01610", 200), ("23-04-01424", 5), ("23-04-01427", 5),
    ("23-01-06023", 40), ("23-05-00112", 1), ("23-05-00114", 2), ("23-04-01969", 4),
    ("23-04-01970", 4), ("23-05-00140", 2), ("23-05-00142", 2), ("23-01-05598", 14),
    ("23-04-00888", 460), ("23-01-04653", 12), ("23-04-00852", 1500), ("23-01-05651", 2),
    ("23-04-01976", 31), ("23-04-01549", 2), ("23-04-01967", 140), ("23-04-01201", 40),
    ("23-04-01200", 19), ("23-01-04594", 16), ("23-01-04596", 2), ("23-01-05737", 1),
]

app = create_app()
with app.app_context():
    if db.engine.url.drivername.startswith("sqlite") and "--local" not in sys.argv:
        sys.exit("Banco SQLite local: falta o DATABASE_URL de producao na frente do comando. Nada foi alterado.")
    inv = geral.inventario_ativo()
    if not inv or geral.numero(inv) != NUMERO or not svc.por_local(inv):
        sys.exit(f"O inventario em andamento nao e' o {NUMERO} por local. Nada foi alterado.")
    if LOCAL in set(svc.locais_do_grv(inv)):
        sys.exit(f"{LOCAL} e' endereco do GRV. Nada foi alterado.")

    tarefa = Tarefa.query.filter_by(inventario_id=inv.id, local=LOCAL).filter(Tarefa.status != Tarefa.CANCELADO).first()
    ja_lidos = set()
    if tarefa:
        ja_lidos = {i for (i,) in db.session.query(Leitura.item_id).join(LeituraTarefa, LeituraTarefa.leitura_id == Leitura.id)
                    .filter(LeituraTarefa.tarefa_id == tarefa.id)}
    contados = svc.vigentes(inv)
    entrar, problemas = [], []
    for codigo, saldo_planilha in ITENS:
        achados = [i for i in Item.query.filter(Item.inventario_id == inv.id, db.func.upper(Item.codigo_interno) == codigo)
                   if not (i.lote or "").strip()]
        if len(achados) != 1:
            problemas.append(f"{codigo}: {len(achados)} linha(s) sem lote no inventario - pulado")
            continue
        item = achados[0]
        if item.id in ja_lidos:
            continue
        if not geral._igual(item.qtde_sistema, saldo_planilha):
            problemas.append(f"{codigo}: sistema {item.qtde_sistema:g} no banco x {saldo_planilha:g} na planilha (entra o do banco)")
        if item.id in contados:
            problemas.append(f"{codigo}: ja' tem contagem ({contados[item.id]['qtde']:g}) - o ajuste passa a valer no lugar")
        entrar.append(item)

    print(f"Itens da lista: {len(ITENS)} | ja' no {LOCAL}: {len(ja_lidos)} | a lancar: {len(entrar)}")
    for p in problemas:
        print(f"  ! {p}")
    for item in entrar:
        print(f"  {item.codigo_interno}  {item.qtde_sistema:g} {item.unidade or ''}  ({item.status})")
    if "--aplicar" not in sys.argv:
        print("Nada foi alterado. Rode de novo com --aplicar.")
        sys.exit(0)

    agora = agora_br()
    if entrar:
        if not tarefa:
            tarefa = Tarefa(inventario_id=inv.id, local=LOCAL, passada=1, conferente=USUARIO[:80], status=Tarefa.CONTADO,
                            criado_por=USUARIO, criado_em=agora, iniciado_em=agora, finalizado_em=agora)
            db.session.add(tarefa)
            db.session.flush()
        for item in entrar:
            leitura = Leitura(inventario_id=inv.id, item=item, rodada=2, recontagem=item.recontagens or 0, local=LOCAL,
                              quantidade=item.qtde_sistema, lido_por=USUARIO[:100], lido_em=agora)
            db.session.add(leitura)
            db.session.add(LeituraTarefa(leitura=leitura, tarefa=tarefa))
    if tarefa and not LocalAjuste.query.filter_by(inventario_id=inv.id, local=LOCAL).first():
        db.session.add(LocalAjuste(inventario_id=inv.id, local=LOCAL, marcado_por=USUARIO[:100], marcado_em=agora))
    db.session.flush()
    fechados = svc.fechar_ajustados(inv, commit=False)
    db.session.commit()
    print(f"Lancados: {len(entrar)} | itens fechados pelo ajuste: {fechados}")
