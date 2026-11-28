/* ==========================================================================
   Atlas agent console
   ─────────────────────────────────────────────────────────────────────────
   • h()        — tiny DOM factory (no innerHTML for user/agent data)
   • Markup     — safe micro-markdown: **bold**, *italic*, paragraphs, line breaks
   • Cards      — renderer registry keyed by card.type (extend: Cards.register)
   • AgentApi   — fetch wrapper with CSRF + timeout
   • Transcript — sessionStorage persistence across page navigations
   • AtlasConsole — the UI controller
   ========================================================================== */
(() => {
  'use strict';

  const root = document.getElementById('atlas');
  if (!root) return;

  // ── h(): element factory ──────────────────────────────────────────────
  const h = (tag, props = {}, ...children) => {
    const [name, ...classes] = tag.split('.');
    const el = document.createElement(name || 'div');
    if (classes.length) el.className = classes.join(' ');
    for (const [key, value] of Object.entries(props || {})) {
      if (value == null || value === false) continue;
      if (key === 'class') el.className += ` ${value}`;
      else if (key === 'style') Object.assign(el.style, value);
      else if (key.startsWith('on')) el.addEventListener(key.slice(2).toLowerCase(), value);
      else el.setAttribute(key, value === true ? '' : value);
    }
    for (const child of children.flat(Infinity)) {
      if (child == null || child === false) continue;
      el.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return el;
  };

  // ── Markup: safe micro-markdown (builds nodes, never parses HTML) ─────
  const Markup = {
    inline(text) {
      const out = [];
      const pattern = /\*\*(.+?)\*\*|\*(.+?)\*/g;
      let last = 0;
      for (const match of text.matchAll(pattern)) {
        if (match.index > last) out.push(text.slice(last, match.index));
        out.push(match[1] != null ? h('strong', {}, match[1]) : h('em', {}, match[2]));
        last = match.index + match[0].length;
      }
      if (last < text.length) out.push(text.slice(last));
      return out;
    },
    render(text = '') {
      return text.split(/\n{2,}/).map((para) =>
        h('p', {}, para.split('\n').flatMap((line, i) => (i ? [h('br'), ...Markup.inline(line)] : Markup.inline(line)))));
    },
  };

  const slug = (value = '') => String(value).toLowerCase().replace(/[^a-z]+/g, '-');
  const pill = (label, variant = label) => h('span.atlas-pill', { class: `atlas-pill--${slug(variant)}` }, label);
  const field = (label, value) => h('div.atlas-field', {}, h('span', {}, label), h('b', {}, value ?? '—'));
  const clock = () => new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

  // ── Cards: renderer registry ──────────────────────────────────────────
  const Cards = {
    registry: new Map(),
    register(type, render) { this.registry.set(type, render); return this; },
    render(card, ctx) {
      const renderer = this.registry.get(card.type);
      return renderer ? renderer(card, ctx) : null;
    },
  };

  Cards
    .register('analysis', (c) => h('div.atlas-card', {},
      h('div.atlas-card__head', {},
        h('span.atlas-card__kicker', {}, c.final ? 'Ready to file' : 'AI triage'),
        h('span', {}, h('span.atlas-engine', { title: 'Engine that produced this triage' },
          c.source && c.source !== 'rules' ? `AI · ${c.source}` : 'Rules'), ' ', pill(c.priority))),
      h('div.atlas-grid', {},
        field('Category', c.category),
        field('Routed to', c.department),
        field('Sentiment', c.sentiment),
        field('Response target', `${c.sla_hours}h`)),
      h('div.atlas-field', { style: { marginTop: '10px' } },
        h('span', {}, `Classifier confidence · ${c.confidence}%`),
        h('div.atlas-meter', { role: 'meter', 'aria-valuenow': c.confidence, 'aria-valuemin': 0, 'aria-valuemax': 100 },
          h('i', { style: { width: `${Math.max(4, Math.min(100, c.confidence))}%` } }))),
      c.summary && h('p.atlas-summary', {}, `“${c.summary}”`),
      c.rationale && h('p.atlas-rationale', {}, h('i.bi.bi-lightbulb'), ' ', c.rationale),
      c.signals?.length > 0 && h('div.atlas-signals', {}, c.signals.map((s) => h('span', {}, s)))))

    .register('ticket', (t, ctx) => h('div.atlas-card', {},
      h('div.atlas-card__head', {},
        h('span.atlas-ticket__id', {}, t.ticket_id),
        h('span', {}, pill(t.status), ' ', t.overdue ? pill('Overdue') : pill(t.priority))),
      h('div.atlas-ticket__title', {}, t.title),
      h('div.atlas-grid', {},
        field('Department', t.department),
        field('Priority', t.priority),
        field('Response due', t.sla_due || '—'),
        field('Last activity', t.updated)),
      t.last_event && h('div.atlas-ticket__event', {}, h('i.bi.bi-clock-history'), ' ', t.last_event),
      h('a.atlas-ticket__link', { href: ctx.trackUrl(t.ticket_id) }, 'Open ticket ', h('i.bi.bi-arrow-right'))))

    .register('tip', (c) => h('div.atlas-card.atlas-card--tip', {},
      h('div.atlas-card__head', {}, h('span.atlas-card__kicker', {}, h('i.bi.bi-lightbulb'), ' ', c.title || 'Suggestion')),
      h('div', {}, c.body)));

  // ── Trace: sensor → layer → actuator explanation ──────────────────────
  const Trace = {
    render(trace) {
      if (!trace?.percept) return null;
      const p = trace.percept;
      const entities = Object.entries(p.entities || {}).flatMap(([k, v]) => v.map((x) => `${k.replace(/_/g, ' ')}: ${x}`));
      const row = (label, items) => h('div.atlas-trace__row', {}, h('b', {}, label), items);
      return h('div.atlas-trace', { 'aria-label': 'Agent reasoning' },
        row('Sensed', [h('code', {}, `intent:${p.intent} ${Math.round(p.confidence * 100)}%`),
          h('code', {}, `sentiment:${p.sentiment}`), h('code', {}, `urgency:${p.urgency}`),
          p.distress && h('code', {}, 'distress'),
          p.open_tickets ? h('code', {}, `open:${p.open_tickets}`) : null,
          p.overdue ? h('code', {}, `overdue:${p.overdue}`) : null]),
        entities.length > 0 && row('Entities', entities.map((e) => h('code', {}, e))),
        row('Engine', [h('code', {}, trace.engine || 'rules'),
          p.ai ? h('code', {}, `${p.ai.model || ''} · ${p.ai.latency_ms ?? '?'}ms`) : null,
          p.language && p.language !== 'en' ? h('code', {}, `lang:${p.language}`) : null]),
        row('Layers', (trace.layers || []).map((l) => h('code', { class: `is-layer-${l}` }, l))),
        trace.actuators?.length > 0 && row('Acted', trace.actuators.map((a) => h('code.is-actuator', {}, a))));
    },
  };

  // ── AgentApi ──────────────────────────────────────────────────────────
  const AgentApi = {
    csrf: document.querySelector('meta[name="csrf-token"]')?.content || '',
    async request(url, { method = 'GET', body, timeout = 20000 } = {}) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeout);
      try {
        const res = await fetch(url, {
          method,
          credentials: 'same-origin',
          signal: controller.signal,
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': this.csrf, Accept: 'application/json' },
          body: body ? JSON.stringify(body) : undefined,
        });
        if (res.redirected || res.status === 401) throw new Error('Your session has expired — please sign in again.');
        if (!res.ok) throw new Error(`The assistant is unavailable right now (HTTP ${res.status}).`);
        return await res.json();
      } catch (err) {
        throw err.name === 'AbortError' ? new Error('The assistant took too long to respond. Please try again.') : err;
      } finally {
        clearTimeout(timer);
      }
    },
  };

  // ── Transcript persistence (per user, per browser tab session) ────────
  class Transcript {
    #key;
    constructor(userId) { this.#key = `atlas:v2:${userId}`; }
    load() { try { return JSON.parse(sessionStorage.getItem(this.#key)) || { turns: [], open: false, insight: false }; } catch { return { turns: [], open: false, insight: false }; } }
    save(state) { try { sessionStorage.setItem(this.#key, JSON.stringify({ ...state, turns: state.turns.slice(-60) })); } catch { /* quota: ignore */ } }
    clear() { sessionStorage.removeItem(this.#key); }
  }

  // ── AtlasConsole ──────────────────────────────────────────────────────
  class AtlasConsole {
    #ui; #store; #state; #busy = false; #ctx;

    constructor(el) {
      const $ = (name) => el.querySelector(`[data-atlas="${name}"]`);
      this.#ui = { el, panel: el.querySelector('.atlas-panel'), stream: $('stream'), chips: $('chips'), form: $('composer'),
        input: $('input'), send: $('send'), counter: $('counter'), badge: $('badge'), insight: $('insight'),
        launcher: el.querySelector('.atlas-launcher') };
      this.#ctx = { trackUrl: (id) => el.dataset.trackUrl.replace('__ID__', encodeURIComponent(id)), initial: el.dataset.initial || 'U' };
      this.#store = new Transcript(el.dataset.user);
      this.#state = this.#store.load();
      this.#bind();
      this.#restore();
    }

    // lifecycle
    #bind() {
      const { el, form, input } = this.#ui;
      el.querySelectorAll('[data-atlas="toggle"]').forEach((b) => b.addEventListener('click', () => this.toggle()));
      el.querySelector('[data-atlas="reset"]').addEventListener('click', () => this.reset());
      this.#ui.insight.addEventListener('click', () => this.#setInsight(!this.#state.insight));
      form.addEventListener('submit', (e) => { e.preventDefault(); this.send(input.value); });
      input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); this.send(input.value); }
      });
      input.addEventListener('input', () => this.#syncComposer());
      el.addEventListener('keydown', (e) => { if (e.key === 'Escape' && this.#state.open) this.toggle(false); });
    }

    #restore() {
      this.#state.turns.forEach((turn) => this.#paint(turn, { animate: false }));
      const last = this.#state.turns.at(-1);
      if (last?.role === 'agent') this.#renderChips(last.quick_replies);
      this.#setInsight(this.#state.insight);
      this.toggle(this.#state.open, { silent: true });
      if (!this.#state.turns.length) this.#brief();
      this.#syncComposer();
    }

    // public actions
    toggle(force, { silent = false } = {}) {
      const open = force ?? !this.#state.open;
      this.#state.open = open;
      this.#ui.el.classList.toggle('is-open', open);
      this.#ui.panel.hidden = !open;
      this.#ui.launcher.setAttribute('aria-expanded', String(open));
      if (open) { this.#ui.badge.hidden = true; this.#scroll(); if (!silent) this.#ui.input.focus(); }
      this.#persist();
    }

    async send(raw) {
      const message = raw.trim();
      if (!message || this.#busy) return;
      this.#ui.input.value = '';
      this.#syncComposer();
      this.#record({ role: 'user', text: message, at: clock() });
      await this.#converse(() => AgentApi.request(this.#ui.el.dataset.endpointMessage, { method: 'POST', body: { message } }));
    }

    async reset() {
      try { await AgentApi.request(this.#ui.el.dataset.endpointReset, { method: 'POST' }); } catch { /* still reset locally */ }
      this.#state.turns = [];
      this.#ui.stream.replaceChildren();
      this.#renderChips([]);
      this.#persist();
      await this.#brief();
    }

    // conversation plumbing
    async #brief() {
      await this.#converse(() => AgentApi.request(this.#ui.el.dataset.endpointBriefing), { quiet: true });
      if (!this.#state.open) this.#ui.badge.hidden = false;
    }

    async #converse(call, { quiet = false } = {}) {
      this.#setBusy(true);
      this.#renderChips([]);
      const typing = quiet ? null : this.#typing();
      const started = performance.now();
      try {
        const data = await call();
        const wait = Math.max(0, 380 - (performance.now() - started)); // natural pacing
        await new Promise((r) => setTimeout(r, wait));
        typing?.remove();
        this.#record({ role: 'agent', text: data.reply, mood: data.mood, cards: data.cards, trace: data.trace,
          quick_replies: data.quick_replies, at: clock() });
        this.#renderChips(data.quick_replies);
        if (data.done) document.dispatchEvent(new CustomEvent('atlas:ticket-created', { detail: { ticketId: data.ticket_id } }));
      } catch (err) {
        typing?.remove();
        this.#paint({ role: 'agent', text: err.message || 'Something went wrong. Please try again.', mood: 'error', at: clock() });
      } finally {
        this.#setBusy(false);
      }
    }

    #record(turn) {
      this.#state.turns.push(turn);
      this.#persist();
      this.#paint(turn);
    }

    // rendering
    #paint(turn, { animate = true } = {}) {
      const isUser = turn.role === 'user';
      const cards = (turn.cards || []).map((c) => Cards.render(c, this.#ctx)).filter(Boolean);
      const node = h('article.atlas-msg', { class: isUser ? 'atlas-msg--user' : `atlas-msg--agent atlas-msg--${turn.mood || 'neutral'}`,
        style: animate ? null : { animation: 'none' } },
        h('div.atlas-msg__avatar', { 'aria-hidden': 'true' }, isUser ? this.#ctx.initial : h('i.bi.bi-stars')),
        h('div.atlas-msg__body', {},
          turn.text && h('div.atlas-bubble', {}, isUser ? turn.text : Markup.render(turn.text)),
          cards,
          !isUser && Trace.render(turn.trace),
          h('div.atlas-msg__meta', {}, isUser ? 'You' : 'Atlas', ' · ', turn.at || '')));
      this.#ui.stream.append(node);
      this.#scroll();
    }

    #typing() {
      const node = h('article.atlas-msg.atlas-msg--agent', { 'aria-label': 'Atlas is thinking' },
        h('div.atlas-msg__avatar', {}, h('i.bi.bi-stars')),
        h('div.atlas-bubble.atlas-typing', {}, h('span'), h('span'), h('span')));
      this.#ui.stream.append(node);
      this.#scroll();
      return node;
    }

    #renderChips(chips = []) {
      this.#ui.chips.replaceChildren(...(chips || []).map((label, i) =>
        h('button.atlas-chip', { type: 'button', style: { animationDelay: `${i * 40}ms` }, onClick: () => this.send(label) }, label)));
    }

    // state helpers
    #setInsight(on) {
      this.#state.insight = on;
      this.#ui.el.classList.toggle('is-insight', on);
      this.#ui.insight.setAttribute('aria-pressed', String(on));
      this.#persist();
    }

    #setBusy(busy) {
      this.#busy = busy;
      this.#ui.el.classList.toggle('is-busy', busy);
      this.#ui.input.setAttribute('aria-busy', String(busy));
      this.#syncComposer();
    }

    #syncComposer() {
      const { input, counter, send } = this.#ui;
      input.style.height = 'auto';
      input.style.height = `${Math.min(input.scrollHeight, 160)}px`;
      const n = input.value.length;
      counter.textContent = `${n} / 2000`;
      counter.classList.toggle('is-visible', n > 1500);
      counter.classList.toggle('is-near', n > 1900);
      send.disabled = this.#busy || !input.value.trim();
    }

    #scroll() { requestAnimationFrame(() => { this.#ui.stream.scrollTop = this.#ui.stream.scrollHeight; }); }
    #persist() { this.#store.save(this.#state); }
  }

  window.Atlas = { console: new AtlasConsole(root), Cards, Markup, h };
})();
