"""Departamento > Cargo > Função: a estrutura nova de acesso (pedido de
28/12/2026 - "a pessoa pode ter o mesmo cargo que outra, mas permissões
diferentes").

- A permissão mora na FUNÇÃO (PermissaoAcesso scope FUNCAO, só as liberadas).
- Exceção por pessoa continua existindo (scope USER), mas só se grava o que
  DIFERE da função/cargo dela, e a lista de usuários mostra quem tem.
- "Acesso total" substitui o cargo Admin na tela. Por baixo ainda é
  usuario.role = "Admin", porque o código checa esse nome em centenas de
  pontos; a troca desses pontos vem nas próximas etapas.

Quem ainda não tem função segue com o cargo antigo, sem mudar nada.
"""
from __future__ import annotations

import re

from ..auth import (
    PERMISSION_CATALOG,
    get_base_user_permissions,
    is_admin_role,
    listar_cargos,
)
from ..extensions import db
from ..models import (
    ActiveSession,
    Departamento,
    DepartamentoCargo,
    Funcao,
    PermissaoAcesso,
    Usuario,
    UsuarioFuncao,
)
from ..tempo import agora_br

ESCOPO = "FUNCAO"


def _nome(valor, limite: int, oque: str) -> str:
    nome = re.sub(r"\s+", " ", str(valor or "")).strip()
    if len(nome) < 2:
        raise ValueError(f"Informe o nome do {oque}.")
    if len(nome) > limite:
        raise ValueError(f"Nome do {oque} muito longo (até {limite} caracteres).")
    return nome


# ------------------------------------------------------------------ árvore
def arvore() -> list[dict]:
    """Departamentos > cargos > funções, com quem está em cada função."""
    pessoas: dict[int, list[str]] = {}
    for uf in UsuarioFuncao.query.filter(UsuarioFuncao.funcao_id.isnot(None)).all():
        pessoas.setdefault(uf.funcao_id, []).append(uf.username)
    liberadas: dict[str, int] = {}
    for row in PermissaoAcesso.query.filter_by(scope_type=ESCOPO, allow=True).all():
        if row.permission_key in PERMISSION_CATALOG:
            liberadas[row.scope_id] = liberadas.get(row.scope_id, 0) + 1

    funcoes: dict[int, list[dict]] = {}
    for f in Funcao.query.order_by(Funcao.nome).all():
        funcoes.setdefault(f.cargo_id, []).append({
            "id": f.id,
            "nome": f.nome,
            "pessoas": sorted(pessoas.get(f.id, [])),
            "permissoes": liberadas.get(str(f.id), 0),
        })
    cargos: dict[int, list[dict]] = {}
    for c in DepartamentoCargo.query.order_by(DepartamentoCargo.nome).all():
        cargos.setdefault(c.departamento_id, []).append({
            "id": c.id, "nome": c.nome, "funcoes": funcoes.get(c.id, []),
        })
    return [
        {"id": d.id, "nome": d.nome, "ativo": bool(d.ativo), "cargos": cargos.get(d.id, [])}
        for d in Departamento.query.order_by(Departamento.nome).all()
    ]


def opcoes_funcao() -> list[dict]:
    """Lista plana para os selects (agrupada por departamento na tela)."""
    saida = []
    for f in Funcao.query.all():
        c = f.cargo
        d = c.departamento if c else None
        saida.append({
            "id": f.id, "nome": f.nome,
            "cargo": c.nome if c else "", "departamento": d.nome if d else "",
            "departamento_ativo": bool(d.ativo) if d else False,
        })
    return sorted(saida, key=lambda o: (o["departamento"], o["cargo"], o["nome"]))


# -------------------------------------------------------------- cadastros
def criar_cargo(departamento_id: int, nome, por: str) -> DepartamentoCargo:
    dep = db.session.get(Departamento, departamento_id)
    if not dep:
        raise ValueError("Departamento não encontrado.")
    nome = _nome(nome, 60, "cargo")
    if any(c.nome.casefold() == nome.casefold()
           for c in DepartamentoCargo.query.filter_by(departamento_id=dep.id).all()):
        raise ValueError(f"{dep.nome} já tem o cargo {nome}.")
    cargo = DepartamentoCargo(departamento_id=dep.id, nome=nome, criado_por=por)
    db.session.add(cargo)
    db.session.commit()
    return cargo


def excluir_cargo(cargo_id: int) -> None:
    cargo = db.session.get(DepartamentoCargo, cargo_id)
    if not cargo:
        raise ValueError("Cargo não encontrado.")
    if Funcao.query.filter_by(cargo_id=cargo.id).count():
        raise ValueError("Exclua as funções deste cargo antes.")
    db.session.delete(cargo)
    db.session.commit()


def criar_funcao(cargo_id: int, nome, por: str, copiar_de: str | None = None) -> Funcao:
    """copiar_de: nome de um cargo antigo, para a função já nascer com o
    acesso de quem vai migrar para ela."""
    cargo = db.session.get(DepartamentoCargo, cargo_id)
    if not cargo:
        raise ValueError("Cargo não encontrado.")
    nome = _nome(nome, 120, "função")
    if any(f.nome.casefold() == nome.casefold() for f in Funcao.query.all()):
        raise ValueError(f"Já existe a função {nome}.")
    base = None
    if copiar_de:
        if copiar_de not in listar_cargos() or is_admin_role(copiar_de):
            raise ValueError("Cargo antigo inválido para copiar.")
        base = get_base_user_permissions(None, copiar_de)
    funcao = Funcao(cargo_id=cargo.id, nome=nome, criado_por=por)
    db.session.add(funcao)
    db.session.flush()
    if base:
        _gravar_permissoes(funcao.id, base, por)
    db.session.commit()
    return funcao


