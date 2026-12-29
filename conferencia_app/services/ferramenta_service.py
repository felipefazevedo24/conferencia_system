"""Intralog > Ferramentas: broca, fresa e afins que saem do almoxarifado
e voltam.

Antes era baixa e estorno no GRV, e o estorno se perdia. Agora o
emprestimo fica so' no Sync: no GRV a ferramenta segue com saldo, e baixa
la' e' consumo de verdade.

O que e' ferramenta: item da familia INSUMOS DA PRODUCAO cujo nome tem
um dos termos (BROCA, FRESA...) + codigos incluidos a mao, menos os
excluidos (FerramentaRegra).

Itens e funcionarios vem do GRV 1x por dia (primeiro acesso do dia) e
ficam guardados: a tela abre na hora. Falhou, fica a copia anterior e a
tela avisa."""
from __future__ import annotations

import unicodedata
from datetime import date

from flask import current_app

from ..extensions import db
from ..models import FerramentaEmprestimo, FerramentaItem, FerramentaRegra
from ..tempo import agora_br

TIPOS_REGRA = ("termo", "incluir", "excluir")
# Os que o usuario citou; entram so' no primeiro acesso, depois a tela manda.
TERMOS_INICIAIS = ("BROCA", "FRESA", "ESMERILHADEIRA")
ERRO_ERP = "Não foi possível consultar o GRV agora. Tente de novo em instantes."


def _codigo(valor) -> str:
    return str(valor or "").strip().upper()


def _qtd(valor, nome: str, *, zero_ok: bool = False) -> float:
    try:
        q = round(float(str(valor if valor not in (None, "") else 0).replace(",", ".")), 4)
    except ValueError:
        raise ValueError(f"Quantidade {nome} inválida.") from None
    if q < 0 or (q == 0 and not zero_ok):
        raise ValueError(f"Informe a quantidade {nome}.")
    return q


def _termo(valor) -> str:
    """Maiusculo e sem acento, como os nomes do GRV."""
    s = unicodedata.normalize("NFD", str(valor or "").strip().upper())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def _semear_termos() -> None:
    if FerramentaRegra.query.first():
        return
    for t in TERMOS_INICIAIS:
        db.session.add(FerramentaRegra(tipo="termo", valor=t, criado_por="sistema"))
    db.session.commit()


def _regras() -> dict[str, list[str]]:
    out = {t: [] for t in TIPOS_REGRA}
    for r in FerramentaRegra.query.order_by(FerramentaRegra.valor).all():
        out.setdefault(r.tipo, []).append(r.valor)
    return out


def _atualizar_itens() -> str | None:
    """Recarrega a copia do GRV se ainda nao foi hoje. Devolve o aviso
    pra tela quando o GRV falha."""
    ultima = db.session.query(db.func.max(FerramentaItem.atualizado_em)).scalar()
    if ultima and ultima.date() == agora_br().date():
        return None
    from ..compras import queries
    from ..compras.db import fetch_all
    try:
        rows = fetch_all(queries.SQL_FERRAMENTAS_ITENS, {"cod_empresa": 1})
    except Exception as exc:  # noqa: BLE001 - integracao nunca derruba a tela
        current_app.logger.warning("ferramentas: falha ao consultar o GRV (%s)", type(exc).__name__)
        if not ultima:
            return ERRO_ERP
        return f"Não foi possível atualizar com o GRV hoje. Dados de {ultima:%d/%m/%Y}."
    agora = agora_br()
    novos = {}
    for r in rows:
        cod = _codigo(r.get("codigo"))
        if cod:
            novos[cod] = FerramentaItem(
                codigo=cod, descricao=str(r.get("descricao") or "").strip()[:200],
                unidade=str(r.get("unidade") or "").strip()[:10], familia=str(r.get("familia") or "").strip()[:120],
                saldo=float(r.get("saldo") or 0), atualizado_em=agora)
    try:
        FerramentaItem.query.delete()
        db.session.add_all(novos.values())
        db.session.commit()
    except Exception:  # noqa: BLE001 - outro acesso atualizou junto; vale o dele
        db.session.rollback()
    return None


