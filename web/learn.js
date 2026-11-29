// Skills tab: what you know (with a level from 1 to 5), where you want to get, a step-by-step plan for each skill, practice logs,
// and one-tap coaching in chat. Talks only to /api/learning.
(function () {
    'use strict';
    if (!window.TapanKit) return;

    const K = window.TapanKit.create({ name: 'learn', load: () => K.host().api('/api/learning'), render: () => view() });
    const { S, h, btn, dangerBtn, draft, field, seg, stat, openForm, closeForm, act, paint } = K;
    Object.assign(S.ui, { view: 'skills', open: null });

    const levelOptions = () => S.data.levels.map((l) => [String(l.level), `${l.level} · ${l.name}: ${l.meaning}`]);
    const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
    const ago = (s) => (s.days_since === null ? 'not practised yet' : s.days_since === 0 ? 'practised today' : `practised ${plural(s.days_since, 'day')} ago`);

    // ── chat coaching: the screen asks, the answer appears in the conversation ──
    const PROMPTS = {
        teach: (s, step) => `Teach me this step of my "${s.name}" learning plan: "${step}". My level is ${s.level_name}, my target is ${s.target_name}. Explain it simply, give one example and one small exercise, then wait for my answer.`,
        quiz: (s) => `Quiz me on "${s.name}" at ${s.level_name} level. Ask one question at a time and wait for my answer. After five questions, tell me whether my level should change.`,
        assess: (s) => `Help me find my real level in "${s.name}": ask me five short questions one at a time, then suggest a level from 1 to 5 and offer to update it.`,
    };
    const coach = (text) => K.host().askChat(text);

    // A five-segment meter: filled to the level, outlined to the target. Read out as a sentence.
    function meter(s) {
        const m = h('div', 'sk-meter');
        m.setAttribute('role', 'img');
        m.setAttribute('aria-label', `Level ${s.level} of 5, ${s.level_name}. Target ${s.target}, ${s.target_name}.`);
        for (let i = 1; i <= 5; i++) m.appendChild(h('span', `sk-seg${i <= s.level ? ' on' : i <= s.target ? ' goal' : ''}`));
        return m;
    }
    function progress(done, total, label) {
        const wrap = h('div', 'sk-progress');
        const bar = h('progress'); bar.max = Math.max(total, 1); bar.value = done; bar.setAttribute('aria-label', label);
        wrap.append(bar, h('span', 'mn-emi-s', `${done} of ${total} steps`));
        return wrap;
    }

    // ── forms ──
    function skillForm(s) {
        const key = s ? `edit-skill:${s.id}` : 'add-skill';
        const d = draft(key, s ? { name: s.name, level: String(s.level), target: String(s.target), category: s.category, notes: s.notes }
            : { name: '', level: '2', target: '3', category: '', notes: '' });
        const f = h('form', 'card mn-form'); f.noValidate = true; f.setAttribute('aria-label', s ? `Edit ${s.name}` : 'Add a skill');
        const cats = [...new Set(S.data.skills.map((x) => x.category).filter(Boolean))];
        f.append(
            h('h3', null, s ? 'Edit skill' : 'Add a skill'),
            field(key, 'name', 'Skill', { required: true, maxLength: 80, placeholder: 'Python, public speaking, cooking…' }),
            field(key, 'level', 'Your level now', { options: levelOptions() }),
            field(key, 'target', 'Level you want', { options: levelOptions() }),
            field(key, 'category', 'Category (optional)', { maxLength: 40, list: cats, placeholder: 'Work, personal, language…' }),
            field(key, 'notes', 'Notes (optional)', { area: true, rows: 3, maxLength: 1000, spellcheck: true, placeholder: 'What you can already do, what you want to be able to do' }),
        );
        const row = h('div', 'set-actions');
        const save = h('button', 'wide-btn', s ? 'Save' : 'Add skill'); save.type = 'submit'; save.dataset.fk = `${key}:submit`;
        row.append(save, btn(s ? 'Cancel' : 'Done', () => { delete S.drafts[key]; closeForm(); }, 'link-btn', `${key}:cancel`));
        f.appendChild(row);
        f.addEventListener('submit', (e) => {
            e.preventDefault();
            if (!d.name.trim()) { K.host().toast('Give the skill a name.'); return; }
            const level = Number(d.level), target = Math.max(Number(d.target), level);
            const body = { name: d.name, level, target, category: d.category, notes: d.notes };
            if (s) act(`/api/learning/skills/${s.id}`, 'PATCH', body, 'Saved', () => { delete S.drafts[key]; S.form = null; });
            else act('/api/learning/skills', 'POST', body, 'Skill added', () => { d.name = ''; d.notes = ''; S.focusNext = `${key}:name`; });
        });
        return f;
    }

    function practiceForm(s) {
        const key = `practice:${s.id}`;
        const d = draft(key, { minutes: '25', note: '' });
        const f = h('form', 'mn-form'); f.noValidate = true; f.setAttribute('aria-label', `Log practice for ${s.name}`);
        f.append(field(key, 'minutes', 'Minutes', { type: 'number', required: true }), field(key, 'note', 'What did you do? (optional)', { maxLength: 300, spellcheck: true }));
        const row = h('div', 'set-actions');
        const save = h('button', 'wide-btn', 'Log it'); save.type = 'submit'; save.dataset.fk = `${key}:submit`;
        row.append(save, btn('Cancel', () => { delete S.drafts[key]; closeForm(); }, 'link-btn', `${key}:cancel`));
        f.appendChild(row);
        f.addEventListener('submit', (e) => {
            e.preventDefault();
            const minutes = Number(d.minutes);
            if (!Number.isInteger(minutes) || minutes < 1 || minutes > 1440) { K.host().toast('Minutes must be a whole number from 1 to 1440.'); return; }
            act(`/api/learning/skills/${s.id}/practice`, 'POST', { minutes, note: d.note }, 'Practice logged', () => { delete S.drafts[key]; S.form = null; });
        });
        return f;
    }

    const logButton = (s, where) => btn('Log practice', () => { openForm(`practice:${s.id}`, `practice:${s.id}:minutes`); }, 'link-btn', `log:${where}:${s.id}`, `Log practice for ${s.name}`);

    // ── My skills ──
    function skillCard(s) {
        if (S.form === `edit-skill:${s.id}`) return skillForm(s);
        const c = h('article', 'card sk-card');
        const head = h('div', 'sk-head');
        head.append(h('h3', 'sk-name', s.name), h('span', 'mn-chip', `${s.level_name} → ${s.target_name}`));
        c.append(head, meter(s), h('p', 'mn-emi-s', [ago(s), s.minutes_week ? `${s.minutes_week} min this week` : ''].filter(Boolean).join(' · ')));
        if (s.notes) c.appendChild(h('p', 'wk-note-body muted', s.notes));
        if (S.form === `practice:${s.id}`) c.appendChild(practiceForm(s));
        const acts = h('div', 'set-actions');
        acts.append(
            logButton(s, 'skills'),
            btn('Learn', () => { S.ui.view = 'learn'; S.ui.open = s.id; S.form = null; S.focusNext = `plan-toggle:${s.id}`; paint(); }, 'link-btn', `learn:${s.id}`, `Open the learning plan for ${s.name}`),
            btn('Check my level', () => coach(PROMPTS.assess(s)), 'link-btn', `assess:${s.id}`, `Check my level in ${s.name} by chat`),
            btn('Edit', () => { delete S.drafts[`edit-skill:${s.id}`]; openForm(`edit-skill:${s.id}`, `edit-skill:${s.id}:name`); }, 'link-btn', `edit-skill-btn:${s.id}`, `Edit ${s.name}`),
            dangerBtn(`skill:${s.id}`, 'Delete', 'Tap again to delete', () => act(`/api/learning/skills/${s.id}`, 'DELETE', undefined, 'Deleted'), `Removes ${s.name}, its plan and practice log`),
        );
        c.appendChild(acts);
        return c;
    }

    function skillsView(d) {
        const frag = h('div', 'mn-view');
        frag.appendChild(S.form === 'add-skill' ? skillForm(null) : btn('+ Add a skill', () => { delete S.drafts['add-skill']; openForm('add-skill', 'add-skill:name'); }, 'wide-btn', 'add-skill-btn'));
        if (!d.skills.length) {
            frag.appendChild(h('p', 'muted', 'No skills yet. Add what you already know with an honest level, and what you want to learn. You can also tell me in chat: “add Python, level 3”.'));
            return frag;
        }
        const groups = new Map();
        d.skills.forEach((s) => { const g = s.category || 'Other'; if (!groups.has(g)) groups.set(g, []); groups.get(g).push(s); });
        groups.forEach((list, name) => {
            if (groups.size > 1 || name !== 'Other') frag.appendChild(h('h4', 'sk-group', name));
            const box = h('div', 'wk-list'); list.forEach((s) => box.appendChild(skillCard(s))); frag.appendChild(box);
        });
        return frag;
    }

    // ── Learning ──
    function stepRow(s, step) {
        const li = h('li', `sk-step${step.done ? ' done' : ''}`);
        const label = h('label', 'sk-step-main');
        const box = h('input'); box.type = 'checkbox'; box.checked = step.done; box.dataset.fk = `step:${step.id}`;
        box.addEventListener('change', () => { step.done = box.checked; act(`/api/learning/steps/${step.id}`, 'PATCH', { done: box.checked }, box.checked ? 'Step done' : 'Step reopened', null, true); });
        const text = h('span', 'sk-step-text'); text.appendChild(h('strong', null, step.title));
        if (step.detail) text.appendChild(h('span', 'muted', step.detail));
        label.append(box, text);
        li.appendChild(label);
        const acts = h('div', 'set-actions');
        if (!step.done) acts.appendChild(btn('Teach me', () => coach(PROMPTS.teach(s, step.title)), 'link-btn', `teach:${step.id}`, `Teach me: ${step.title}`));
        acts.appendChild(dangerBtn(`stepdel:${step.id}`, 'Remove', 'Tap again', () => act(`/api/learning/steps/${step.id}`, 'DELETE', undefined, 'Removed'), `Removes the step: ${step.title}`));
        li.appendChild(acts);
        return li;
    }

    async function makePlan(s) {
        if (S.ui.planning) return;
        S.ui.planning = s.id; paint();
        const host = K.host();
        const busy = host.busyStart('Writing your plan…');
        try {
            const r = await host.api(`/api/learning/skills/${s.id}/plan`, { method: 'POST' });
            const msg = r.source === 'ai' ? 'Your plan is ready' : `Used a starter template. ${r.why || ''}`.trim();
            host.toast(msg, r.source === 'ai' ? 2400 : 6000); host.announce(msg);
        } catch (err) { host.toast(await K.errorText(err), 4500); }
        S.ui.planning = null;
        await K.reload(); S.focusNext = `plan-toggle:${s.id}`; paint();
        host.busyEnd(busy);
    }

    function planCard(s) {
        const open = S.ui.open === s.id;
        const c = h('article', 'card sk-card');
        const head = h('div', 'sk-head');
        const toggle = btn(s.name, () => { S.ui.open = open ? null : s.id; S.focusNext = `plan-toggle:${s.id}`; S.form = null; paint(); }, 'sk-toggle', `plan-toggle:${s.id}`);
        toggle.setAttribute('aria-expanded', String(open));
        const arrow = h('span', 'sk-arrow'); arrow.setAttribute('aria-hidden', 'true'); toggle.prepend(arrow);      // drawn, so it is not read out
        const title = h('h3', 'sk-name'); title.appendChild(toggle);
        head.append(title, h('span', 'mn-chip', `${s.level_name} → ${s.target_name}`));
        c.appendChild(head);
        if (s.steps_total) c.appendChild(progress(s.steps_done, s.steps_total, `Progress in ${s.name}`));
        c.appendChild(h('p', 'mn-emi-s', s.next_step ? `Next: ${s.next_step.title}` : s.steps_total ? 'Every step is done. Raise your level or make a new plan.' : 'No plan yet.'));
        if (!open) return c;
        const planning = S.ui.planning === s.id;
        const acts = h('div', 'set-actions');
        const make = btn(planning ? 'Writing…' : s.steps_total ? 'New plan for what is left' : 'Make my plan', () => makePlan(s), s.steps_total ? 'link-btn' : 'wide-btn', `make-plan:${s.id}`, `${s.steps_total ? 'Rewrite the unfinished steps for' : 'Make a learning plan for'} ${s.name}`);
        make.disabled = Boolean(S.ui.planning);
        acts.append(make, btn('Quiz me', () => coach(PROMPTS.quiz(s)), 'link-btn', `quiz:${s.id}`, `Quiz me on ${s.name}`), logButton(s, 'learn'));
        c.appendChild(acts);
        if (S.form === `practice:${s.id}`) c.appendChild(practiceForm(s));
        if (s.steps.length) { const ol = h('ol', 'sk-steps'); s.steps.forEach((step) => ol.appendChild(stepRow(s, step))); c.appendChild(ol); }
        const key = `add-step:${s.id}`;
        if (S.form === key) {
            const d = draft(key, { title: '' });
            const f = h('form', 'mn-form'); f.noValidate = true; f.setAttribute('aria-label', `Add a step to ${s.name}`);
            f.appendChild(field(key, 'title', 'New step', { required: true, maxLength: 160, spellcheck: true }));
            const row = h('div', 'set-actions');
            const save = h('button', 'wide-btn', 'Add step'); save.type = 'submit'; save.dataset.fk = `${key}:submit`;
            row.append(save, btn('Done', () => { delete S.drafts[key]; closeForm(); }, 'link-btn', `${key}:cancel`));
            f.appendChild(row);
            f.addEventListener('submit', (e) => { e.preventDefault(); if (!d.title.trim()) return; act(`/api/learning/skills/${s.id}/steps`, 'POST', { title: d.title }, 'Step added', () => { d.title = ''; S.focusNext = `${key}:title`; }); });
            c.appendChild(f);
        } else c.appendChild(btn('+ Add my own step', () => { delete S.drafts[key]; openForm(key, `${key}:title`); }, 'link-btn', `add-step-btn:${s.id}`));
        return c;
    }

    function learnView(d) {
        const frag = h('div', 'mn-view');
        if (!d.skills.length) {
            frag.appendChild(h('p', 'muted', 'Add a skill first (under My skills), then I can plan how to learn it, teach each step and quiz you.'));
            return frag;
        }
        const order = [...d.skills].sort((a, b) => Number(b.level < b.target || Boolean(b.next_step)) - Number(a.level < a.target || Boolean(a.next_step)) || a.name.localeCompare(b.name));
        const box = h('div', 'wk-list'); order.forEach((s) => box.appendChild(planCard(s))); frag.appendChild(box);
        return frag;
    }

    function todayCard(d) {
        const list = d.overview.suggestions;
        if (!list.length) return null;
        const card = h('div', 'card wk-today');
        card.appendChild(h('div', 'mn-stat-l', 'Practise today'));
        list.forEach((x) => {
            const s = d.skills.find((k) => k.id === x.skill_id);
            if (!s) return;
            const row = h('div', 'sk-suggest');
            const text = h('div', 'sk-step-text');
            text.append(h('strong', null, s.name), h('span', 'muted', [x.why, x.next_step].filter(Boolean).join(' · ')));
            const acts = h('div', 'set-actions');
            acts.appendChild(btn('Start', () => coach(x.next_step ? PROMPTS.teach(s, x.next_step) : PROMPTS.quiz(s)), 'link-btn', `start:${s.id}`, `Start practising ${s.name} in chat`));
            acts.appendChild(logButton(s, 'today'));
            row.append(text, acts);
            card.appendChild(row);
            // the form opens under the suggestion only when its own list is not showing it too
            if (S.form === `practice:${s.id}` && S.ui.view === 'learn' && S.ui.open !== s.id) card.appendChild(practiceForm(s));
        });
        return card;
    }

    function view() {
        const d = S.data, root = h('div', 'mn-view');
        const o = d.overview;
        const grid = h('div', 'mn-grid');
        grid.append(
            stat('Skills', String(o.skills), `${o.growing} growing`),
            stat('Streak', plural(o.streak_days, 'day'), o.streak_days ? 'keep it going' : 'log practice to start'),
            stat('This week', `${o.minutes_week} min`, o.minutes_total < 60 ? `${o.minutes_total} min in total` : `${Math.round(o.minutes_total / 6) / 10} h in total`),
            stat('Plan steps', `${o.steps_done}/${o.steps_total}`, 'completed'),
        );
        root.appendChild(grid);
        const today = todayCard(d);
        if (today) root.appendChild(today);
        root.appendChild(seg('Skills sections', [['skills', 'My skills'], ['learn', 'Learning']], S.ui.view, (v) => { S.ui.view = v; S.form = null; paint(); }, 'sk:view'));
        root.appendChild(S.ui.view === 'learn' ? learnView(d) : skillsView(d));
        return root;
    }

    window.TapanLearn = { render(panel) { K.mount(panel); }, _state: S };
}());
