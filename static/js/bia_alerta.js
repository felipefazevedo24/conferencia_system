/* Alertas de tela cheia da Bia (regra em services/bia_alerta_service.py).
 *
 * Só é carregado (base.html) para quem assina algum alerta. Consulta a cada
 * 30 s e quando a aba volta a ficar visível. Enquanto houver alerta sem
 * "Ciente": tela cheia, bipe repetido, título da aba piscando e notificação
 * do sistema quando o Sync está em segundo plano. Sem alert/confirm nativo.
 */
(() => {
    const API = "/api/bia/alertas";
    const INTERVALO = 30 * 1000;
    const BIPE_CADA = 5 * 1000;

    let atuais = [];
    let timerBipe = null;
    let timerTitulo = null;
    const tituloOriginal = document.title;
    const notificados = new Set();

    const esc = (v) => String(v == null ? "" : v)
        .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    const num = (v) => Number(v || 0).toLocaleString("pt-BR", { maximumFractionDigits: 3 });

    // ---------- som: WebAudio, sem arquivo. O navegador só libera o áudio
    // depois de algum clique/tecla na página, então destravamos no primeiro.
    let audio = null;
    function destravarAudio() {
        try {
            audio = audio || new (window.AudioContext || window.webkitAudioContext)();
            if (audio.state === "suspended") audio.resume();
        } catch (_) { /* sem áudio */ }
    }
    ["pointerdown", "keydown"].forEach((ev) => window.addEventListener(ev, destravarAudio, { once: true, capture: true }));

    function bipe() {
        if (!audio || audio.state !== "running") return;
        const t0 = audio.currentTime;
        [0, 0.22, 0.44].forEach((d, i) => {
            const osc = audio.createOscillator();
            const g = audio.createGain();
            osc.type = "square";
            osc.frequency.value = i === 2 ? 1175 : 880;
            g.gain.setValueAtTime(0.0001, t0 + d);
            g.gain.exponentialRampToValueAtTime(0.25, t0 + d + 0.02);
            g.gain.exponentialRampToValueAtTime(0.0001, t0 + d + 0.18);
            osc.connect(g).connect(audio.destination);
            osc.start(t0 + d);
            osc.stop(t0 + d + 0.2);
        });
    }

    // ---------- tela
    const raiz = document.createElement("div");
    raiz.className = "bia-al";
    raiz.hidden = true;
    raiz.setAttribute("role", "alertdialog");
    raiz.setAttribute("aria-modal", "true");
    raiz.setAttribute("aria-labelledby", "bia-al-titulo");
    document.body.appendChild(raiz);

    function render() {
        const n = atuais.length;
        const titulo = n === 1 ? atuais[0].titulo : `${n} NFs lançadas`;
        const link = atuais[0].link || "/";
        const pedirNotif = "Notification" in window && Notification.permission === "default";
        raiz.innerHTML = `
            <div class="bia-al__card">
                <div class="bia-al__topo">
                    <span class="bia-al__sino" aria-hidden="true">🔔</span>
                    <div><small>BIA · MATERIAL LIBERADO PARA ENDEREÇAR</small><h2 id="bia-al-titulo">${esc(titulo)}</h2></div>
                </div>
                <div class="bia-al__corpo">
                    ${atuais.map((a) => `
                        <section class="bia-al__nf">
                            ${n > 1 ? `<h3>${esc(a.titulo)}</h3>` : ""}
                            <p>${esc(a.texto)}${a.quando ? " · " + esc(a.quando) : ""}</p>
                            <table class="bia-al__itens"><tbody>
                                ${(a.itens || []).map((i) => `<tr><td>${esc(i.sku)}</td><td>${esc(i.descricao)}</td><td>${num(i.quantidade)} ${esc(i.unidade)}</td></tr>`).join("")}
                            </tbody></table>
                        </section>`).join("")}
                </div>
                <div class="bia-al__rodape">
                    ${pedirNotif ? '<button type="button" class="bia-al__notif" data-acao="notif">Avisar também fora do Sync</button>' : ""}
                    <div class="bia-al__acoes">
                        <button type="button" class="bia-al__ciente" data-acao="ciente">Ciente</button>
                        <a class="bia-al__btn bia-al__ir" href="${esc(link)}" data-acao="ir">Ir endereçar →</a>
                    </div>
                </div>
            </div>`;
    }

    function mostrar() {
        render();
        const estavaOculto = raiz.hidden;
        raiz.hidden = false;
        if (estavaOculto) raiz.querySelector('[data-acao="ir"]').focus();
        if (!timerBipe) { bipe(); timerBipe = setInterval(bipe, BIPE_CADA); }
        if (!timerTitulo) {
            let alterna = false;
            timerTitulo = setInterval(() => {
                alterna = !alterna;
                document.title = alterna ? `🔔 ${atuais.length > 1 ? atuais.length + " NFs liberadas" : "NF liberada"}!` : tituloOriginal;
            }, 1000);
        }
        notificarSistema();
    }

    function esconder() {
        raiz.hidden = true;
        raiz.innerHTML = "";
        clearInterval(timerBipe); timerBipe = null;
        clearInterval(timerTitulo); timerTitulo = null;
        document.title = tituloOriginal;
    }

    function notificarSistema() {
        if (!("Notification" in window) || Notification.permission !== "granted") return;
        if (!document.hidden) return;
        atuais.forEach((a) => {
            if (notificados.has(a.id)) return;
            notificados.add(a.id);
            try {
                const n = new Notification(`🔔 ${a.titulo}`, {
                    body: a.texto, tag: `bia-alerta-${a.id}`, requireInteraction: true,
                    icon: "/static/img/bia.png?v=1",
                });
                n.onclick = () => { window.focus(); n.close(); };
            } catch (_) { /* navegador sem suporte */ }
        });
    }

    async function ciente() {
        const ids = atuais.map((a) => a.id);
        atuais = [];
        esconder();
        try {
            await fetch(`${API}/ciente`, {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ ids }), keepalive: true,
            });
        } catch (_) { /* volta na próxima consulta */ }
    }

    raiz.addEventListener("click", (e) => {
        const alvo = e.target.closest("[data-acao]");
        if (!alvo) return;
        const acao = alvo.dataset.acao;
        if (acao === "ciente") ciente();
        if (acao === "ir") ciente(); // segue o link normalmente
        if (acao === "notif" && "Notification" in window) {
            Notification.requestPermission().then(() => render());
        }
    });
    // Esc não fecha: o alerta só sai com "Ciente".
    raiz.addEventListener("keydown", (e) => { if (e.key === "Escape") e.preventDefault(); });

    async function checar() {
        try {
            const r = await fetch(API, { headers: { Accept: "application/json" } });
            if (!r.ok) return;
            const d = await r.json();
            atuais = d.alertas || [];
            if (atuais.length) mostrar(); else if (!raiz.hidden) esconder();
        } catch (_) { /* sem rede: tenta na próxima */ }
    }

    window.biaAlertas = { checar };
    setTimeout(checar, 2500);
    setInterval(checar, INTERVALO);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) checar(); });
})();
