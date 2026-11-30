// Settings sections: "Nudges" (heads-ups before meetings, bills found in email), "Documents" (upload and search your files) and
// "Plug-ins" (tools from MCP servers, each one Off, Ask me or Automatic).
(function () {
    if (!window.TapanSettings) return;
    const { register, helpers } = window.TapanSettings;
    const { el, note, button, guarded } = helpers;
    const host = () => window.TapanHost;
    const send = (path, method, body) => host().api(path, { method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
    async function why(err) {
        try { const j = err && err.response ? await err.response.json() : null; if (j && typeof j.detail === 'string') return j.detail; } catch (e) { /* ignore */ }
        return err && err.status === 429 ? 'Too many attempts. Wait a minute.' : 'That did not work. Check the details and try again.';
    }
    function field(label, input) { const w = el('label', 'set-field'); w.append(el('span', null, label), input); return w; }
    function input(type, name, placeholder) { const i = el('input'); i.type = type; i.name = name; i.autocomplete = 'off'; i.spellcheck = false; if (placeholder) i.placeholder = placeholder; return i; }
    function check(name, label, on) { const w = el('label', 'set-check'); const i = el('input'); i.type = 'checkbox'; i.name = name; i.checked = on; w.append(i, el('span', null, label)); return [w, i]; }
    function danger(label, aria, action) {
        const b = el('button', 'link-btn danger', label); b.type = 'button'; b.setAttribute('aria-label', aria);
        let timer = null;
        b.addEventListener('click', async () => {
            if (b.dataset.armed === '1') { clearTimeout(timer); b.disabled = true; await action(); return; }
            b.dataset.armed = '1'; b.textContent = 'Tap again'; b.setAttribute('aria-label', `Tap again: ${aria}`);
            timer = setTimeout(() => { b.dataset.armed = '0'; b.textContent = label; b.setAttribute('aria-label', aria); }, 4000);
        });
        return b;
    }

    // ── Nudges ───────────────────────────────────────────────────
    async function renderNudges(container) {
        await guarded(container, async () => {
            const d = await host().api('/api/nudges');
            container.replaceChildren();
            container.appendChild(note('Heads-ups without being asked, from fixed rules (no AI needed): a reminder shortly before a calendar meeting, and payments with a due date found in recent email, '
                + 'offered as reminders you approve. They need a connected calendar or email (see Connections). Off until you switch it on.'));
            const f = el('form', 'card mn-form'); f.setAttribute('aria-label', 'Nudge settings'); f.noValidate = true;
            const [onW, on] = check('nudges-on', 'Send me nudges', d.enabled);
            const [mW, meet] = check('nudges-meetings', 'Before meetings', d.meetings);
            const mins = input('number', 'nudges-minutes'); mins.value = String(d.minutes); mins.min = '5'; mins.max = '120';
            const [bW, bills] = check('nudges-bills', 'Bills found in email (checked hourly)', d.bills);
            const out = note(''); out.setAttribute('role', 'status');
            const save = el('button', 'wide-btn', 'Save'); save.type = 'submit';
            f.append(onW, mW, field('Minutes before a meeting', mins), bW, save, out);
            f.addEventListener('submit', async (e) => {
                e.preventDefault();
                const before = Number(mins.value);
                if (!Number.isInteger(before) || before < 5 || before > 120) { out.className = 'set-note bad'; out.textContent = 'Choose from 5 to 120 minutes before a meeting.'; return; }
                save.disabled = true;
                try {
                    const r = await send('/api/nudges', 'PUT', { enabled: on.checked, meetings: meet.checked, minutes: Number(mins.value), bills: bills.checked });
                    out.className = 'set-note'; out.textContent = r.enabled ? 'Saved. Nudges are on.' : 'Saved. Nudges are off.';
                } catch (err) { out.className = 'set-note bad'; out.textContent = await why(err); }
                save.disabled = false;
            });
            container.append(f, button('Check now', async (e) => {
                const b = e.currentTarget; b.disabled = true; out.className = 'set-note'; out.textContent = 'Looking…';
                try {
                    const r = await send('/api/nudges/check', 'POST');
                    out.textContent = [`${r.meetings} meeting heads-up${r.meetings === 1 ? '' : 's'}`, `${r.bills} payment${r.bills === 1 ? '' : 's'} found`, ...(r.problems || [])].join(' · ');
                    if (window.TapanActions) window.TapanActions.showInChat();
                } catch (err) { out.className = 'set-note bad'; out.textContent = await why(err); }
                b.disabled = false;
            }));
        });
    }
    register('nudges', 'Nudges', renderNudges, { order: 28 });

    // ── Documents ────────────────────────────────────────────────
    async function renderDocuments(container) {
        await guarded(container, async () => {
            const d = await host().api('/api/documents');
            container.replaceChildren();
            const again = () => renderDocuments(container);
            container.appendChild(note('Add policies, agreements, warranties or notes (PDF, Word or text, up to 8 MB), then ask about them in chat or search here. '
                + 'Only the text is kept, in your database. When you ask in chat, the matching passages are sent to the AI model provider.'));
            const file = input('file', 'document-file'); file.accept = '.pdf,.docx,.txt,.md,.csv';
            const out = note(''); out.setAttribute('role', 'status');
            file.addEventListener('change', async () => {
                const chosen = file.files && file.files[0];
                if (!chosen) return;
                out.className = 'set-note'; out.textContent = `Reading ${chosen.name}…`; file.disabled = true;
                try { const doc = await host().uploadDocument(chosen); host().toast(`Saved ${doc.name}`); await again(); return; } catch (err) { out.className = 'set-note bad'; out.textContent = await why(err); }
                file.disabled = false; file.value = '';
            });
            container.append(field('Add a document', file), out);

            const find = el('form', 'set-field'); find.setAttribute('role', 'search');
            const q = input('search', 'document-query', 'room rent limit'); q.setAttribute('aria-label', 'Search your documents');
            const go = el('button', 'link-btn', 'Search'); go.type = 'submit';
            const results = el('div', 'doc-results'); results.setAttribute('aria-live', 'polite');
            find.append(q, go);
            find.addEventListener('submit', async (e) => {
                e.preventDefault(); if (!q.value.trim()) return;
                results.replaceChildren(note('Searching…'));
                try {
                    const r = await host().api(`/api/documents/search?q=${encodeURIComponent(q.value.trim())}`);
                    results.replaceChildren(...(r.results.length ? r.results.map((x) => {
                        const c = el('article', 'card');
                        c.appendChild(el('strong', null, `${x.document} · page ${x.page}`));
                        const p = el('p', 'wk-note-body selectable', x.text); p.tabIndex = -1; c.appendChild(p);
                        return c;
                    }) : [note('Nothing in your documents matches.')]));
                } catch (err) { results.replaceChildren(note(await why(err), 'bad')); }
            });
            container.append(find, results);

            if (!d.documents.length) { container.appendChild(note('No documents yet. You can also attach one with the paperclip in chat.')); return; }
            const list = el('ul', 'graph-list');
            d.documents.forEach((doc) => {
                const li = el('li', 'cn-row');
                li.append(el('span', null, `${doc.name} · ${doc.pages} page${doc.pages === 1 ? '' : 's'}`), danger('Delete', `Delete the document ${doc.name}`, async () => {
                    try { await send(`/api/documents/${doc.id}`, 'DELETE'); host().toast('Document deleted'); } catch (err) { host().toast(await why(err), 4000); }
                    again();
                }));
                list.appendChild(li);
            });
            container.appendChild(list);
        });
    }
    register('documents', 'Documents', renderDocuments, { order: 29 });

    // ── Plug-ins (MCP) ───────────────────────────────────────────
    const MODES = [['off', 'Off'], ['ask', 'Ask me first'], ['auto', 'Run automatically']];
    async function renderPlugins(container) {
        await guarded(container, async () => {
            const d = await host().api('/api/plugins');
            container.replaceChildren();
            const again = () => renderPlugins(container);
            container.appendChild(note('Give the assistant more tools by connecting an MCP server (a service that offers actions, for example your issue tracker or notes app). '
                + 'Only connect servers you trust: they receive whatever a tool is called with. Every tool starts as “Ask me first”, where you approve each use. '
                + 'Even automatic tools ask after the assistant has read an email, web page or document. Routines never use plug-ins.'));
            d.plugins.forEach((p) => {
                const c = el('article', 'card sk-card');
                const head = el('div', 'sk-head'); head.append(el('h3', 'sk-name', p.name), el('span', 'mn-chip', `${p.tools.length} tool${p.tools.length === 1 ? '' : 's'}`));
                c.append(head, el('p', 'mn-emi-s', p.url));
                const ul = el('ul', 'graph-list');
                p.tools.forEach((t) => {
                    const li = el('li', 'mcp-tool');
                    const text = el('div', 'sk-step-text'); text.append(el('strong', null, t.name)); if (t.description) text.appendChild(el('span', 'muted', t.description));
                    const sel = el('select'); sel.setAttribute('aria-label', `When may ${t.name} run?`);
                    MODES.forEach(([v, l]) => { const o = el('option', null, l); o.value = v; sel.appendChild(o); });
                    sel.value = t.mode;
                    sel.addEventListener('change', async () => {
                        try { await send(`/api/plugins/${p.id}/tools/${encodeURIComponent(t.name)}`, 'PATCH', { mode: sel.value }); host().toast('Saved'); } catch (err) { host().toast(await why(err), 4000); again(); }
                    });
                    li.append(text, sel); ul.appendChild(li);
                });
                const acts = el('div', 'set-actions');
                const reload = button('Refresh tools', async (e) => {
                    const b = e.currentTarget; b.disabled = true;
                    try { await send(`/api/plugins/${p.id}/refresh`, 'POST'); host().toast('Tools refreshed'); } catch (err) { host().toast(await why(err), 4000); }
                    again();
                });
                reload.setAttribute('aria-label', `Refresh the tools of ${p.name}`);
                acts.append(reload, danger('Remove', `Remove the plug-in ${p.name}`, async () => {
                    try { await send(`/api/plugins/${p.id}`, 'DELETE'); } catch (err) { host().toast(await why(err), 4000); }
                    again();
                }));
                c.append(ul, acts); container.appendChild(c);
            });
            const name = input('text', 'plugin-name', 'Issue tracker');
            const url = input('url', 'plugin-url', 'https://example.com/mcp');
            const token = input('password', 'plugin-token', 'Only if the server needs one');
            const out = note(''); out.setAttribute('role', 'status');
            const f = el('form', 'card mn-form'); f.noValidate = true; f.setAttribute('aria-label', 'Connect a plug-in');
            const go = el('button', 'wide-btn', 'Connect'); go.type = 'submit';
            f.append(el('h3', null, 'Connect a plug-in'), field('Name', name), field('MCP address (https)', url), field('Access token (optional)', token), go, out);
            f.addEventListener('submit', async (e) => {
                e.preventDefault(); if (go.disabled) return;
                go.disabled = true; out.className = 'set-note'; out.textContent = 'Connecting…';
                try { await send('/api/plugins', 'POST', { name: name.value, url: url.value, token: token.value }); token.value = ''; host().toast('Plug-in connected'); await again(); return; } catch (err) { out.className = 'set-note bad'; out.textContent = await why(err); }
                go.disabled = false;
            });
            container.appendChild(f);
        });
    }
    register('plugins', 'Plug-ins (MCP)', renderPlugins, { order: 31 });
})();
