"""Base de conhecimento da Bia com busca - RAG lexical (11/12/2026).

Antes, a base inteira ia no prompt e, acima de 24 mil caracteres, o meio era
cortado sem aviso. Agora a base e' quebrada em trechos (secoes "## " dos
.md) e, a cada pergunta, vao so' os trechos mais proximos (BM25), mais o
nucleo fixo (quem e' a Bia, a empresa).

Fontes:
  - conferencia_app/data/bia_conhecimento.md - geral (todos veem);
  - conferencia_app/data/bia/*.md - um por modulo. A 1a linha
    "<!-- permissoes: A, B -->" diz quem ve: quem tem QUALQUER uma delas
    (admin ve tudo). Sem a linha, todos;
  - instance/bia_conhecimento_extra.md - o que a equipe ensinou pela Bia
    (cada linha "- [...]" e' um trecho; todos veem).

Sem embeddings por enquanto: o PythonAnywhere nao tem banco vetorial e a
busca por palavras resolve a base de procedimentos. Se nao bastar, a Fase 2
troca o _pontuar por busca hibrida (palavras + vetores).
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

_BASE = Path(__file__).resolve().parent.parent.parent
GERAL = _BASE / "conferencia_app" / "data" / "bia_conhecimento.md"
PASTA_MODULOS = _BASE / "conferencia_app" / "data" / "bia"
APRENDIDA = _BASE / "instance" / "bia_conhecimento_extra.md"

# Sempre no prompt, qualquer que seja a pergunta (titulos normalizados).
NUCLEO = ("sobre a empresa", "como a bia ajuda", "alcance da bia")
MAX_TRECHOS = 6
MAX_CHARS = 9000
TAMANHO_TRECHO = 1800  # secao maior que isso e' quebrada por paragrafo

_STOP = set("""a o e as os um uma uns umas de do da dos das no na nos nas em por para pra pro com sem sob
ao aos à às que qual quais quem como onde quando porque pq se ser esta esse essa isso isto aquilo ele ela eles
elas eu voce voces nos me te lhe meu minha seu sua tem ter tenho ha foi era sao estao esta estou vai vou
fazer faco faz ja nao sim mais menos muito pouco tudo todo toda todos todas ou mas tambem entao ate sobre
bia oi ola bom boa dia tarde noite favor obrigado obrigada preciso quero saber gostaria pode podes consigo""".split())

_PERM_RE = re.compile(r"<!--\s*permissoes:\s*(.*?)\s*-->", re.IGNORECASE)


@dataclass
class Trecho:
    fonte: str
    titulo: str
    texto: str
    permissoes: tuple[str, ...] = ()
    termos: Counter = field(default_factory=Counter)
    tamanho: int = 0


def _sem_acento(texto: str) -> str:
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii").lower()


def _radical(t: str) -> str:
    """Radical bem simples pro portugues: o bastante para "contagens" achar
    "contagem" e "ajustes" achar "ajuste"."""
    for fim, troca in (("coes", "cao"), ("oes", "ao"), ("aes", "ao"), ("ais", "al"), ("eis", "el"),
                       ("ns", "m"), ("res", "r"), ("es", "e"), ("s", "")):
        if len(t) > 4 and t.endswith(fim):
            return t[: -len(fim)] + troca
    return t


def termos(texto: str) -> list[str]:
    return [_radical(t) for t in re.findall(r"[a-z0-9]+", _sem_acento(texto)) if len(t) > 1 and t not in _STOP]


def _quebrar(titulo: str, corpo: str) -> list[tuple[str, str]]:
    if len(corpo) <= TAMANHO_TRECHO:
        return [(titulo, corpo)]
    partes, atual = [], ""
    for paragrafo in re.split(r"\n\s*\n", corpo):
        if atual and len(atual) + len(paragrafo) > TAMANHO_TRECHO:
            partes.append(atual)
            atual = ""
        atual = f"{atual}\n\n{paragrafo}" if atual else paragrafo
    if atual:
        partes.append(atual)
    return [(titulo if i == 0 else f"{titulo} (cont.)", p) for i, p in enumerate(partes)]


def _trechos_md(path: Path, fonte: str) -> list[Trecho]:
    try:
        texto = path.read_text(encoding="utf-8")
    except OSError:
        return []
    m = _PERM_RE.search(texto.split("\n", 1)[0])
    permissoes = tuple(p.strip() for p in m.group(1).split(",") if p.strip()) if m else ()
    titulo_doc = next((l[2:].strip() for l in texto.splitlines() if l.startswith("# ")), fonte)
    trechos = []
    for bloco in re.split(r"\n(?=## )", texto):
        bloco = bloco.strip()
        if not bloco.startswith("## "):
            continue
        cab, _, corpo = bloco.partition("\n")
        for titulo, parte in _quebrar(f"{titulo_doc} > {cab[3:].strip()}", corpo.strip()):
            trechos.append(Trecho(fonte=fonte, titulo=titulo, texto=parte, permissoes=permissoes))
    return trechos


def _trechos_aprendidos() -> list[Trecho]:
    try:
        linhas = APRENDIDA.read_text(encoding="utf-8").splitlines() if APRENDIDA.exists() else []
    except OSError:
        return []
    return [Trecho(fonte="aprendido", titulo="Aprendido com a equipe", texto=l[2:].strip())
            for l in linhas if l.startswith("- ")]


def _arquivos() -> list[Path]:
    return [GERAL, *sorted(PASTA_MODULOS.glob("*.md")), APRENDIDA]


def _mtimes() -> tuple:
    def m(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0
    return tuple((str(p), m(p)) for p in _arquivos())


_indice: dict = {"mtimes": None, "trechos": [], "df": Counter(), "media": 1.0}


def indice() -> dict:
    """Trechos + estatisticas do BM25, refeitos so' quando um arquivo muda."""
    mt = _mtimes()
    if _indice["mtimes"] == mt:
        return _indice
    trechos = _trechos_md(GERAL, "geral")
    for path in sorted(PASTA_MODULOS.glob("*.md")):
        trechos += _trechos_md(path, path.stem)
    trechos += _trechos_aprendidos()
    df: Counter = Counter()
    for t in trechos:
        # O titulo conta em dobro: "Ajuste de Estoque (etapas)" e' o assunto do trecho.
        t.termos = Counter(termos(t.texto)) + Counter(termos(t.titulo) * 2)
        t.tamanho = sum(t.termos.values()) or 1
        df.update(set(t.termos))
    _indice.update(mtimes=mt, trechos=trechos, df=df,
                   media=(sum(t.tamanho for t in trechos) / len(trechos)) if trechos else 1.0)
    return _indice


