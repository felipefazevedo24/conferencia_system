/* ERP UI — comportamento padrão das telas (regras em docs/UI_PADRAO.md).
 * Carregado pelo base.html em todas as telas. Expõe window.eui:
 *
 *   eui.toast("Salvo.")                      // verde; "error" / "warning" no 2º arg
 *   await eui.confirmar({ titulo, texto, botao, perigo, campo, valor, opcional })
 *        -> "" (ou o texto digitado, se campo) ao confirmar; null ao voltar
 *        valor: texto inicial do campo; opcional: aceita o campo vazio
 *
 * E liga sozinho, sem código na tela:
 *   - menu ⋮:  <div class="eui-kebab"><button data-eui-kebab>…</button><div class="eui-kebab__menu">…</div></div>
 *   - abas:    <nav class="eui-tabs" data-eui-tabs><button class="eui-tab" data-tab="x">…
 *              + painéis <section data-eui-painel="x"> ; dispara "eui:tab" (detail = nome) no nav
 *   - fechar diálogo: qualquer [data-eui-fechar] dentro de <dialog>
 */
(function () {
    "use strict";
    if (window.eui) return;

    // ---- Aviso rápido (toast) ----
    let toastEl = null;
    function toast(msg, tipo) {
        if (!toastEl) {
            toastEl = document.createElement("div");
            toastEl.setAttribute("role", "status");
            document.body.appendChild(toastEl);
        }
        toastEl.className = "eui-toast eui-toast--" + (tipo || "success");
        toastEl.textContent = msg;
        // força o reflow pra animação rodar de novo em avisos seguidos
        void toastEl.offsetWidth;
        toastEl.classList.add("is-show");
        clearTimeout(toastEl._t);
        toastEl._t = setTimeout(() => toastEl.classList.remove("is-show"), tipo === "error" ? 6000 : 3500);
    }

    // ---- Confirmação (no lugar de alert/confirm/prompt do navegador) ----
    let confDlg = null;
    function montarConfirmacao() {
        confDlg = document.createElement("dialog");
        confDlg.className = "eui-dialog";
        confDlg.setAttribute("aria-labelledby", "eui-conf-titulo");
        confDlg.innerHTML =
            '<form method="dialog">' +
            '<div class="eui-dialog__head"><h2 class="eui-dialog__title" id="eui-conf-titulo"></h2></div>' +
            '<div class="eui-dialog__body"><div id="eui-conf-texto" style="font-size:13.5px;"></div>' +
            '<textarea class="eui-textarea" id="eui-conf-campo" rows="3" hidden></textarea>' +
            '<div class="eui-dialog__error" id="eui-conf-erro"></div></div>' +
            '<div class="eui-dialog__foot"><button type="button" class="eui-btn eui-btn--ghost" value="nao">Voltar</button>' +
            '<button type="button" class="eui-btn" value="sim"></button></div></form>';
        document.body.appendChild(confDlg);
    }
    function confirmar(opts) {
        const o = opts || {};
        if (!confDlg) montarConfirmacao();
        return new Promise((resolve) => {
            const campo = confDlg.querySelector("#eui-conf-campo");
            const sim = confDlg.querySelector('[value="sim"]');
            const nao = confDlg.querySelector('[value="nao"]');
            confDlg.querySelector("#eui-conf-titulo").textContent = o.titulo || "Confirmar";
            confDlg.querySelector("#eui-conf-texto").textContent = o.texto || "";
            confDlg.querySelector("#eui-conf-erro").textContent = "";
            campo.hidden = !o.campo;
            campo.value = o.valor || "";
            campo.placeholder = o.campo || "";
            sim.textContent = o.botao || "Confirmar";
            sim.className = "eui-btn " + (o.perigo ? "eui-btn--danger" : "eui-btn--primary");
            let feito = false;
            const fim = (valor) => {
                if (feito) return;
                feito = true;
                sim.onclick = nao.onclick = confDlg.oncancel = null;
                if (confDlg.open) confDlg.close();
                resolve(valor);
            };
            sim.onclick = () => {
                if (o.campo && !o.opcional && !campo.value.trim()) {
                    confDlg.querySelector("#eui-conf-erro").textContent = "Preencha " + o.campo.toLowerCase() + ".";
                    campo.focus();
                    return;
                }
                fim(o.campo ? campo.value.trim() : "");
            };
            nao.onclick = () => fim(null);
            confDlg.oncancel = () => fim(null);  // Esc
            confDlg.showModal();
            (o.campo ? campo : sim).focus();
        });
    }

    // ---- Menu ⋮ ----
    // Abre "fixed" na janela: absolute dentro de tabela com rolagem era cortado.
    function fecharKebabs(exceto) {
        // Só os do padrão (com data-eui-kebab): telas antigas têm handler próprio.
        document.querySelectorAll(".eui-kebab.is-open").forEach((k) => {
            if (k !== exceto && k.querySelector("[data-eui-kebab]")) k.classList.remove("is-open");
        });
    }
    document.addEventListener("click", (ev) => {
        const btn = ev.target.closest("[data-eui-kebab]");
        const kebab = btn ? btn.closest(".eui-kebab") : null;
        fecharKebabs(kebab);
        if (!kebab) return;
        ev.preventDefault();
        const menu = kebab.querySelector(".eui-kebab__menu");
        if (!kebab.classList.toggle("is-open") || !menu) return;
        const r = btn.getBoundingClientRect();
        menu.style.position = "fixed";
        menu.style.right = "auto";
        menu.style.left = Math.max(8, r.right - menu.offsetWidth) + "px";
        const cabeEmbaixo = r.bottom + 6 + menu.offsetHeight <= window.innerHeight;
        menu.style.top = (cabeEmbaixo ? r.bottom + 6 : Math.max(8, r.top - 6 - menu.offsetHeight)) + "px";
    });
    window.addEventListener("scroll", () => fecharKebabs(null), true);
    document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") fecharKebabs(null); });

    // ---- Abas ----
    document.addEventListener("click", (ev) => {
        const tab = ev.target.closest("[data-eui-tabs] .eui-tab[data-tab]");
        if (!tab) return;
        const nav = tab.closest("[data-eui-tabs]");
        const escopo = nav.parentElement;
        nav.querySelectorAll(".eui-tab").forEach((t) => {
            t.classList.toggle("is-active", t === tab);
            t.setAttribute("aria-selected", t === tab ? "true" : "false");
        });
        escopo.querySelectorAll("[data-eui-painel]").forEach((p) => { p.hidden = p.dataset.euiPainel !== tab.dataset.tab; });
        nav.dispatchEvent(new CustomEvent("eui:tab", { detail: tab.dataset.tab }));
    });

    // ---- Fechar diálogo ----
    document.addEventListener("click", (ev) => {
        const b = ev.target.closest("dialog [data-eui-fechar]");
        if (b) b.closest("dialog").close();
    });

    window.eui = { toast, confirmar };
})();
