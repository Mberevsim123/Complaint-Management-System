/* ==========================================================================
   Portal behaviours — declarative, CSP-friendly (no inline scripts/handlers).
   Hooks:  data-confirm · data-action="print" · data-autosubmit · data-charts
           data-bulk (+ -all/-item/-count/-submit/-action/-value) · data-copilot
   ========================================================================== */
(() => {
  'use strict';

  const csrf = () => document.querySelector('meta[name="csrf-token"]')?.content || '';
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

  // ── confirmations (forms and buttons) ──────────────────────────────────
  document.addEventListener('submit', (event) => {
    const form = event.target;
    const message = form.dataset.confirm || event.submitter?.dataset.confirm;
    if (message && !window.confirm(message)) event.preventDefault();
  }, true);

  // ── small declarative actions ──────────────────────────────────────────
  document.addEventListener('click', (event) => {
    if (event.target.closest('[data-action="print"]')) window.print();
    if (event.target.closest('#sidebarToggle')) document.body.classList.toggle('sidebar-collapsed');
  });
  document.addEventListener('change', (event) => {
    if (event.target.matches('[data-autosubmit]')) event.target.form?.submit();
  });

  // ── live clock ─────────────────────────────────────────────────────────
  const clock = document.getElementById('liveClock');
  if (clock) {
    const tick = () => { clock.textContent = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }); };
    tick();
    setInterval(tick, 1000);
  }

  // ── charts ─────────────────────────────────────────────────────────────
  const COLORS = ['#2563eb', '#10b981', '#f97316', '#ef4444', '#8b5cf6', '#06b6d4', '#64748b', '#eab308'];
  const getJSON = (url) => fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
    .then((r) => (r.ok ? r.json() : []));

  async function loadCharts() {
    if (!window.Chart || !document.querySelector('[data-charts]')) return;
    Chart.defaults.font.family = 'Inter, system-ui, -apple-system, Segoe UI, sans-serif';
    Chart.defaults.color = '#64748b';
    Chart.defaults.plugins.legend.labels.usePointStyle = true;
    const [cat, status, trend] = await Promise.all(['/api/analytics/categories', '/api/analytics/status', '/api/analytics/trend'].map(getJSON));
    const make = (id, config) => { const el = document.getElementById(id); if (el) new Chart(el, config); };
    const grid = { y: { beginAtZero: true, ticks: { precision: 0 }, grid: { color: '#eef2f7' } }, x: { grid: { display: false } } };
    make('categoryChart', { type: 'doughnut', data: { labels: cat.map((x) => x.category), datasets: [{ data: cat.map((x) => x.count), backgroundColor: COLORS, borderWidth: 0 }] }, options: { cutout: '62%', plugins: { legend: { position: 'right' } } } });
    make('statusChart', { type: 'doughnut', data: { labels: status.map((x) => x.status), datasets: [{ data: status.map((x) => x.count), backgroundColor: COLORS, borderWidth: 0 }] }, options: { cutout: '58%', plugins: { legend: { position: 'right' } } } });
    make('trendChart', { type: 'line', data: { labels: trend.map((x) => x.month), datasets: [
      { label: 'Received', data: trend.map((x) => x.received), tension: 0.38, fill: true, borderColor: '#2563eb', backgroundColor: 'rgba(37,99,235,.10)' },
      { label: 'Resolved', data: trend.map((x) => x.resolved), tension: 0.38, fill: true, borderColor: '#10b981', backgroundColor: 'rgba(16,185,129,.10)' },
    ] }, options: { responsive: true, plugins: { legend: { position: 'top' } }, scales: grid } });
    make('resolutionChart', { type: 'bar', data: { labels: trend.map((x) => x.month), datasets: [{ label: 'Resolved', data: trend.map((x) => x.resolved), backgroundColor: '#10b981', borderRadius: 8 }] }, options: { plugins: { legend: { display: false } }, scales: grid } });
  }
  window.addEventListener('load', loadCharts);

  // ── bulk selection ─────────────────────────────────────────────────────
  $$('[data-bulk]').forEach((form) => {
    const items = $$('[data-bulk-item]', form);
    const all = form.querySelector('[data-bulk-all]');
    const count = form.querySelector('[data-bulk-count]');
    const submit = form.querySelector('[data-bulk-submit]');
    const action = form.querySelector('[data-bulk-action]');
    const value = form.querySelector('[data-bulk-value]');
    const sync = () => {
      const n = items.filter((i) => i.checked).length;
      if (count) count.textContent = `${n} selected`;
      if (submit) submit.disabled = n === 0;
      if (all) { all.checked = n > 0 && n === items.length; all.indeterminate = n > 0 && n < items.length; }
    };
    const syncValue = () => {
      if (!action || !value) return;
      const groups = $$('optgroup', value);
      groups.forEach((g) => { g.hidden = g.dataset.for !== action.value; g.disabled = g.dataset.for !== action.value; });
      value.hidden = !groups.some((g) => !g.hidden);
      const first = value.querySelector('optgroup:not([disabled]) option');
      if (first) value.value = first.value;
    };
    all?.addEventListener('change', () => { items.forEach((i) => { i.checked = all.checked; }); sync(); });
    items.forEach((i) => i.addEventListener('change', sync));
    action?.addEventListener('change', syncValue);
    sync();
    syncValue();
  });

  // ── complainant portal ─────────────────────────────────────────────────
  const shell = document.querySelector('[data-up-shell]');
  if (shell) {
    const setNav = (open) => {
      shell.classList.toggle('is-nav-open', open);
      document.querySelector('[data-up-toggle]')?.setAttribute('aria-expanded', String(open));
    };
    document.addEventListener('click', (event) => {
      if (event.target.closest('[data-up-toggle]')) setNav(!shell.classList.contains('is-nav-open'));
      else if (event.target.closest('[data-up-close]')) setNav(false);
    });
    document.addEventListener('keydown', (event) => { if (event.key === 'Escape') setNav(false); });
  }

  // "Ask Atlas" buttons anywhere open the assistant console
  document.addEventListener('click', (event) => {
    if (!event.target.closest('[data-atlas-open]')) return;
    shell?.classList.remove('is-nav-open');
    window.Atlas?.console?.toggle(true);
  });

  // accessible tabs, deep-linkable via #hash (e.g. /user/profile#security)
  $$('[data-tabs]').forEach((list) => {
    const tabs = $$('[data-tab]', list);
    const show = (key, focus = false) => {
      const target = tabs.find((t) => t.dataset.tab === key);
      if (!target) return;
      tabs.forEach((t) => {
        const active = t === target;
        t.setAttribute('aria-selected', String(active));
        t.tabIndex = active ? 0 : -1;
        const pane = document.getElementById(t.getAttribute('aria-controls'));
        if (pane) pane.hidden = !active;
      });
      if (focus) target.focus();
      history.replaceState(null, '', `#${key}`);
    };
    tabs.forEach((t) => t.addEventListener('click', () => show(t.dataset.tab)));
    list.addEventListener('keydown', (event) => {
      const i = tabs.findIndex((t) => t.getAttribute('aria-selected') === 'true');
      if (event.key === 'ArrowRight') show(tabs[(i + 1) % tabs.length].dataset.tab, true);
      if (event.key === 'ArrowLeft') show(tabs[(i - 1 + tabs.length) % tabs.length].dataset.tab, true);
    });
    document.addEventListener('click', (event) => {
      const go = event.target.closest('[data-tab-go]');
      if (go) show(go.dataset.tabGo);
    });
    const fromHash = window.location.hash.slice(1);
    const selected = tabs.find((t) => t.getAttribute('aria-selected') === 'true');
    if (fromHash && tabs.some((t) => t.dataset.tab === fromHash) && selected?.dataset.tab === 'overview') show(fromHash);
  });

  // password strength meter
  $$('[data-strength]').forEach((input) => {
    const meter = document.getElementById(input.dataset.strength);
    const label = input.closest('.up-field')?.querySelector('[data-strength-label]');
    const words = ['8+ characters with letters and numbers.', 'Weak', 'Fair', 'Good', 'Strong'];
    input.addEventListener('input', () => {
      const v = input.value;
      let score = 0;
      if (v.length >= 8) score += 1;
      if (/[a-z]/i.test(v) && /\d/.test(v)) score += 1;
      if (v.length >= 12) score += 1;
      if (/[^a-z0-9]/i.test(v) && /[A-Z]/.test(v)) score += 1;
      score = v ? Math.max(1, score) : 0;
      meter.dataset.score = String(score);
      if (label) label.textContent = words[score];
    });
  });

  // help-centre filter
  const faqFilter = document.querySelector('[data-faq-filter]');
  if (faqFilter) {
    const items = $$('[data-faq-item]');
    const none = document.querySelector('[data-faq-empty]');
    faqFilter.addEventListener('input', () => {
      const term = faqFilter.value.trim().toLowerCase();
      let shown = 0;
      items.forEach((item) => {
        const match = !term || item.dataset.text.includes(term);
        item.hidden = !match;
        if (match) { shown += 1; if (term) item.open = true; }
      });
      if (none) none.hidden = shown > 0;
    });
  }

  // ── staff AI copilot ───────────────────────────────────────────────────
  $$('[data-copilot]').forEach((panel) => {
    const button = panel.querySelector('[data-copilot-run]');
    const output = panel.querySelector('[data-copilot-output]');
    const target = document.querySelector('[data-copilot-target]');
    const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };

    button?.addEventListener('click', async () => {
      button.disabled = true;
      const label = button.innerHTML;
      button.textContent = 'Thinking…';
      try {
        const res = await fetch(panel.dataset.copilot, { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRFToken': csrf(), Accept: 'application/json' } });
        if (!res.ok) throw new Error(res.status === 429 ? 'Please wait a moment before asking again.' : `Copilot unavailable (HTTP ${res.status}).`);
        const data = await res.json();
        const risk = { low: 'text-bg-success', medium: 'text-bg-warning', high: 'text-bg-danger' }[data.risk] || 'text-bg-secondary';
        const source = data.source === 'rules' ? 'Rules engine' : `AI · ${data.source}${data.model ? ` (${data.model})` : ''}`;
        const reply = el('pre', 'border rounded p-2 bg-light small mb-2', data.reply);
        reply.style.whiteSpace = 'pre-wrap';
        const use = el('button', 'btn btn-sm btn-primary', 'Use this reply');
        use.type = 'button';
        use.addEventListener('click', () => { if (target) { target.value = data.reply; target.focus(); } });
        const head = el('div', 'd-flex gap-2 align-items-center mb-2');
        head.append(el('span', `badge ${risk}`, `Risk: ${data.risk}`), el('span', 'badge text-bg-light border', source));
        output.replaceChildren(head, el('p', 'mb-1 text-body', data.summary), el('p', 'mb-2 text-body', `Next step: ${data.next_step}`), reply, use);
        output.classList.remove('text-muted');
      } catch (err) {
        output.replaceChildren(el('span', 'text-danger', err.message));
      } finally {
        button.disabled = false;
        button.innerHTML = label;
      }
    });
  });
})();
