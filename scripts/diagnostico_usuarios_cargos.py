"""Retrato dos usuários antes da troca para Departamento > Cargo > Função:
quem está em cada cargo antigo, as exceções por pessoa (o que faz duas
pessoas do mesmo cargo terem acesso diferente) e as exceções por cargo.
Só lê, não altera nada. Uso:

    cd ~/conferencia_system && python scripts/diagnostico_usuarios_cargos.py
"""
import os
import re
import sys
from collections import defaultdict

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
from conferencia_app.auth import PERMISSION_CATALOG, canonicalize_role, listar_cargos
from conferencia_app.extensions import db
from conferencia_app.models import Departamento, PermissaoAcesso, Usuario

app = create_app()
with app.app_context():
    if db.engine.url.drivername.startswith("sqlite") and "--local" not in sys.argv:
        sys.exit("Banco SQLite local: falta o DATABASE_URL de producao. Nada foi lido.")

    def rotulo(chave):
        return PERMISSION_CATALOG.get(chave, chave)

    usuarios = Usuario.query.filter(Usuario.ativo.is_(True)).order_by(Usuario.username).all()
    excecoes_user = defaultdict(list)
    for p in PermissaoAcesso.query.filter_by(scope_type="USER").all():
        excecoes_user[p.scope_id].append(p)
    excecoes_cargo = defaultdict(list)
    for p in PermissaoAcesso.query.filter_by(scope_type="ROLE").all():
        excecoes_cargo[canonicalize_role(p.scope_id)].append(p)

    por_cargo = defaultdict(list)
    for u in usuarios:
        por_cargo[canonicalize_role(u.role) or "(sem cargo)"].append(u)

    print(f"{len(usuarios)} usuarios ativos\n")
    print("=" * 70)
    print("POR CARGO ANTIGO")
    print("=" * 70)
    for cargo in sorted(por_cargo, key=lambda c: (-len(por_cargo[c]), c)):
        lista = por_cargo[cargo]
        com_excecao = sum(1 for u in lista if excecoes_user.get(u.username))
        print(f"\n{cargo}  ({len(lista)} pessoa(s), {com_excecao} com excecao propria)")
        for u in lista:
            marca = "  *" if excecoes_user.get(u.username) else "   "
            print(f"{marca} {u.username:<22} {u.nome_exibicao or ''}")

    print("\n" + "=" * 70)
    print("EXCECOES POR PESSOA  (+ ganhou / - perdeu, em cima do cargo)")
    print("=" * 70)
    ativos = {u.username: u for u in usuarios}
    for username in sorted(excecoes_user):
        u = ativos.get(username)
        if not u:
            continue
        print(f"\n{username}  [{canonicalize_role(u.role)}]")
        for p in sorted(excecoes_user[username], key=lambda x: rotulo(x.permission_key)):
            print(f"   {'+' if p.allow else '-'} {rotulo(p.permission_key)}")

    print("\n" + "=" * 70)
    print("EXCECOES POR CARGO  (mudancas feitas na tela em cima do padrao do codigo)")
    print("=" * 70)
    for cargo in sorted(excecoes_cargo):
        print(f"\n{cargo}")
        for p in sorted(excecoes_cargo[cargo], key=lambda x: rotulo(x.permission_key)):
            print(f"   {'+' if p.allow else '-'} {rotulo(p.permission_key)}")

    usados = set(por_cargo)
    sem_ninguem = [c for c in listar_cargos() if c not in usados]
    print("\nCargos sem ninguem:", ", ".join(sem_ninguem) or "-")
    print("Departamentos ativos:", ", ".join(
        d.nome for d in Departamento.query.filter_by(ativo=True).order_by(Departamento.nome)) or "-")