def _e_ferramenta(item: FerramentaItem, regras: dict) -> bool:
    if item.codigo in regras["excluir"]:
        return False
    if item.codigo in regras["incluir"]:
        return True
    nome = _termo(item.descricao)
    return any(t in nome for t in regras["termo"])


_funcionarios_cache: dict = {"dia": None, "lista": []}


def _abertos() -> list[FerramentaEmprestimo]:
    return (FerramentaEmprestimo.query.filter(FerramentaEmprestimo.encerrado_em.is_(None))
            .order_by(FerramentaEmprestimo.retirado_em).all())


def _dict(e: FerramentaEmprestimo, agora) -> dict:
    return {
        "id": e.id, "codigo": e.codigo, "descricao": e.descricao or "", "unidade": e.unidade or "",
        "quantidade": e.quantidade, "devolvida": e.quantidade_devolvida or 0,
        "consumida": e.quantidade_consumida or 0, "pendente": e.pendente,
        "funcionario": e.funcionario_nome, "setor": e.funcionario_setor or "",
        "retirado_em": e.retirado_em.isoformat(timespec="minutes"), "retirado_por": e.retirado_por,
        "dias": (agora.date() - e.retirado_em.date()).days,
        "observacao": e.observacao or "",
        "encerrado_em": e.encerrado_em.isoformat(timespec="minutes") if e.encerrado_em else None,
        "devolucao_por": e.devolucao_por or "", "devolucao_obs": e.devolucao_obs or "",
    }


def painel() -> dict:
    """Emprestadas agora + ferramentas cadastradas com saldo e o que esta' fora."""
    agora = agora_br()
    _semear_termos()
    erro = _atualizar_itens()
    abertos = _abertos()
    regras = {k: set(v) for k, v in _regras().items()}
    itens = [i for i in FerramentaItem.query.order_by(FerramentaItem.descricao).all() if _e_ferramenta(i, regras)]
    atualizado = db.session.query(db.func.max(FerramentaItem.atualizado_em)).scalar()
    fora = {}
    for e in abertos:
        fora[e.codigo] = fora.get(e.codigo, 0) + e.pendente
    ferramentas = [{
        "codigo": i.codigo, "descricao": i.descricao or "", "unidade": i.unidade or "", "familia": i.familia or "",
        "saldo": i.saldo, "emprestada": round(fora.get(i.codigo, 0), 4),
        "disponivel": round(i.saldo - fora.get(i.codigo, 0), 4),
    } for i in itens]
    lista_regras = [{"id": r.id, "tipo": r.tipo, "valor": r.valor}
                    for r in FerramentaRegra.query.order_by(FerramentaRegra.valor).all()]
    return {"emprestadas": [_dict(e, agora) for e in abertos], "ferramentas": ferramentas,
            "regras": lista_regras, "erro": erro,
            "atualizado_em": atualizado.isoformat(timespec="minutes") if atualizado else None}


def historico(busca: str = "", limite: int = 500) -> list[dict]:
    q = FerramentaEmprestimo.query.filter(FerramentaEmprestimo.encerrado_em.isnot(None))
    termo = (busca or "").strip()
    if termo:
        like = f"%{termo}%"
        q = q.filter(db.or_(FerramentaEmprestimo.codigo.ilike(like), FerramentaEmprestimo.descricao.ilike(like),
                            FerramentaEmprestimo.funcionario_nome.ilike(like)))
    agora = agora_br()
    return [_dict(e, agora) for e in q.order_by(FerramentaEmprestimo.encerrado_em.desc()).limit(limite).all()]


def funcionarios() -> list[dict]:
    """Guardado em memoria pelo dia; GRV fora com lista do dia anterior, usa ela."""
    hoje: date = agora_br().date()
    if _funcionarios_cache["dia"] == hoje and _funcionarios_cache["lista"]:
        return _funcionarios_cache["lista"]
    from .facilities_grv_service import FacilitiesGRVService
    try:
        lista = [{"codigo": str(f.get("codigo") or ""), "nome": f.get("nome"), "setor": f.get("setor") or ""}
                 for f in FacilitiesGRVService.listar_funcionarios(ativos=True) if f.get("nome")]
    except Exception:
        if _funcionarios_cache["lista"]:
            return _funcionarios_cache["lista"]
        raise
    if lista:
        _funcionarios_cache.update(dia=hoje, lista=lista)
    return lista


