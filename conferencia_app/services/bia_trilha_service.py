"""Trilhas de aprendizado da Bia (pedido de 11/12/2026).

A Bia treina quem chega: guia na propria tela, passo a passo, num modo
treino que nao grava nada, e fecha com um quiz. Passou, fica registrado
como treinamento (BiaTrilhaRegistro). A gestao pode exigir a trilha para
liberar a tela de verdade (BiaTrilhaExigencia - desligada por padrao) e
registrar como treinado quem ja' trabalhava antes, com o motivo.

Cada trilha e' um JSON em conferencia_app/data/bia_trilhas/ (versionado):
  slug, versao, titulo, resumo, palavras (para a Bia achar pelo chat),
  permissoes (quem pode fazer: qualquer uma), gestao_permissao (quem ve a
  equipe e liga a exigencia), pagina (tela em modo treino), pagina_real e
  passos [{alvo (CSS), titulo, texto, avanca}], quiz [{pergunta, opcoes,
  certa, explicacao}]. O "avanca" e' lido por static/js/bia_trilha.js:
  ok | clique | visivel | sumiu | texto | contagem | pagina.
  modo: "tela" (a propria pagina imita o servidor - inventario geral) ou
  "base" (padrao): as telas reais numa base de treino da pessoa, semeada
  por services/treino_sementes.py (ver conferencia_app/treino.py).
O gabarito do quiz nunca vai ao navegador: a correcao e' aqui.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..extensions import db
from ..models import BiaTrilhaExigencia as Exigencia, BiaTrilhaRegistro as Registro
from ..tempo import agora_br

PASTA = Path(__file__).resolve().parent.parent / "data" / "bia_trilhas"

_cache: dict = {"mtimes": None, "trilhas": {}}


def trilhas() -> dict[str, dict]:
    arquivos = sorted(PASTA.glob("*.json"))
    mtimes = tuple((str(p), p.stat().st_mtime) for p in arquivos)
    if _cache["mtimes"] != mtimes:
        lidas = {}
        for p in arquivos:
            dados = json.loads(p.read_text(encoding="utf-8"))
            lidas[dados["slug"]] = dados
        _cache.update(mtimes=mtimes, trilhas=lidas)
    return _cache["trilhas"]


def trilha(slug) -> dict | None:
    return trilhas().get(str(slug or ""))


def _pode_padrao(permissao: str) -> bool:
    from ..auth import has_permission, is_admin_session
    return is_admin_session() or has_permission(permissao)


def pode_fazer(t: dict, pode=None) -> bool:
    pode = pode or _pode_padrao
    return not t.get("permissoes") or any(pode(p) for p in t["permissoes"])


def pode_gerir(t: dict, pode=None) -> bool:
    pode = pode or _pode_padrao
    return pode(t.get("gestao_permissao") or "__admin__")


def publica(t: dict) -> dict:
    """O que o navegador recebe: tudo, menos o gabarito."""
    return {**{k: v for k, v in t.items() if k != "quiz"},
            "quiz": [{"pergunta": q["pergunta"], "opcoes": q["opcoes"]} for q in t.get("quiz", [])]}


def _mesmo(a, b) -> bool:
    return str(a or "").strip().upper() == str(b or "").strip().upper()


def registros(slug: str, username: str | None = None) -> list[Registro]:
    q = Registro.query.filter(Registro.trilha == slug)
    if username:
        q = q.filter(db.func.upper(Registro.username) == str(username).strip().upper())
    return q.order_by(Registro.registrado_em.desc(), Registro.id.desc()).all()


def treinado(slug: str, username: str) -> Registro | None:
    return next((r for r in registros(slug, username) if r.aprovado), None)


def concluir(slug: str, username: str, respostas) -> dict:
    """Corrige o quiz e registra a tentativa. Aprovado = acertou todas."""
    t = trilha(slug)
    if not t:
        raise ValueError("Trilha não encontrada.")
    quiz = t.get("quiz", [])
    if not isinstance(respostas, list) or len(respostas) != len(quiz):
        raise ValueError("Responda todas as perguntas.")
    correcao = []
    for q, r in zip(quiz, respostas):
        try:
            escolhida = int(r)
        except (TypeError, ValueError):
            escolhida = -1
        correcao.append({"certa": q["certa"], "acertou": escolhida == q["certa"], "explicacao": q.get("explicacao", "")})
    acertos = sum(1 for c in correcao if c["acertou"])
    aprovado = acertos == len(quiz)
    db.session.add(Registro(username=username, trilha=slug, versao=int(t.get("versao") or 1), tipo="concluida",
                            acertos=acertos, total=len(quiz), aprovado=aprovado, registrado_por=username,
                            registrado_em=agora_br()))
    db.session.commit()
    return {"aprovado": aprovado, "acertos": acertos, "total": len(quiz), "correcao": correcao}


def dispensar(slug: str, username, motivo, por: str) -> Registro:
    """Gestao registra como treinado quem ja' trabalhava (sem fazer a trilha)."""
    t = trilha(slug)
    if not t:
        raise ValueError("Trilha não encontrada.")
    username, motivo = str(username or "").strip(), str(motivo or "").strip()
    if not username:
        raise ValueError("Escolha a pessoa.")
    if not motivo:
        raise ValueError("Informe o motivo (ex.: já faz a contagem desde 2025).")
    if treinado(slug, username):
        raise ValueError(f"{username} já está registrado como treinado.")
    r = Registro(username=username, trilha=slug, versao=int(t.get("versao") or 1), tipo="dispensa", aprovado=True,
                 motivo=motivo[:300], registrado_por=por, registrado_em=agora_br())
    db.session.add(r)
    db.session.commit()
    return r


