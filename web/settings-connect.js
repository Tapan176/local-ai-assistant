// Settings sections "Connections" (calendar and email, read only) and "Routines" (requests that run by themselves on a schedule).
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
    function field(label, input) {
        const wrap = el('label', 'set-field');
        wrap.append(el('span', null, label), input);
        return wrap;
    }
    function input(type, name, placeholder) {
        const i = el('input'); i.type = type; i.name = name; i.autocomplete = 'off'; i.spellcheck = false; if (placeholder) i.placeholder = placeholder;
        return i;
    }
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
    // A form whose button shows progress and whose errors appear next to it.
    function form(title, fields, submitLabel, submit) {
        const f = el('form', 'card mn-form'); f.noValidate = true; f.setAttribute('aria-label', title);
        const out = note(''); out.setAttribute('role', 'status');
        const go = el('button', 'wide-btn', submitLabel); go.type = 'submit';
        f.append(el('h3', null, title), ...fields, go, out);
        f.addEventListener('submit', async (e) => {
            e.preventDefault(); if (go.disabled) return;
            go.disabled = true; out.className = 'set-note'; out.textContent = 'Checking…';
            try { await submit(); } catch (err) { out.className = 'set-note bad'; out.textContent = await why(err); }
            go.disabled = false;
        });
        return f;
    }

    // ── Connections ──────────────────────────────────────────────
    async function renderConnections(container) {
        await guarded(container, async () => {
            const d = await host().api('/api/connections');
            container.replaceChildren();
            const again = () => renderConnections(container);
            container.appendChild(note('Let the assistant read your calendar and email. Both are read only: nothing is sent, changed, deleted or marked as read. '
                + 'When you ask about them, the event titles or short previews are sent to the AI model provider to write the answer; free models may log what they receive.'));

            container.appendChild(el('h4', 'sk-group', 'Calendars'));
            if (!d.calendars.length) container.appendChild(note('No calendar connected.'));
            d.calendars.forEach((c) => {
                const row = el('div', 'cn-row');
                row.append(el('span', null, `${c.name} · ${c.host}`), danger('Remove', `Remove the calendar ${c.name}`, async () => {
                    try { await send(`/api/connections/calendar?name=${encodeURIComponent(c.name)}`, 'DELETE'); host().toast('Calendar removed'); } catch (err) { host().toast(await why(err), 4000); }
                    again();
                }));
                container.appendChild(row);
            });
            const name = input('text', 'calendar-name', 'Work, Personal…');
            const url = input('password', 'calendar-url', 'https://calendar.google.com/calendar/ical/…/basic.ics');
            const help = el('details', 'set-help'); help.appendChild(el('summary', null, 'Where do I find the address?'));
            const ol = el('ol', 'set-steps');
            ['Google Calendar (on a computer): Settings, pick your calendar, “Integrate calendar”, copy “Secret address in iCal format”.',
                'Outlook: Settings, Calendar, Shared calendars, “Publish a calendar”, copy the ICS link.',
                'Apple iCloud: share the calendar publicly and copy the webcal link.',
                'Treat the address like a password: anyone who has it can read that calendar. It is stored on your server only and never shown again.'].forEach((t) => ol.appendChild(el('li', null, t)));
            help.appendChild(ol);
            container.append(help, form('Add a calendar', [field('Name', name), field('Private iCal address', url)], 'Connect calendar', async () => {
                await send('/api/connections/calendar', 'POST', { name: name.value, url: url.value });
                url.value = ''; host().toast('Calendar connected'); again();
            }));

            container.appendChild(el('h4', 'sk-group', 'Email'));
            if (d.email.connected) {
                const row = el('div', 'cn-row');
                row.append(el('span', null, `${d.email.address} · ${d.email.provider} · read only`), danger('Disconnect', 'Disconnect email', async () => {
                    try { await send('/api/connections/email', 'DELETE'); host().toast('Email disconnected'); } catch (err) { host().toast(await why(err), 4000); }
                    again();
                }));
                container.append(row, note('Ask in chat: “any important unread email?”'));
            } else {
                const sel = el('select'); sel.name = 'email-host';
                Object.entries(d.email.providers || {}).forEach(([value, label]) => { const o = el('option', null, label); o.value = value; sel.appendChild(o); });
                const address = input('email', 'email-address', 'you@gmail.com');
                const pass = input('password', 'email-password', 'App password');
                const eh = el('details', 'set-help'); eh.appendChild(el('summary', null, 'How do I get an app password?'));
                const steps = el('ol', 'set-steps');
                ['Turn on 2-step verification on your Google account.', 'Open myaccount.google.com/apppasswords and create one called “Tapan”.', 'Paste the 16 letters here. You can revoke it there at any time.'].forEach((t) => steps.appendChild(el('li', null, t)));
                eh.appendChild(steps);
                container.append(eh, form('Connect email', [field('Provider', sel), field('Email address', address), field('App password (not your normal password)', pass)], 'Connect email', async () => {
                    await send('/api/connections/email', 'POST', { address: address.value, password: pass.value, host: sel.value });
                    pass.value = ''; host().toast('Email connected'); again();
                }));
            }
        });
    }
    register('connections', 'Connections (calendar, email)', renderConnections, { order: 26 });

    // ── Routines ─────────────────────────────────────────────────
    const EXAMPLES = [
        ['Morning scan', 'Summarise my unread email and today’s meetings. List anything that needs action today.', '08:30', 'weekdays'],
        ['Money check', 'What payments are due in the next 7 days, and is any bank short for them?', '19:00', 'mon'],
        ['Week review', 'Summarise my open and overdue tasks and suggest the three to do first.', '17:00', 'fri'],
        ['Learning nudge', 'Look at my skills and tell me what to practise today and one small exercise.', '20:00', 'daily'],
    ];
    async function renderRoutines(container) {
        await guarded(container, async () => {
            const d = await host().api('/api/routines');
            container.replaceChildren();
            const again = () => renderRoutines(container);
            container.appendChild(note('A routine is a request the assistant carries out by itself on a schedule, then sends you the answer (chat, notifications, Telegram). '
                + `It can only read and report: it never adds, changes, sends or deletes anything. Times are in ${d.timezone || 'your time zone'}. Each run uses the AI model.`));
            d.routines.forEach((r) => {
                const c = el('article', 'card sk-card');
                const head = el('div', 'sk-head');
                head.append(el('h3', 'sk-name', r.title), el('span', 'mn-chip', `${r.time} · ${r.days.length === 7 ? 'daily' : r.days.join(', ')}${r.enabled ? '' : ' · off'}`));
                c.append(head, el('p', 'wk-note-body muted', r.prompt));
                if (r.last_result) {
                    const last = el('details'); last.appendChild(el('summary', null, `Last answer${r.last_run ? ` (${r.last_run})` : ''}`));
                    const answer = el('pre', 'digest-preview', r.last_result); answer.tabIndex = -1;
                    last.appendChild(answer); c.appendChild(last);
                }
                const acts = el('div', 'set-actions');
                const toggle = button(r.enabled ? 'Turn off' : 'Turn on', async () => {
                    try { await send(`/api/routines/${r.id}`, 'PATCH', { enabled: !r.enabled }); } catch (err) { host().toast(await why(err), 4000); }
                    again();
                });
                toggle.setAttribute('aria-label', `${r.enabled ? 'Turn off' : 'Turn on'} ${r.title}`);
                const run = button('Run now', async (e) => {
                    const b = e.currentTarget; b.disabled = true;
                    try { await send(`/api/routines/${r.id}/run`, 'POST'); host().toast('Running. The answer will appear in the chat in a moment.', 3500); } catch (err) { host().toast(await why(err), 4500); b.disabled = false; }
                });
                run.setAttribute('aria-label', `Run ${r.title} now`);
                acts.append(toggle, run, danger('Delete', `Delete the routine ${r.title}`, async () => {
                    try { await send(`/api/routines/${r.id}`, 'DELETE'); } catch (err) { host().toast(await why(err), 4000); }
                    again();
                }));
                c.appendChild(acts);
                container.appendChild(c);
            });
            const title = input('text', 'routine-title', 'Morning scan');
            const what = el('textarea'); what.name = 'routine-prompt'; what.rows = 3; what.maxLength = 600;
            const at = input('time', 'routine-time'); at.value = '08:30';
            const days = el('select'); days.name = 'routine-days';
            [['daily', 'Every day'], ['weekdays', 'Weekdays'], ['weekends', 'Weekends'], ['mon', 'Mondays'], ['fri', 'Fridays'], ['sun', 'Sundays']].forEach(([v, l]) => { const o = el('option', null, l); o.value = v; days.appendChild(o); });
            const ideas = el('div', 'cn-ideas'); ideas.setAttribute('role', 'group'); ideas.setAttribute('aria-label', 'Examples to start from');
            EXAMPLES.forEach(([t, p, time, d2]) => ideas.appendChild(button(t, () => { title.value = t; what.value = p; at.value = time; days.value = d2; what.focus(); }, 'mn-chip tag-btn')));
            container.append(ideas, form('New routine', [field('Name', title), field('What should it do?', what), field('Time', at), field('Days', days)], 'Save routine', async () => {
                await send('/api/routines', 'POST', { title: title.value, prompt: what.value, time: at.value, days: days.value });
                host().toast('Routine saved'); again();
            }));
        });
    }
    register('routines', 'Routines (automations)', renderRoutines, { order: 27 });
})();