def adicionar_regra(tipo: str, valor: str, usuario: str) -> FerramentaRegra:
    tipo = (tipo or "").strip().lower()
    if tipo not in TIPOS_REGRA:
        raise ValueError("Tipo de regra inválido.")
    valor = _termo(valor) if tipo == "termo" else _codigo(valor)
    if not valor:
        raise ValueError("Informe a palavra ou o código.")
    if tipo == "termo" and len(valor) < 3:
        raise ValueError("Use pelo menos 3 letras.")
    if FerramentaRegra.query.filter_by(tipo=tipo, valor=valor).first():
        raise ValueError("Já está na lista.")
    if tipo == "incluir" and not FerramentaItem.query.filter_by(codigo=valor).first():
        raise ValueError(f"Código {valor} não está em INSUMOS DA PRODUÇÃO no GRV.")
    # Incluir e excluir o mesmo codigo nao faz sentido: o novo vale.
    oposto = {"incluir": "excluir", "excluir": "incluir"}.get(tipo)
    if oposto:
        FerramentaRegra.query.filter_by(tipo=oposto, valor=valor).delete()
    regra = FerramentaRegra(tipo=tipo, valor=valor, criado_por=usuario)
    db.session.add(regra)
    db.session.commit()
    return regra


def remover_regra(regra_id) -> bool:
    regra = db.session.get(FerramentaRegra, regra_id)
    if not regra:
        return False
    db.session.delete(regra)
    db.session.commit()
    return True


def emprestar(payload: dict, usuario: str) -> FerramentaEmprestimo:
    codigo = _codigo(payload.get("codigo"))
    if not codigo:
        raise ValueError("Escolha a ferramenta.")
    nome = str(payload.get("funcionario_nome") or "").strip()
    if not nome:
        raise ValueError("Escolha quem está retirando.")
    quantidade = _qtd(payload.get("quantidade"), "retirada")
    e = FerramentaEmprestimo(
        codigo=codigo, descricao=str(payload.get("descricao") or "").strip()[:200],
        unidade=str(payload.get("unidade") or "").strip()[:10], quantidade=quantidade,
        funcionario_codigo=str(payload.get("funcionario_codigo") or "").strip()[:40] or None,
        funcionario_nome=nome[:150], funcionario_setor=str(payload.get("funcionario_setor") or "").strip()[:100] or None,
        retirado_por=usuario, observacao=str(payload.get("observacao") or "").strip() or None,
    )
    db.session.add(e)
    db.session.commit()
    return e


def devolver(emprestimo_id, payload: dict, usuario: str) -> FerramentaEmprestimo | None:
    """Devolucao parcial ou total. Consumida = quebrou/gastou e vai ser
    baixada no GRV; conta pra encerrar, mas nao volta pra prateleira."""
    e = db.session.get(FerramentaEmprestimo, emprestimo_id)
    if not e:
        return None
    if e.encerrado_em:
        raise ValueError("Esse empréstimo já foi encerrado.")
    devolvida = _qtd(payload.get("devolvida"), "devolvida", zero_ok=True)
    consumida = _qtd(payload.get("consumida"), "consumida", zero_ok=True)
    if devolvida + consumida <= 0:
        raise ValueError("Informe quanto voltou ou quanto foi consumido.")
    if devolvida + consumida > e.pendente + 1e-9:
        raise ValueError(f"Só faltam {e.pendente:g} {e.unidade or ''}".strip() + ".")
    e.quantidade_devolvida = round((e.quantidade_devolvida or 0) + devolvida, 4)
    e.quantidade_consumida = round((e.quantidade_consumida or 0) + consumida, 4)
    e.devolucao_por = usuario
    obs = str(payload.get("observacao") or "").strip()
    if obs:
        e.devolucao_obs = f"{e.devolucao_obs}\n{obs}" if e.devolucao_obs else obs
    if e.pendente <= 1e-9:
        e.encerrado_em = agora_br()
    db.session.commit()
    return e