def _pode_padrao(permissao: str) -> bool:
    try:
        from flask import has_request_context
        if not has_request_context():
            return True  # script/rotina: sem usuario, sem filtro
        from ..auth import has_permission, is_admin_session
        return is_admin_session() or has_permission(permissao)
    except Exception:
        return False


def visivel(trecho: Trecho, pode=None) -> bool:
    pode = pode or _pode_padrao
    return not trecho.permissoes or any(pode(p) for p in trecho.permissoes)


def _nucleo(trecho: Trecho) -> bool:
    titulo = _sem_acento(trecho.titulo.split(">")[-1]).strip()
    return trecho.fonte == "geral" and any(titulo.startswith(n) for n in NUCLEO)


def buscar(consulta: str, pode=None, limite: int = MAX_TRECHOS) -> list[tuple[float, Trecho]]:
    """Os trechos mais proximos da consulta que a pessoa pode ver (BM25)."""
    idx = indice()
    q = set(termos(consulta))
    if not q:
        return []
    n, k1, b = len(idx["trechos"]), 1.5, 0.75
    resultado = []
    for t in idx["trechos"]:
        if _nucleo(t) or not visivel(t, pode):
            continue
        score = 0.0
        for termo in q:
            f = t.termos.get(termo)
            if not f:
                continue
            idf = math.log(1 + (n - idx["df"][termo] + 0.5) / (idx["df"][termo] + 0.5))
            score += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * t.tamanho / idx["media"]))
        if score > 0:
            resultado.append((score, t))
    resultado.sort(key=lambda x: x[0], reverse=True)
    return resultado[:limite]


def contexto(pergunta: str, historico=None, pode=None) -> str:
    """Texto que vai no prompt: nucleo + trechos achados. A pergunta anterior
    do usuario entra na busca ("e no Comex?" depende do que veio antes)."""
    anteriores = [str(m.get("content") or m.get("texto") or "") for m in (historico or [])[-4:]
                  if isinstance(m, dict) and str(m.get("role") or m.get("autor") or "").lower() in ("user", "usuario", "operador", "eu")]
    consulta = " ".join([pergunta, *anteriores[-1:]])
    idx = indice()
    partes = [f"### {t.titulo}\n{t.texto}" for t in idx["trechos"] if _nucleo(t)]
    usados = 0
    achados = buscar(consulta, pode)
    for _, t in achados:
        bloco = f"### {t.titulo}\n{t.texto}"
        if usados + len(bloco) > MAX_CHARS:
            break
        partes.append(bloco)
        usados += len(bloco)
    if not achados:
        partes.append("(Nenhum trecho da base trata desta pergunta. Se for sobre um procedimento, diga que não "
                      "tem essa informação e indique a tela ou o setor; não invente.)")
    return "\n\n".join(partes)
