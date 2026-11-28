/* ==========================================================================
   Complaint composer — progressive enhancement (the form works without JS).
   Steps · counters · live preview · instant triage · dropzone · submit guard
   ========================================================================== */
(() => {
  'use strict';

  const form = document.querySelector('[data-composer]');
  if (!form) return;

  const $ = (sel, root = form) => root.querySelector(sel);
  const $$ = (sel, root = form) => [...root.querySelectorAll(sel)];
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
  const sla = JSON.parse(form.dataset.sla || '{}');
  const maxBytes = Number(form.dataset.maxMb || 8) * 1024 * 1024;
  const ALLOWED = ['jpg', 'jpeg', 'png', 'pdf', 'doc', 'docx'];

  const title = $('input[name="title"]');
  const description = $('textarea[name="description"]');
  const location = $('input[name="location"]');
  const date = $('input[name="occurred_on"]');
  const fileInput = $('input[type="file"]');
  const preview = (key) => document.querySelector(`[data-preview="${key}"]`);
  const setText = (key, value) => { const el = preview(key); if (el) el.textContent = value; };

  const selectedCategory = () => $('input[name="category"]:checked');
  const selectedPriority = () => $('input[name="priority"]:checked')?.value || 'Medium';

  // ── date guard: no future dates ────────────────────────────────────────
  if (date) {
    const today = new Date();
    date.max = new Date(today.getTime() - today.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  }

  // ── character counters ─────────────────────────────────────────────────
  $$('[data-counter-for]').forEach((counter) => {
    const input = document.getElementById(counter.dataset.counterFor);
    const max = Number(counter.dataset.max);
    const min = Number(counter.dataset.min || 0);
    const sync = () => {
      const n = input.value.length;
      counter.textContent = min && n < min ? `${n} / ${max} · at least ${min}` : `${n} / ${max}`;
      counter.classList.toggle('is-low', (min && n > 0 && n < min) || n > max * 0.92);
    };
    input.addEventListener('input', sync);
    form.addEventListener('change', sync);
    window.addEventListener('pageshow', sync);   // values restored by the browser (Back button)
    sync();
  });

  // ── steps + live preview ───────────────────────────────────────────────
  const steps = Object.fromEntries($$('[data-step]', document).map((el) => [el.dataset.step, el]));
  function refresh() {
    const cat = selectedCategory()?.closest('[data-tile]');
    const priority = selectedPriority();
    setText('title', title.value.trim() || 'Your subject will appear here');
    setText('category', cat?.dataset.name || '—');
    setText('department', cat?.dataset.department || '—');
    setText('priority', priority);
    setText('sla', sla[priority] ? `${sla[priority]} hours` : '—');
    setText('location', location.value.trim() || '—');
    setText('evidence', fileInput.files[0]?.name || 'None');

    const done = {
      category: Boolean(cat),
      details: title.value.trim().length >= 5 && description.value.trim().length >= 20,
      evidence: Boolean(fileInput.files[0]) || (Boolean(cat) && title.value.trim().length >= 5 && description.value.trim().length >= 20),
    };
    done.review = done.category && done.details;
    let currentSet = false;
    for (const key of ['category', 'details', 'evidence', 'review']) {
      const el = steps[key];
      if (!el) continue;
      const isDone = key === 'review' ? false : done[key];
      el.classList.toggle('is-done', isDone);
      const isCurrent = !isDone && !currentSet;
      el.classList.toggle('is-current', isCurrent);
      if (isCurrent) currentSet = true;
    }
  }
  form.addEventListener('input', refresh);
  form.addEventListener('change', refresh);

  // ── instant triage (debounced) ─────────────────────────────────────────
  const suggest = document.querySelector('[data-suggest]');
  const suggestText = document.querySelector('[data-suggest-text]');
  const tips = document.querySelector('[data-tips]');
  let suggestion = null;
  let timer = null;
  let inflight = null;

  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };

  async function triage() {
    const text = `${title.value} ${description.value}`.trim();
    if (text.split(/\s+/).length < 4) return;
    inflight?.abort();
    inflight = new AbortController();
    try {
      const res = await fetch(form.dataset.triageUrl, {
        method: 'POST', credentials: 'same-origin', signal: inflight.signal,
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf, Accept: 'application/json' },
        body: JSON.stringify({ title: title.value, description: description.value }),
      });
      if (!res.ok) return;
      const data = await res.json();
      if (!data.ready) return;
      suggestion = data;
      $$('[data-tile]').forEach((t) => t.classList.toggle('is-suggested', Number(t.dataset.tile) === data.category_id));
      const current = Number(selectedCategory()?.value || 0);
      const differs = data.category_id && current !== data.category_id;
      const urgencyUp = ['High', 'Critical'].includes(data.priority) && selectedPriority() !== data.priority;
      if (differs || urgencyUp) {
        suggestText.textContent = `${differs ? `This looks like a ${data.category} issue (handled by ${data.department})` : `Category looks right`}`
          + `${urgencyUp ? `, and it may deserve ${data.priority} urgency` : ''}. Confidence ${data.confidence}%.`;
        suggest.hidden = false;
      } else {
        suggest.hidden = true;
      }
      if (data.location_hint && !location.value.trim()) location.placeholder = `e.g. ${data.location_hint}`;
      tips.replaceChildren(...(data.tips || []).map((tip) => {
        const box = el('div', 'up-tip');
        const head = el('strong');
        head.append(el('i', 'bi bi-lightbulb'), document.createTextNode(` ${tip.title}`));
        box.append(head, el('span', null, tip.body));
        return box;
      }));
    } catch (err) {
      if (err.name !== 'AbortError') console.warn('triage unavailable', err);
    }
  }
  const scheduleTriage = () => { clearTimeout(timer); timer = setTimeout(triage, 650); };
  title.addEventListener('input', scheduleTriage);
  description.addEventListener('input', scheduleTriage);

  document.querySelector('[data-suggest-apply]')?.addEventListener('click', () => {
    if (!suggestion) return;
    const radio = $(`input[name="category"][value="${suggestion.category_id}"]`);
    if (radio) radio.checked = true;
    if (['High', 'Critical'].includes(suggestion.priority)) {
      const p = $(`input[name="priority"][value="${suggestion.priority}"]`);
      if (p) p.checked = true;
    }
    suggest.hidden = true;
    refresh();
  });

  // ── dropzone ───────────────────────────────────────────────────────────
  const zone = $('[data-dropzone]');
  const card = $('[data-file-preview]');
  const thumb = $('[data-file-thumb]');
  const fileError = $('[data-file-error]');
  const human = (bytes) => (bytes > 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`);
  let objectUrl = null;

  function showFile() {
    const file = fileInput.files[0];
    fileError.hidden = true;
    if (objectUrl) { URL.revokeObjectURL(objectUrl); objectUrl = null; }
    if (!file) { card.classList.remove('is-visible'); zone.classList.remove('is-filled'); refresh(); return; }
    const ext = file.name.split('.').pop().toLowerCase();
    const problem = !ALLOWED.includes(ext) ? 'Only JPG, PNG, PDF, DOC or DOCX files are allowed.'
      : file.size > maxBytes ? `That file is ${human(file.size)} — the limit is ${human(maxBytes)}.` : null;
    if (problem) {
      fileInput.value = '';
      fileError.replaceChildren(el('i', 'bi bi-exclamation-circle'), document.createTextNode(` ${problem}`));
      fileError.hidden = false;
      card.classList.remove('is-visible');
      zone.classList.remove('is-filled');
      refresh();
      return;
    }
    $('[data-file-name]').textContent = file.name;
    $('[data-file-size]').textContent = `${human(file.size)} · ${ext.toUpperCase()}`;
    if (file.type.startsWith('image/')) {
      objectUrl = URL.createObjectURL(file);
      const img = el('img', 'up-file__thumb');
      img.src = objectUrl;
      img.alt = '';
      thumb.replaceChildren(img);
    } else {
      thumb.replaceChildren(el('i', `bi ${ext === 'pdf' ? 'bi-file-earmark-pdf' : 'bi-file-earmark-word'}`));
    }
    card.classList.add('is-visible');
    zone.classList.add('is-filled');
    refresh();
  }
  fileInput.addEventListener('change', showFile);
  ['dragenter', 'dragover'].forEach((type) => zone.addEventListener(type, (e) => { e.preventDefault(); zone.classList.add('is-over'); }));
  ['dragleave', 'drop'].forEach((type) => zone.addEventListener(type, () => zone.classList.remove('is-over')));
  zone.addEventListener('drop', (e) => {
    e.preventDefault();
    if (e.dataTransfer?.files?.length) { fileInput.files = e.dataTransfer.files; showFile(); }
  });
  $('[data-file-clear]')?.addEventListener('click', () => { fileInput.value = ''; showFile(); });

  // ── submit guard: inline validation + no double submits ───────────────
  form.addEventListener('submit', (event) => {
    const problems = [];
    if (!selectedCategory()) problems.push('choose a category');
    if (title.value.trim().length < 5) problems.push('add a subject (5+ characters)');
    if (description.value.trim().length < 20) problems.push('describe what happened (20+ characters)');
    if (problems.length) {
      event.preventDefault();
      const first = !selectedCategory() ? $('.up-tiles') : title.value.trim().length < 5 ? title : description;
      first.scrollIntoView({ behavior: 'smooth', block: 'center' });
      (first.focus ? first : $('input[name="category"]'))?.focus?.();
      const alertBox = $('[data-form-alert]');
      alertBox.replaceChildren(el('i', 'bi bi-exclamation-circle'), document.createTextNode(` Almost there — please ${problems.join(', ')}.`));
      alertBox.hidden = false;
      return;
    }
    $('[data-form-alert]').hidden = true;
    const button = $('[data-submit]');
    button.disabled = true;
    button.replaceChildren(el('span', 'spinner-border spinner-border-sm'), document.createTextNode(' Submitting…'));
  });

  refresh();
  if (title.value || description.value) triage();
})();