def excluir_funcao(funcao_id: int) -> None:
    funcao = db.session.get(Funcao, funcao_id)
    if not funcao:
        raise ValueError("Função não encontrada.")
    em_uso = UsuarioFuncao.query.filter_by(funcao_id=funcao.id).count()
    if em_uso:
        raise ValueError(f"{em_uso} pessoa(s) ainda estão nesta função. Mude a função delas antes.")
    PermissaoAcesso.query.filter_by(scope_type=ESCOPO, scope_id=str(funcao.id)).delete()
    db.session.delete(funcao)
    db.session.commit()


# ------------------------------------------------------------- permissões
def _gravar_permissoes(funcao_id: int, permissoes: dict, por: str) -> None:
    PermissaoAcesso.query.filter_by(scope_type=ESCOPO, scope_id=str(funcao_id)).delete()
    for chave, liberada in permissoes.items():
        if liberada and chave in PERMISSION_CATALOG:
            db.session.add(PermissaoAcesso(
                scope_type=ESCOPO, scope_id=str(funcao_id), permission_key=chave,
                allow=True, updated_by=por, updated_at=agora_br(),
            ))


def salvar_permissoes(funcao_id: int, permissoes: dict, por: str) -> int:
    if not db.session.get(Funcao, funcao_id):
        raise ValueError("Função não encontrada.")
    invalidas = [k for k in permissoes if k not in PERMISSION_CATALOG]
    if invalidas:
        raise ValueError(f"Permissão inválida: {invalidas[0]}")
    _gravar_permissoes(funcao_id, permissoes, por)
    db.session.commit()
    return sum(1 for v in permissoes.values() if v)


# ----------------------------------------------------------------- pessoas
def _vinculo(username: str) -> UsuarioFuncao:
    row = UsuarioFuncao.query.filter_by(username=username).first()
    if not row:
        row = UsuarioFuncao(username=username)
        db.session.add(row)
    return row


def _derrubar_sessoes(username: str) -> None:
    # A sessão guarda o cargo do login (roles_required lê de lá).
    ActiveSession.query.filter_by(username=username).update({"is_active": False})


def definir_funcao(username: str, funcao_id: int | None, por: str) -> None:
    user = Usuario.query.filter_by(username=username).first()
    if not user:
        raise ValueError("Usuário não encontrado.")
    if funcao_id and not db.session.get(Funcao, funcao_id):
        raise ValueError("Função não encontrada.")
    row = _vinculo(user.username)
    row.funcao_id = funcao_id or None
    row.atualizado_por = por
    row.atualizado_em = agora_br()
    db.session.commit()


def apagar_excecoes(username: str) -> int:
    """Tira o acesso próprio da pessoa (scope USER): ela fica só com o da
    função, ou do cargo antigo se não tiver função. Devolve quantas linhas
    saíram."""
    user = Usuario.query.filter_by(username=username).first()
    if not user:
        raise ValueError("Usuário não encontrado.")
    n = PermissaoAcesso.query.filter_by(scope_type="USER", scope_id=user.username).delete()
    db.session.commit()
    return n


def definir_acesso_total(username: str, ligar: bool, por: str) -> str:
    """Devolve o cargo antigo com que a pessoa ficou."""
    user = Usuario.query.filter_by(username=username).first()
    if not user:
        raise ValueError("Usuário não encontrado.")
    if user.username.upper() == (por or "").upper():
        raise ValueError("Você não pode mudar o próprio acesso total.")
    tem = is_admin_role(user.role)
    if ligar == tem:
        return user.role
    row = _vinculo(user.username)
    if ligar:
        row.perfil_anterior = user.role
        user.role = "Admin"
    else:
        volta = row.perfil_anterior
        if not volta or is_admin_role(volta) or volta not in listar_cargos():
            raise ValueError(f"{user.username} não tinha cargo antes do acesso total: escolha o cargo antigo dele abaixo.")
        user.role = volta
    row.atualizado_por = por
    row.atualizado_em = agora_br()
    user.atualizado_em = agora_br()
    user.atualizado_por = por
    _derrubar_sessoes(user.username)
    db.session.commit()
    return user.role


def resumo_usuarios() -> dict[str, dict]:
    """Por username: função e quantas exceções próprias (as que diferem do
    acesso da função/cargo) a pessoa tem."""
    funcoes = {o["id"]: o for o in opcoes_funcao()}
    vinculos = {uf.username: uf.funcao_id for uf in UsuarioFuncao.query.all()}
    excecoes: dict[str, dict] = {}
    for row in PermissaoAcesso.query.filter_by(scope_type="USER").all():
        if row.permission_key in PERMISSION_CATALOG:
            excecoes.setdefault(row.scope_id, {})[row.permission_key] = bool(row.allow)

    bases: dict[tuple, dict] = {}
    saida = {}
    for u in Usuario.query.all():
        fid = vinculos.get(u.username)
        n = 0
        proprias = excecoes.get(u.username)
        if proprias and not is_admin_role(u.role):
            chave = ("F", fid) if fid else ("R", u.role)
            if chave not in bases:
                bases[chave] = get_base_user_permissions(u.username, u.role)
            n = sum(1 for k, v in proprias.items() if bases[chave].get(k) != v)
        f = funcoes.get(fid) if fid else None
        saida[u.username] = {
            "funcao_id": fid,
            "funcao": f["nome"] if f else "",
            "departamento": f["departamento"] if f else "",
            "cargo": f["cargo"] if f else "",
            "excecoes": n,
        }
    return saida
