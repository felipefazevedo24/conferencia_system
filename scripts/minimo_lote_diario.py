"""Análise diária do mínimo e lote (04/12/2026).

Atualiza a foto do GRV das visões de material comprado, refaz a conta e
grava no GRV o mínimo/lote dos itens que estão no automático (aba Estoque ›
Mín. e lote). Item automático que ficou fora do comum não vai: espera
alguém autorizar. O resto da lista fica para a Bia avisar no resumo do dia.

Só grava a visão cuja foto atualizou inteira agora: com foto velha ou
parcial (sem OC, por exemplo) o lote que acompanha o saldo sairia errado.

Uma scheduled task diária na aba "Tasks" do PythonAnywhere, antes do
expediente: 6h de Brasília = 09:00 UTC (o horário de lá é UTC).

    cd ~/conferencia_system && source ~/estoque_alerta_env.sh && <python do venv> scripts/minimo_lote_diario.py

O ~/estoque_alerta_env.sh é o do scripts/alerta_estoque_reservas.py, e
precisa ter também o INVENTARIO_LOCALIZACAO_API_URL (o mesmo do arquivo
WSGI): sem ele a gravação falha e fica no histórico como "não atualizou".
Sem o DATABASE_URL o script roda contra um SQLite local vazio e não faz nada.

--simular: atualiza a foto e mostra o que gravaria, sem gravar.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from conferencia_app import create_app
from conferencia_app.routes.logistica_inventario_routes import ESTOQUE_VISOES, VISOES_PLANEJAMENTO, _coletar_visao
from conferencia_app.services import estoque_foto_service as foto_svc
from conferencia_app.services import estoque_minimo_lote_service as svc
from conferencia_app.services import estoque_planejamento_service as planejamento_svc

USUARIO = "Rotina diária"
simular = "--simular" in sys.argv

app = create_app()
with app.app_context(), app.test_request_context():
    janela = int(planejamento_svc.obter_parametros()["janela_meses"])
    atualizadas = []
    for visao in ESTOQUE_VISOES:
        if visao not in VISOES_PLANEJAMENTO:
            continue
        if not foto_svc.iniciar(visao, USUARIO):
            print(f"{visao}: alguém está atualizando agora, fica de fora.")
            continue
        try:
            anterior, _ = foto_svc.ler(visao)
            dados = _coletar_visao(visao, anterior, janela)
            foto_svc.concluir(visao, dados, USUARIO)
            foto_svc.registrar_valor(visao, dados)
        except Exception as exc:  # noqa: BLE001 - foto não pode ficar travada "atualizando"
            foto_svc.falhar(visao, str(exc))
            print(f"{visao}: GRV não respondeu ({exc}), fica de fora.")
            continue
        if dados["parcial"]:
            print(f"{visao}: foto parcial ({', '.join(map(str, dados['parcial']))}), fica de fora.")
            continue
        atualizadas.append(visao)

    pendentes = svc.pendencias(svc.coletar()["blocos"])
    elegiveis = [p for p in pendentes if p["visao"] in atualizadas]
    auto = [p for p in elegiveis if p["automatico"]]
    print(f"Para revisar: {len(pendentes)} itens | automáticos com diferença: {len(auto)}")
    if simular:
        for p in auto:
            situacao = "SEGURA (fora do comum)" if p["fora_do_comum"] else "gravaria"
            print(f"  {p['codigo']}: mínimo {p['minimo_grv']} -> {p['minimo_sugerido']}, "
                  f"lote {p['lote_grv']} -> {p['lote_sugerido']} | {situacao}")
    else:
        r = svc.rodar_automatico(elegiveis)
        ok = sum(1 for x in r["resultados"] if x["sucesso"])
        print(f"Gravados: {ok} | recusados: {len(r['resultados']) - ok} | segurados por fora do comum: {len(r['segurados_fora'])}")
        for x in r["resultados"]:
            if not x["sucesso"]:
                print(f"  {x['codigo']}: {x['mensagem']}")
