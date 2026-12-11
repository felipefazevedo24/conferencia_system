/* Trilha de aprendizado da Bia (11/12/2026): guia na propria tela.
 *
 * Abre com ?trilha=<slug> na URL (o botao da Bia no chat leva pra pagina em
 * modo treino com esse parametro). Le a trilha em /api/bia/trilhas/<slug>,
 * destaca o elemento de cada passo e so' avanca quando a pessoa faz o passo:
 *   ok        botao "Entendi"
 *   clique    clicou no alvo
 *   visivel   o seletor apareceu na tela
 *   sumiu     o seletor saiu da tela
 *   texto     o seletor contem o texto (ou, com "ausente", deixou de conter)
 *   contagem  ha' pelo menos "minimo" (ou no maximo "maximo") elementos do seletor
 *   pagina    a pessoa chegou na tela (regex no caminho da URL)
 *   valor     o campo foi preenchido (ou tem exatamente "igual")
 * Trilha "base" (modo treino na base de treino, varias telas): o passo fica
 * guardado na aba do navegador e a trilha continua na tela seguinte,
 * enquanto o treino estiver ligado (window.SYNC_TREINO).
 * No fim, o quiz: a correcao e o registro do treinamento sao do servidor.
 * Nao depende de nada da tela - serve pra trilha de qualquer modulo.
 */
