from contextvars import ContextVar

from flask_sqlalchemy import SQLAlchemy
from flask_sqlalchemy.session import Session as _SessaoFsa
from flask_migrate import Migrate
import os

from sqlalchemy import event, exc


# Modo treino das trilhas da Bia (11/12/2026): durante o treino, a operacao
# vai para uma base SQLite propria da pessoa (ver conferencia_app/treino.py).
# Acesso (usuario, sessao, permissao, cargo) e o registro do treinamento
# continuam no banco de verdade: login e permissoes sao os reais e a
# conclusao da trilha fica registrada.
TREINO_ENGINE: ContextVar = ContextVar("treino_engine", default=None)
TABELAS_SEMPRE_REAIS = frozenset({
    "usuario", "active_session", "permissao_acesso", "cargo_acesso", "bia_trilha_registro", "bia_trilha_exigencia",
})


class _SessaoComTreino(_SessaoFsa):
    def get_bind(self, mapper=None, clause=None, bind=None, **kwargs):
        treino = TREINO_ENGINE.get()
        if treino is not None and bind is None:
            tabela = getattr(getattr(mapper, "local_table", None), "name", None) if mapper is not None else None
            if tabela not in TABELAS_SEMPRE_REAIS:
                return treino
        return super().get_bind(mapper=mapper, clause=clause, bind=bind, **kwargs)


db = SQLAlchemy(session_options={"class_": _SessaoComTreino})
migrate = Migrate()


def proteger_pool_entre_processos(engine):
    """Uma conexão aberta antes do fork não pode atender dois workers WSGI."""
    @event.listens_for(engine, "connect")
    def registrar_processo(connection, record):
        record.info["pid"] = os.getpid()

    @event.listens_for(engine, "checkout")
    def verificar_processo(connection, record, proxy):
        if record.info.get("pid") != os.getpid():
            record.dbapi_connection = proxy.dbapi_connection = None
            raise exc.DisconnectionError("Conexão herdada de outro processo; reconectando.")
