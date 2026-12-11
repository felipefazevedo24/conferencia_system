"""Modo treino das trilhas da Bia (11/12/2026).

Durante a trilha, a pessoa usa as telas REAIS do Sync, mas a operacao vai
para uma base SQLite so' dela (instance/treino/<usuario>.db), criada vazia
e semeada com dados ficticios da trilha (ver services/treino_sementes.py).
Ao sair, a base e' apagada.

  - Quem decide a base e' TREINO_ENGINE (extensions.py), ligado no comeco de
    cada request de quem esta' em treino (session["treino"]). Acesso e
    registro do treinamento continuam no banco real (TABELAS_SEMPRE_REAIS).
  - Rotina disparada pelo request (thread de e-mail, sincronizacao) herda o
    treino: grava na base de treino, nao no banco real.
  - Integracao externa desligada no treino: HTTP (ERP, bridge, Teams, APIs),
    e-mail e conexao direta ao Postgres do ERP falham como "fora do ar" - e
    as telas ja' sabem lidar com integracao fora. Excecoes: o LLM da Bia e
    as respostas ficticias que a trilha declara (simulacao_http).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

from flask import current_app, has_request_context, session
from sqlalchemy import create_engine, event

from .extensions import TREINO_ENGINE, db

_engines: dict[str, object] = {}
_lock = threading.Lock()
_instalado = False


def ativo() -> bool:
    return TREINO_ENGINE.get() is not None


def slug_ativo() -> str | None:
    if not has_request_context():
        return None
    t = session.get("treino")
    return t.get("slug") if isinstance(t, dict) else None


def _pasta() -> Path:
    pasta = Path(current_app.config.get("TREINO_DIR") or os.path.join(current_app.instance_path, "treino"))
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


def _arquivo(usuario: str) -> Path:
    nome = re.sub(r"[^A-Za-z0-9_.-]", "_", str(usuario or "").strip().upper()) or "anon"
    return _pasta() / f"{nome}.db"


def _engine(caminho: Path):
    chave = str(caminho)
    with _lock:
        if chave not in _engines:
            eng = create_engine(f"sqlite:///{caminho}", connect_args={"check_same_thread": False, "timeout": 15})

            @event.listens_for(eng, "connect")
            def _pragmas(conn, _rec):  # noqa: ANN001
                conn.execute("PRAGMA journal_mode=WAL")

            _engines[chave] = eng
        return _engines[chave]


def _descartar(caminho: Path) -> None:
    with _lock:
        eng = _engines.pop(str(caminho), None)
    if eng is not None:
        eng.dispose()
    for sufixo in ("", "-wal", "-shm"):
        try:
            Path(f"{caminho}{sufixo}").unlink()
        except OSError:
            pass


def _limpar_antigos(horas: int = 24) -> None:
    limite = time.time() - horas * 3600
    for p in _pasta().glob("*.db"):
        try:
            if p.stat().st_mtime < limite:
                _descartar(p)
        except OSError:
            pass


def iniciar(slug: str, usuario: str) -> None:
    """Base nova e vazia + dados da trilha. Recomecar apaga o treino anterior."""
    from .services import treino_sementes
    _limpar_antigos()
    caminho = _arquivo(usuario)
    _descartar(caminho)
    eng = _engine(caminho)
    import warnings
    with warnings.catch_warnings():
        # comex_cotacao <-> comex_processo tem FK nos dois sentidos: o SQLAlchemy
        # avisa que nao consegue ordenar; no SQLite sem FK ativa nao importa.
        warnings.simplefilter("ignore")
        tabelas = [t for t in db.metadata.sorted_tables if t.name not in _tabelas_reais()]
        db.metadata.create_all(eng, tables=tabelas)
    token = TREINO_ENGINE.set(eng)
    try:
        treino_sementes.semear(slug, usuario)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    finally:
        TREINO_ENGINE.reset(token)
        db.session.remove()
    session["treino"] = {"slug": slug, "inicio": time.time()}


def sair(usuario: str) -> str | None:
    t = session.pop("treino", None)
    _descartar(_arquivo(usuario))
    return t.get("slug") if isinstance(t, dict) else None


def _tabelas_reais():
    from .extensions import TABELAS_SEMPRE_REAIS
    return TABELAS_SEMPRE_REAIS


# ── Guardas: nada sai para fora durante o treino ───────────────────────
class TreinoDesligado(ConnectionError):
    pass


from contextvars import ContextVar

# Trilha do treino em curso (para a resposta ficticia de integracao). Lida
# da trilha a cada chamada: com varios processos (PythonAnywhere), nada de
# registro so' na memoria de um deles.
TREINO_SLUG: ContextVar = ContextVar("treino_slug", default=None)


def _simulacoes() -> list:
    """simulacao_http da trilha: [{"url": regex, "json": resposta}] devolvida
    no lugar da chamada externa (ex.: a API do picking do almoxarifado)."""
    slug = TREINO_SLUG.get()
    if not slug:
        return []
    from .services import bia_trilha_service
    return (bia_trilha_service.trilha(slug) or {}).get("simulacao_http") or []


def _llm_url() -> str:
    try:
        return str(current_app.config.get("ASSISTENTE_LLM_API_URL") or os.environ.get("ASSISTENTE_LLM_API_URL") or "")
    except Exception:
        return str(os.environ.get("ASSISTENTE_LLM_API_URL") or "")


def _instalar_guardas() -> None:
    import smtplib
    import urllib.request

    import requests

    original_request = requests.sessions.Session.request

    def request_com_treino(self, method, url, *args, **kwargs):
        if not ativo():
            return original_request(self, method, url, *args, **kwargs)
        llm = _llm_url()
        if llm and str(url).startswith(llm):
            return original_request(self, method, url, *args, **kwargs)
        for regra in _simulacoes():
            if re.search(regra["url"], str(url)):
                resp = requests.models.Response()
                resp.status_code = int(regra.get("status", 200))
                resp._content = json.dumps(regra.get("json")).encode("utf-8")
                resp.headers["Content-Type"] = "application/json"
                resp.url = str(url)
                return resp
        raise requests.exceptions.ConnectionError("Modo treino: integração externa desligada.")

    requests.sessions.Session.request = request_com_treino

    def bloquear(nome):
        def _bloqueado(*_a, **_k):
            raise TreinoDesligado(f"Modo treino: {nome} desligado.")
        return _bloqueado

    for classe in (smtplib.SMTP, smtplib.SMTP_SSL):
        original_init = classe.__init__

        def init_com_treino(self, *a, _orig=original_init, **k):
            if ativo():
                raise TreinoDesligado("Modo treino: e-mail desligado.")
            return _orig(self, *a, **k)
        classe.__init__ = init_com_treino

    original_urlopen = urllib.request.urlopen

    def urlopen_com_treino(*a, **k):
        if ativo():
            raise TreinoDesligado("Modo treino: integração externa desligada.")
        return original_urlopen(*a, **k)
    urllib.request.urlopen = urlopen_com_treino

    try:
        import psycopg2
        original_connect = psycopg2.connect

        def connect_com_treino(*a, **k):
            if ativo():
                raise TreinoDesligado("Modo treino: ERP desligado.")
            return original_connect(*a, **k)
        psycopg2.connect = connect_com_treino
    except ImportError:
        pass

    # Thread disparada pelo request de treino herda o treino.
    original_start = threading.Thread.start

    def start_com_treino(self):
        eng, slug = TREINO_ENGINE.get(), TREINO_SLUG.get()
        if eng is not None and not getattr(self, "_sync_treino", False):
            run = self.run

            def run_treino():
                token, token_slug = TREINO_ENGINE.set(eng), TREINO_SLUG.set(slug)
                try:
                    run()
                finally:
                    TREINO_ENGINE.reset(token)
                    TREINO_SLUG.reset(token_slug)
            self.run = run_treino
            self._sync_treino = True
        return original_start(self)
    threading.Thread.start = start_com_treino


# Sempre liberado no treino: arquivos, a propria trilha, o chat da Bia e
# a saida. Os avisos de fundo da Bia (novidades, cobranca...) ficam de fora.
CAMINHOS_COMUNS = (r"^/static/", r"^/treino/", r"^/api/bia/", r"^/api/expedicao/assistente/perguntar$", r"^/logout",
                   r"^/login", r"^/favicon", r"^/api/maintenance/state$", r"^/api/atualizacoes/ativo$")


def _pagina(slug) -> str:
    from .services import bia_trilha_service
    t = bia_trilha_service.trilha(slug) or {}
    return t.get("pagina") or "/treino/sair"


def permitido(slug, caminho: str) -> bool:
    from .services import bia_trilha_service
    t = bia_trilha_service.trilha(slug) or {}
    pagina = (t.get("pagina") or "").split("?")[0]
    padroes = [*CAMINHOS_COMUNS, *(t.get("caminhos") or [])]
    return caminho == pagina or any(re.search(p, caminho) for p in padroes)


def instalar(app) -> None:
    """Chamar no create_app ANTES dos outros before_request."""
    global _instalado
    if not _instalado:
        _instalar_guardas()
        _instalado = True

    @app.before_request
    def _ligar_treino():
        t = session.get("treino")
        usuario = session.get("username")
        if not isinstance(t, dict) or not usuario:
            return
        caminho = _arquivo(usuario)
        if not caminho.exists():
            session.pop("treino", None)  # base apagada (expirou): volta ao normal
            return
        from flask import g, jsonify, redirect, request
        g._treino_token = TREINO_ENGINE.set(_engine(caminho))
        g._treino_slug_token = TREINO_SLUG.set(t.get("slug"))
        # So' as telas da trilha: o resto do sistema guarda caches em memoria
        # compartilhados com quem esta' no real - nada de dado de treino nele.
        if not permitido(t.get("slug"), request.path):
            g.start_time = time.perf_counter()  # o log do after_request conta com ele
            if request.path.startswith("/api") or request.method != "GET":
                return jsonify({"error": "Modo treino: esta tela não faz parte da trilha. "
                                         "Saia do treino para usar o sistema.", "treino": True}), 403
            return redirect(_pagina(t.get("slug")))

    @app.teardown_request
    def _desligar_treino(_exc=None):
        from flask import g
        token = g.pop("_treino_token", None)
        if token is not None:
            db.session.remove()
            TREINO_ENGINE.reset(token)
        token_slug = g.pop("_treino_slug_token", None)
        if token_slug is not None:
            TREINO_SLUG.reset(token_slug)

    @app.context_processor
    def _menu_treinamentos():
        if "username" not in session:
            return {"pode_gerir_treinamentos": False}
        try:
            from .services import bia_trilha_service
            return {"pode_gerir_treinamentos": any(bia_trilha_service.pode_gerir(t)
                                                   for t in bia_trilha_service.trilhas().values())}
        except Exception:
            return {"pode_gerir_treinamentos": False}

    @app.context_processor
    def _treino_na_tela():
        slug = slug_ativo()
        if not slug:
            return {"treino_slug": None, "treino_titulo": None, "treino_inicio": None}
        from .services import bia_trilha_service
        t = bia_trilha_service.trilha(slug) or {}
        return {"treino_slug": slug, "treino_titulo": t.get("titulo", slug),
                "treino_inicio": int((session.get("treino") or {}).get("inicio") or 0)}
