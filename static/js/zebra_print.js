/* Impressao direta na Zebra pelo Zebra Browser Print (programa oficial e
 * gratuito da Zebra instalado no computador que imprime). E' o caminho
 * padrao de TODA etiqueta do Sync - ver .claude/skills/etiqueta-zebra.
 *
 * O servidor gera o ZPL com o tamanho da etiqueta embutido (^PW/^LL), entao
 * a mesma Zebra imprime qualquer tamanho sem configurar papel no Windows.
 * A resolucao (203/300 dpi) e' perguntada pra propria impressora e vai pro
 * servidor, pra etiqueta sair no tamanho certo em qualquer modelo.
 *
 * Sem o Browser Print (ou se a impressora nao responder), abre o PDF da
 * mesma etiqueta - a impressao nunca fica travada.
 *
 * Uso:
 *   ZebraPrint.imprimir({ zplUrl: "/api/.../etiqueta-x.zpl", pdfUrl: "/api/.../etiqueta-x.pdf",
 *                         papel: "80 x 120 mm" })
 *     .then((r) => r.via === "zebra" ? "impresso" : "abriu o PDF");
 */
(function (global) {
    "use strict";

    // O Browser Print escuta nessas portas locais (https primeiro: a pagina
    // do Sync e' https).
    const BASES = ["https://localhost:9101/", "http://localhost:9100/"];
    let cache = null;

    async function _req(url, opcoes, tempoMs) {
        const ctrl = new AbortController();
        const t = setTimeout(() => ctrl.abort(), tempoMs || 4000);
        try {
            // text/plain: e' o que o Browser Print espera e evita o preflight de CORS.
            const resp = await fetch(url, Object.assign({ signal: ctrl.signal, headers: { "Content-Type": "text/plain;charset=UTF-8" } }, opcoes || {}));
            if (!resp.ok) throw new Error("Browser Print respondeu " + resp.status);
            return await resp.text();
        } finally {
            clearTimeout(t);
        }
    }

    // Sem impressora padrao o Browser Print responde "{}" (aconteceu depois de
    // ele perder a configuracao): ai' usa a Zebra que ele enxerga, preferindo a
    // ligacao USB direta a' que passa pelo driver do Windows.
    const _valida = (d) => d && typeof d === "object" && (d.uid || d.name);

    async function impressoraPadrao() {
        if (cache) return cache;
        for (const base of BASES) {
            try {
                const texto = await _req(base + "default?type=printer", { method: "GET" }, 2500);
                const padrao = texto && texto.trim() ? JSON.parse(texto) : null;
                if (_valida(padrao)) {
                    cache = { base, device: padrao };
                    return cache;
                }
                const lista = JSON.parse((await _req(base + "available", { method: "GET" }, 4000)) || "{}");
                const impressoras = (lista.printer || []).filter(_valida);
                const escolhida = impressoras.find((d) => d.connection === "usb") || impressoras[0];
                if (escolhida) {
                    cache = { base, device: escolhida };
                    return cache;
                }
                return null;  // Browser Print respondeu, mas nao ve nenhuma Zebra
            } catch (e) { /* tenta a proxima porta */ }
        }
        return null;
    }

    async function _enviar(bp, dados) {
        await _req(bp.base + "write", { method: "POST", body: JSON.stringify({ device: bp.device, data: dados }) }, 15000);
    }

    async function resolucao(bp) {
        // Comando SGD da Zebra; a resposta vem como "203" ou "300".
        try {
            await _enviar(bp, '! U1 getvar "head.resolution.in_dpi"\r\n');
            for (let i = 0; i < 4; i++) {
                await new Promise((r) => setTimeout(r, 250));
                const texto = await _req(bp.base + "read", { method: "POST", body: JSON.stringify({ device: bp.device }) }, 2500);
                const dpi = parseInt(String(texto || "").replace(/\D/g, ""), 10);
                if ([152, 203, 300, 600].includes(dpi)) return dpi;
            }
        } catch (e) { /* cai no padrao */ }
        return 203;
    }

    // O aviso vem ANTES do PDF: a aba nova toma o foco e um aviso na tela do
    // Sync passaria despercebido (aconteceu na primeira impressao real).
    // O PDF abre no clique do "Abrir PDF": abrir sozinho, depois de esperar a
    // deteccao, cai no bloqueio de pop-up. Bloqueado mesmo assim, abre na
    // mesma aba. O dialogo e' montado aqui pra servir em qualquer tela.
    let _dialogo = null;

    function _montarDialogo() {
        const d = document.createElement("dialog");
        d.style.cssText = "max-width:430px;width:calc(100% - 32px);border:1px solid var(--eui-border,#d0d5dd);" +
            "border-radius:12px;padding:20px;background:var(--eui-surface,#fff);color:var(--eui-text,#1d2939);" +
            "box-shadow:0 12px 32px rgba(0,0,0,.25);font:inherit";
        d.innerHTML =
            '<h3 style="margin:0 0 8px;font-size:1.05rem">Etiqueta em PDF</h3>' +
            '<p data-zp-motivo style="margin:0 0 12px;color:var(--eui-text-soft,#667085)"></p>' +
            '<p style="margin:0 0 4px">Na impressão:</p>' +
            '<ul style="margin:0 0 12px;padding-left:20px;line-height:1.6">' +
            '<li>Papel: <b data-zp-papel></b></li><li>Margens: <b>Nenhuma</b></li>' +
            '<li>Escala: <b>Tamanho real (100%)</b></li></ul>' +
            '<p style="margin:0 0 16px;font-size:.85rem;color:var(--eui-text-soft,#667085)">' +
            "Zebra com o Browser Print aberto imprime direto, sem escolher papel.</p>" +
            '<div style="display:flex;justify-content:flex-end;gap:8px">' +
            '<button type="button" data-zp-fechar class="eui-btn eui-btn--secondary">Fechar</button>' +
            '<button type="button" data-zp-abrir class="eui-btn eui-btn--primary">Abrir PDF</button></div>';
        d.addEventListener("click", (e) => { if (e.target === d) d.close(); });
        document.body.appendChild(d);
        return d;
    }

    function _abrirPdf(url, motivo, papel) {
        if (!url) return Promise.resolve();
        if (!_dialogo || !_dialogo.isConnected) _dialogo = _montarDialogo();
        const d = _dialogo;
        d.querySelector("[data-zp-motivo]").textContent = motivo;
        d.querySelector("[data-zp-papel]").textContent = papel || "do tamanho da etiqueta";
        return new Promise((resolve) => {
            const abrir = d.querySelector("[data-zp-abrir]");
            const fechar = d.querySelector("[data-zp-fechar]");
            const aoAbrir = () => {
                const janela = global.open(url, "_blank");
                if (!janela) global.location.assign(url);
                d.close();
            };
            const aoFechar = () => d.close();
            d.addEventListener("close", () => {
                abrir.removeEventListener("click", aoAbrir);
                fechar.removeEventListener("click", aoFechar);
                resolve();
            }, { once: true });
            abrir.addEventListener("click", aoAbrir);
            fechar.addEventListener("click", aoFechar);
            d.showModal();
            abrir.focus();
        });
    }

    async function imprimir(opcoes) {
        const bp = await impressoraPadrao();
        if (!bp) {
            const motivo = "O Zebra Browser Print não respondeu neste computador (não está instalado ou não está aberto).";
            await _abrirPdf(opcoes.pdfUrl, motivo, opcoes.papel);
            return { via: "pdf", motivo };
        }
        const dpi = await resolucao(bp);
        const sep = opcoes.zplUrl.includes("?") ? "&" : "?";
        const resp = await fetch(`${opcoes.zplUrl}${sep}dpi=${dpi}`);
        if (!resp.ok) {
            let msg = "Falha ao gerar a etiqueta.";
            try { msg = (await resp.json()).error || msg; } catch (e) { /* texto */ }
            throw new Error(msg);
        }
        const zpl = await resp.text();
        try {
            await _enviar(bp, zpl);
        } catch (e) {
            cache = null;
            const motivo = "A Zebra não respondeu ao Browser Print (desligada, sem papel ou desconectada).";
            await _abrirPdf(opcoes.pdfUrl, motivo, opcoes.papel);
            return { via: "pdf", motivo };
        }
        return { via: "zebra", impressora: bp.device && bp.device.name, dpi };
    }

    global.ZebraPrint = { imprimir, impressoraPadrao };
})(window);