def exigida(slug: str) -> bool:
    e = Exigencia.query.filter_by(trilha=slug).first()
    return bool(e and e.ligado)


def exigir(slug: str, ligado: bool, por: str) -> None:
    if not trilha(slug):
        raise ValueError("Trilha não encontrada.")
    e = Exigencia.query.filter_by(trilha=slug).first() or Exigencia(trilha=slug)
    e.ligado, e.atualizado_por, e.atualizado_em = bool(ligado), por, agora_br()
    db.session.add(e)
    db.session.commit()


def pendente(slug: str, username: str, admin: bool = False) -> dict | None:
    """Bloqueio da tela real: exigencia ligada e a pessoa sem treinamento.
    Admin nunca fica bloqueado; no treino tambem nao (e' o treino)."""
    from .. import treino
    if admin or treino.ativo() or not exigida(slug) or treinado(slug, username):
        return None
    t = trilha(slug) or {}
    return {"slug": slug, "titulo": t.get("titulo", slug), "link": _link(t),
            "mensagem": f"Antes de operar esta tela, faça o treinamento \"{t.get('titulo', slug)}\" com a Bia "
                        "(leva poucos minutos e não grava nada). A gestão exige o treinamento."}


def _link(t: dict) -> str:
    if t.get("modo", "base") == "base":
        return f"/treino/{t['slug']}"
    pagina = t.get("pagina") or "/"
    return f"{pagina}{'&' if '?' in pagina else '?'}trilha={t['slug']}"


def equipe(slug: str, usuarios: list[str]) -> list[dict]:
    """Situacao de cada pessoa que pode fazer a trilha."""
    por_usuario: dict[str, list[Registro]] = {}
    for r in registros(slug):
        por_usuario.setdefault(r.username.upper(), []).append(r)
    linhas = []
    for u in usuarios:
        hist = por_usuario.get(u.upper(), [])
        ok = next((r for r in hist if r.aprovado), None)
        ultima = hist[0] if hist else None
        linhas.append({
            "usuario": u,
            "situacao": ("Dispensado" if ok and ok.tipo == "dispensa" else "Treinado") if ok
            else ("Tentou, não passou no quiz" if ultima else "Pendente"),
            "em": (ok or ultima).registrado_em.strftime("%d/%m/%Y %H:%M") if (ok or ultima) else None,
            "por": ok.registrado_por if ok and ok.tipo == "dispensa" else None,
            "motivo": ok.motivo if ok else None,
            "acertos": f"{ultima.acertos}/{ultima.total}" if ultima and ultima.total else None,
            "tentativas": sum(1 for r in hist if r.tipo == "concluida"),
        })
    return linhas


# ── Chat: "Bia, me treina no inventario geral" ──────────────────────────
_PEDIDO = re.compile(r"\b(trein|trilha|tutorial|me ensin|me ensen|aprender a|me guia|me guie|capacita)", re.IGNORECASE)


def interpretar(pergunta: str, pode=None) -> dict | None:
    """Pedido de treinamento no chat: devolve a resposta com o botao da
    trilha. None quando a frase nao e' um pedido de treino."""
    from .bia_conhecimento_service import _sem_acento
    q = _sem_acento(pergunta or "")
    if not _PEDIDO.search(q):
        return None
    disponiveis = [t for t in trilhas().values() if pode_fazer(t, pode)]
    if not disponiveis:
        return {"resposta": "Ainda não tenho uma trilha de treinamento para as telas que você acessa. "
                            "Mas pode me perguntar como fazer qualquer coisa que eu explico! 😊", "pendencias": []}
    pontos = [(sum(1 for p in t.get("palavras", []) if _sem_acento(p) in q), t) for t in disponiveis]
    pontos.sort(key=lambda x: x[0], reverse=True)
    melhor, t = pontos[0]
    if melhor == 0 and len(disponiveis) > 1:
        nomes = "\n".join(f"• {x['titulo']} — {x['resumo']}" for x in disponiveis)
        return {"resposta": f"Tenho estas trilhas de treinamento para você:\n{nomes}\n\nMe diga qual quer fazer "
                            "(ex.: \"me treina em " + disponiveis[0]["titulo"].lower() + "\").", "pendencias": []}
    return {"resposta": f"Bora! 🎓 A trilha \"{t['titulo']}\": {t['resumo']}\n\nEu te guio na própria tela, passo a "
                        "passo, e no fim tem umas perguntas rápidas. Passou, fica registrado como treinamento.",
            "pendencias": [], "link": _link(t), "link_rotulo": f"Começar treinamento: {t['titulo']}"}
