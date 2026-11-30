// Approval cards. The assistant (or a nudge) proposes; nothing happens until the user presses Approve here. Cards show exactly what
// will be done. They appear in the chat when new, and on the Today screen until decided. Also: "New calendar event" and "New email
// draft" forms (which create a card too). Talks only to /api/actions.
(function () {
    'use strict';
    const host = () => window.TapanHost;
    const h = (tag, cls, text) => host().h(tag, cls, text);
    const shownInChat = new Set();
    const form = { kind: null, values: {} };
    let busy = false;

    const send = (path, method, body) => host().api(path, { method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
    async function why(err) {
        try { const j = err && err.response ? await err.response.json() : null; if (j && typeof j.detail === 'string') return j.detail; } catch (e) { /* ignore */ }
        return 'That did not work. Check the details and try again.';
    }
    function button(label, onClick, cls = 'link-btn', aria) {
        const b = h('button', cls, label); b.type = 'button';
        if (aria) b.setAttribute('aria-label', aria);
        b.addEventListener('click', onClick);
        return b;
    }

    // What happened, after a card was approved.
    function outcome(card) {
        const box = h('div', 'act-result');
        const r = card.result || {};
        if (card.status === 'rejected') { box.appendChild(h('p', 'set-note', 'Dismissed. Nothing was done.')); return box; }
        if (card.status === 'expired') { box.appendChild(h('p', 'set-note', 'This expired without being approved. Nothing was done.')); return box; }
        box.appendChild(h('p', card.status === 'failed' ? 'set-note bad' : 'set-note', r.message || (card.status === 'done' ? 'Done.' : card.status)));
        if (r.output) { const pre = h('pre', 'digest-preview', r.output); pre.tabIndex = 0; box.appendChild(pre); }
        const row = h('div', 'set-actions');
        // only ever a calendar link: a card's result cannot turn into an arbitrary link on the page
        if (r.link && /^https:\/\/calendar\.google\.com\//.test(r.link)) {
            const a = h('a', 'wide-btn', r.link_label || 'Open'); a.href = r.link; a.target = '_blank'; a.rel = 'noopener noreferrer'; row.appendChild(a);
        }
        if (r.file && r.file.content) {
            row.appendChild(button('Download for another calendar (.ics)', () => {
                const url = URL.createObjectURL(new Blob([r.file.content], { type: r.file.type || 'text/calendar' }));
                const a = h('a'); a.href = url; a.download = r.file.name || 'event.ics'; document.body.appendChild(a); a.click(); a.remove();
                setTimeout(() => URL.revokeObjectURL(url), 10000);
            }));
        }
        if (row.children.length) box.appendChild(row);
        return box;
    }

    function cardView(card, compact = false) {
        const c = h('article', 'card act-card');
        c.dataset.action = String(card.id);
        c.setAttribute('aria-label', `${card.label}: ${card.status === 'pending' ? 'waiting for your approval' : card.status}`);
        const head = h('div', 'sk-head');
        head.append(h('span', 'mn-chip', card.label), h('span', 'mn-chip act-state', card.status === 'pending' ? 'Needs your OK' : card.status));
        c.appendChild(head);
        if (card.outside) c.appendChild(h('p', 'act-warn', 'Suggested after reading an email, calendar, web page, document or plug-in. Check every detail before approving.'));
        if (compact) c.appendChild(h('p', 'act-title', card.title));          // decided already: name it, then what to do next
        else {
            const dl = h('dl', 'kv act-details');
            (card.details || []).forEach((d) => { dl.appendChild(h('dt', null, d.label)); const dd = h('dd', 'selectable', d.value); dd.tabIndex = -1; dl.appendChild(dd); });
            c.appendChild(dl);
        }
        if (card.status !== 'pending') { c.appendChild(outcome(card)); return c; }
        const row = h('div', 'set-actions');
        const decide = async (verb) => {
            if (busy) return;
            busy = true; row.querySelectorAll('button').forEach((b) => { b.disabled = true; });
            try {
                const done = await send(`/api/actions/${card.id}/${verb}`, 'POST');
                const note = verb === 'approve' ? (done.status === 'done' ? 'Approved' : 'It did not work') : 'Dismissed';
                host().toast(note); host().announce(`${note}. ${(done.result && done.result.message) || ''}`);
                // every copy of this card on screen (chat and Today) shows the same outcome
                document.querySelectorAll(`.act-card[data-action="${card.id}"]`).forEach((node) => {
                    const fresh = cardView(done); node.replaceWith(fresh);
                    if (node === c) { fresh.tabIndex = -1; fresh.focus({ preventScroll: true }); }
                });
                host().refreshToday();
            } catch (err) { host().toast(await why(err), 4500); row.querySelectorAll('button').forEach((b) => { b.disabled = false; }); refresh(); }
            busy = false;
        };
        row.append(button('Approve', () => decide('approve'), 'wide-btn', `Approve: ${card.title}`), button('Dismiss', () => decide('reject'), 'link-btn', `Dismiss: ${card.title}`));
        c.appendChild(row);
        return c;
    }

    async function pending() {
        const d = await host().api('/api/actions');
        return d.actions || [];
    }
    // Approved cards stay on Today for a day (their calendar link or error must not vanish with the tap), unless hidden here.
    function hidden() { try { const v = JSON.parse(host().store('tapan.actions.hidden') || '[]'); return Array.isArray(v) ? v : []; } catch (e) { return []; } }
    function hide(id, container) {
        host().store('tapan.actions.hidden', JSON.stringify(hidden().concat(id).slice(-100)));
        mount(container);
    }
    // New cards are added to the conversation, once each.
    async function showInChat() {
        let cards = [];
        try { cards = await pending(); } catch (e) { return; }
        cards.slice().reverse().forEach((card) => {
            if (shownInChat.has(card.id)) return;
            shownInChat.add(card.id);
            host().addCard(cardView(card));
        });
    }

    // ── forms that create a card ─────────────────────────────────
    const FORMS = {
        calendar_event: { title: 'New calendar event', fields: [['title', 'Event', 'text', true], ['start', 'Starts', 'datetime-local', true], ['duration_minutes', 'Minutes', 'number'], ['location', 'Where (optional)', 'text'], ['notes', 'Notes (optional)', 'area'], ['remind_minutes', 'Remind me this many minutes before', 'number']], defaults: { duration_minutes: '30', remind_minutes: '10' } },
        email_draft: { title: 'New email draft', fields: [['to', 'To (comma-separated)', 'text', true], ['subject', 'Subject', 'text', true], ['body', 'Message', 'area', true]], defaults: {} },
    };
    function formView(container) {
        const spec = FORMS[form.kind];
        const f = h('form', 'card mn-form'); f.noValidate = true; f.setAttribute('aria-label', spec.title);
        f.appendChild(h('h3', null, spec.title));
        spec.fields.forEach(([name, label, type, required]) => {
            const wrap = h('label', 'set-field'); wrap.appendChild(h('span', null, label));
            const input = h(type === 'area' ? 'textarea' : 'input');
            if (type === 'area') input.rows = name === 'body' ? 6 : 3; else input.type = type;
            input.name = name; input.autocomplete = 'off'; if (required) input.required = true;
            input.value = form.values[name] || '';
            input.addEventListener('input', () => { form.values[name] = input.value; });
            wrap.appendChild(input); f.appendChild(wrap);
        });
        const out = h('p', 'set-note'); out.setAttribute('role', 'status');
        const row = h('div', 'set-actions');
        const go = h('button', 'wide-btn', 'Review'); go.type = 'submit';
        row.append(go, button('Cancel', () => { form.kind = null; form.values = {}; mount(container); }));
        f.append(row, out);
        if (form.kind === 'email_draft') f.insertBefore(h('p', 'set-note', 'Approving saves it in your Drafts folder. Nothing is ever sent from here.'), row);
        f.addEventListener('submit', async (e) => {
            e.preventDefault(); if (go.disabled) return;
            go.disabled = true;
            const payload = {};
            Object.entries(form.values).forEach(([k, v]) => { if (String(v).trim() !== '') payload[k] = /minutes/.test(k) ? Number(v) : v; });
            try {
                const card = await send('/api/actions', 'POST', { kind: form.kind, payload });
                form.kind = null; form.values = {}; shownInChat.add(card.id);
                host().toast('Check it, then approve'); host().announce('Ready for your approval');
                await mount(container);
                const node = container.querySelector(`.act-card[data-action="${card.id}"] button`); if (node) node.focus();
            } catch (err) { out.textContent = await why(err); out.className = 'set-note bad'; go.disabled = false; }
        });
        return f;
    }

    // The Today screen's block: what is waiting, then the two ways to create something.
    let latest = 0;
    async function mount(container) {
        const mine = ++latest;
        let cards = [], failed = false;
        try { cards = (await host().api('/api/actions?status=recent')).actions || []; } catch (e) { failed = true; }
        if (mine !== latest && !container.isConnected) return;
        const parts = [];
        const waiting = cards.filter((c) => c.status === 'pending');
        if (waiting.length) {
            parts.push(h('h3', 'sec-h', `Waiting for you (${waiting.length})`));
            waiting.forEach((c) => parts.push(cardView(c)));
        }
        const away = hidden();
        const decided = cards.filter((c) => (c.status === 'done' || c.status === 'failed') && !away.includes(c.id));
        if (decided.length) {
            parts.push(h('h3', 'sec-h', 'Approved in the last day'));
            decided.forEach((c) => {
                const view = cardView(c, true);
                view.appendChild(button('Hide', () => hide(c.id, container), 'link-btn act-hide', `Hide: ${c.title}`));
                parts.push(view);
            });
        }
        if (failed) parts.push(h('p', 'set-note bad', 'Could not load the actions waiting for you.'));
        if (form.kind) parts.push(formView(container));
        else {
            const row = h('div', 'set-actions act-new');
            row.append(...Object.entries(FORMS).map(([kind, spec]) => button(`+ ${spec.title.replace('New ', '')[0].toUpperCase()}${spec.title.replace('New ', '').slice(1)}`, () => {
                form.kind = kind; form.values = Object.assign({}, spec.defaults); mount(container).then(() => { const i = container.querySelector('form input, form textarea'); if (i) i.focus(); });
            })));
            parts.push(row);
        }
        container.replaceChildren(...parts);
    }
    function refresh() { document.querySelectorAll('.act-today').forEach((c) => mount(c)); }

    window.TapanActions = { mount, showInChat, refresh, cardView, reset() { shownInChat.clear(); } };
}());