(function () {
    const GUARDA = "bia-trilha-passo";
    const daUrl = new URLSearchParams(location.search).get("trilha");
    let salvo = null;
    try { salvo = JSON.parse(sessionStorage.getItem(GUARDA) || "null"); } catch (_) { salvo = null; }
    // Treino na base de treino ligado: a trilha e' a dele (a tela pode ter
    // reescrito a URL e apagado o ?trilha=). Fora do treino, so' com ?trilha=.
    const slug = window.SYNC_TREINO || daUrl;
    if (!slug) { try { sessionStorage.removeItem(GUARDA); } catch (_) { /* sem storage */ } return; }
    const inicio = window.SYNC_TREINO ? window.SYNC_TREINO_INICIO : null;
    // Continua do passo guardado so' se for o MESMO treino (mesmo inicio);
    // comecar de novo pela Bia zera a trilha.
    const continua = salvo && salvo.slug === slug && (inicio ? salvo.inicio === inicio : !daUrl);
    const guardar = () => { try { sessionStorage.setItem(GUARDA, JSON.stringify({ slug, passo, inicio })); } catch (_) { /* sem storage */ } };

    const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    const visivel = (el) => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== "hidden";
    const achar = (sel) => [...document.querySelectorAll(sel)].find(visivel) || null;

    let trilha = null, passo = 0, timer = null, clicouAlvo = false, avancando = null;

    const estilo = document.createElement("style");
    estilo.textContent = `
        .btr-anel { position: fixed; z-index: 12000; pointer-events: none; border: 3px solid #f59e0b; border-radius: 10px;
            box-shadow: 0 0 0 9999px rgba(3, 12, 24, .28), 0 0 0 6px rgba(245, 158, 11, .35); transition: all .18s ease; display: none; }
        .btr-balao { position: fixed; z-index: 12001; width: min(360px, calc(100vw - 24px)); background: #fff; color: #0f172a;
            border-radius: 14px; box-shadow: 0 18px 40px rgba(3, 12, 24, .28); border: 1px solid #e2e8f0; padding: 14px 16px; font-size: 14px; }
        .btr-balao h4 { margin: 0 0 6px; font-size: 15px; display: flex; gap: 8px; align-items: center; }
        .btr-balao h4 img { width: 26px; height: 26px; border-radius: 50%; }
        .btr-balao p { margin: 0 0 10px; line-height: 1.45; }
        .btr-pe { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 12px; color: #64748b; }
        .btr-pe button { border: 0; border-radius: 8px; padding: 7px 12px; font-weight: 700; cursor: pointer; }
        .btr-ok { background: #1b3b6f; color: #fff; }
        .btr-sair { background: transparent; color: #64748b; text-decoration: underline; padding: 7px 4px !important; }
        .btr-dica { font-size: 12px; color: #b45309; font-weight: 600; }
        .btr-quiz { position: fixed; inset: 0; z-index: 12002; background: rgba(3, 12, 24, .55); display: flex; align-items: flex-start;
            justify-content: center; padding: 6vh 14px; overflow: auto; }
        .btr-quiz .btr-caixa { background: #fff; border-radius: 14px; width: min(620px, 100%); padding: 18px 20px; }
        .btr-quiz fieldset { border: 1px solid #e2e8f0; border-radius: 10px; margin: 0 0 12px; padding: 10px 12px; }
        .btr-quiz legend { font-weight: 700; font-size: 14px; padding: 0 4px; }
        .btr-quiz label { display: flex; gap: 8px; align-items: flex-start; font-size: 14px; margin: 6px 0; cursor: pointer; }
        .btr-certo { color: #15803d; font-size: 13px; } .btr-errado { color: #b91c1c; font-size: 13px; }
    `;
    document.head.appendChild(estilo);
    const anel = document.createElement("div"); anel.className = "btr-anel";
    const balao = document.createElement("div"); balao.className = "btr-balao";
    document.body.append(anel, balao);

    function sair(destino) {
        clearInterval(timer);
        try { sessionStorage.removeItem(GUARDA); } catch (_) { /* sem storage */ }
        anel.remove(); balao.remove();
        const q = document.querySelector(".btr-quiz"); if (q) q.remove();
        const base = trilha && trilha.modo !== "tela";
        location.href = destino || (base ? "/treino/sair" : (trilha && trilha.pagina_real) || "/");
    }

    // <dialog> aberto com showModal fica na "camada de cima" do navegador,
    // acima de qualquer z-index: o balao precisa morar dentro dele.
    function hospedar(alvo) {
        const abertos = [...document.querySelectorAll("dialog[open]")];
        const host = (alvo && alvo.closest("dialog[open]")) || abertos[abertos.length - 1] || document.body;
        if (balao.parentElement !== host) host.append(anel, balao);
    }

    function posicionar(alvo) {
        hospedar(alvo);
        if (!alvo) {
            anel.style.display = "none";
            balao.style.left = "50%"; balao.style.top = "50%"; balao.style.transform = "translate(-50%, -50%)";
            return;
        }
        const r = alvo.getBoundingClientRect();
        if (r.top < 60 || r.bottom > innerHeight - 60) alvo.scrollIntoView({ block: "center" });
        const rr = alvo.getBoundingClientRect();
        Object.assign(anel.style, { display: "block", left: `${rr.left - 6}px`, top: `${rr.top - 6}px`, width: `${rr.width + 12}px`, height: `${rr.height + 12}px` });
        balao.style.transform = "none";
        const alto = balao.offsetHeight || 160, largo = balao.offsetWidth || 340;
        const abaixo = rr.bottom + 14 + alto < innerHeight;
        balao.style.top = `${Math.max(8, abaixo ? rr.bottom + 14 : rr.top - 14 - alto)}px`;
        balao.style.left = `${Math.min(Math.max(8, rr.left), innerWidth - largo - 8)}px`;
    }

    function cumprido(a) {
        if (!a || a.tipo === "ok") return false;
        if (a.tipo === "clique") return clicouAlvo;
        if (a.tipo === "visivel") return !!achar(a.seletor);
        if (a.tipo === "sumiu") return !achar(a.seletor);
        if (a.tipo === "texto") {
            const el = achar(a.seletor);
            const tem = !!el && el.textContent.toUpperCase().includes(String(a.contem).toUpperCase());
            return a.ausente ? !tem : tem;
        }
        if (a.tipo === "contagem") {
            const n = document.querySelectorAll(a.seletor).length;
            return a.maximo != null ? n <= a.maximo : n >= (a.minimo || 1);
        }
        if (a.tipo === "pagina") return new RegExp(a.caminho).test(location.pathname + location.search);
        if (a.tipo === "valor") {
            const el = achar(a.seletor);
            const v = el ? String(el.value || "").trim() : "";
            return a.igual != null ? v.replace(",", ".") === String(a.igual) : v !== "";
        }
        return false;
    }

    function desenhar() {
        const p = trilha.passos[passo];
        const manual = !p.avanca || p.avanca.tipo === "ok";
        balao.innerHTML = `<h4><img src="/static/img/bia.png?v=1" alt="">${esc(p.titulo || trilha.titulo)}</h4>
            <p>${esc(p.texto)}</p>
            <div class="btr-pe"><span>Passo ${passo + 1} de ${trilha.passos.length}</span>
                <span>${manual ? "" : '<span class="btr-dica">Faça na tela para continuar</span>'}
                <button type="button" class="btr-sair" data-btr-sair>Sair do treino</button>
                ${manual ? '<button type="button" class="btr-ok" data-btr-ok>Entendi</button>' : ""}</span></div>`;
    }

    function irPara(n) {
        passo = n; clicouAlvo = false;
        guardar();
        if (passo >= trilha.passos.length) { quiz(); return; }
        desenhar();
        tique();
    }

    function tique() {
        if (!trilha || passo >= trilha.passos.length) return;
        const p = trilha.passos[passo];
        posicionar(p.alvo ? achar(p.alvo) : null);
        // Um avanco por passo: o tique roda a cada 300 ms e, sem a trava, o
        // mesmo passo cumprido agendava dois avancos (pulava o seguinte).
        if (avancando === null && cumprido(p.avanca)) {
            avancando = passo;
            setTimeout(() => { const de = avancando; avancando = null; if (de === passo) irPara(passo + 1); }, 250);
        }
    }

    document.addEventListener("click", (e) => {
        if (e.target.closest("[data-btr-sair]")) { sair(); return; }
        if (e.target.closest("[data-btr-ok]")) { irPara(passo + 1); return; }
        const p = trilha && trilha.passos[passo];
        if (p && p.alvo && e.target.closest(p.alvo)) clicouAlvo = true;
    }, true);

    function quiz() {
        clearInterval(timer);
        anel.style.display = "none"; balao.style.display = "none";
        const caixa = document.createElement("div");
        caixa.className = "btr-quiz";
        caixa.innerHTML = `<form class="btr-caixa">
            <h3 style="margin:0 0 4px;">🎓 ${esc(trilha.titulo)} — perguntas rápidas</h3>
            <p style="margin:0 0 14px;color:#64748b;font-size:13px;">Acerte todas para registrar o treinamento.</p>
            ${trilha.quiz.map((q, i) => `<fieldset data-q="${i}"><legend>${i + 1}. ${esc(q.pergunta)}</legend>
                ${q.opcoes.map((o, j) => `<label><input type="radio" name="q${i}" value="${j}"> <span>${esc(o)}</span></label>`).join("")}
                <div class="btr-res"></div></fieldset>`).join("")}
            <div class="btr-pe"><button type="button" class="btr-sair" data-btr-sair>Sair do treino</button>
                <span id="btr-resultado" style="font-weight:700;"></span>
                <button type="submit" class="btr-ok">Enviar respostas</button></div></form>`;
        document.body.appendChild(caixa);
        caixa.querySelector("form").addEventListener("submit", async (e) => {
            e.preventDefault();
            const respostas = trilha.quiz.map((_, i) => { const m = caixa.querySelector(`input[name=q${i}]:checked`); return m ? Number(m.value) : null; });
            if (respostas.some((r) => r === null)) { caixa.querySelector("#btr-resultado").textContent = "Responda todas as perguntas."; return; }
            let d;
            try {
                const r = await fetch(`/api/bia/trilhas/${encodeURIComponent(slug)}/concluir`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ respostas }) });
                d = await r.json();
                if (!r.ok) throw new Error(d.error || "Erro ao registrar.");
            } catch (err) { caixa.querySelector("#btr-resultado").textContent = err.message; return; }
            d.correcao.forEach((c, i) => {
                caixa.querySelector(`[data-q="${i}"] .btr-res`).innerHTML = c.acertou
                    ? `<div class="btr-certo">✔ Certo. ${esc(c.explicacao)}</div>` : `<div class="btr-errado">✘ ${esc(c.explicacao)}</div>`;
            });
            const pe = caixa.querySelector(".btr-pe");
            if (d.aprovado) {
                pe.innerHTML = `<span class="btr-certo" style="font-size:14px;font-weight:700;">Parabéns! ${d.acertos}/${d.total} — treinamento registrado ✅</span>
                    <button type="button" class="btr-ok" data-btr-sair>Ir para a tela de verdade</button>`;
            } else {
                caixa.querySelector("#btr-resultado").textContent = `${d.acertos}/${d.total} — revise as explicações e tente de novo.`;
            }
        });
    }

    fetch(`/api/bia/trilhas/${encodeURIComponent(slug)}`).then((r) => (r.ok ? r.json() : null)).then((t) => {
        if (!t) { balao.remove(); anel.remove(); return; }
        trilha = t;
        // Mesma trilha de antes (trocou de tela): continua do passo guardado.
        irPara(continua ? Math.min(salvo.passo, t.passos.length) : 0);
        timer = setInterval(tique, 300);
        addEventListener("resize", tique);
    });
})();
