/* ==========================================================================
   Password visibility toggle ("eye" button)
   Enhances every <input type="password"> on the page automatically:
   • joins an existing Bootstrap .input-group, or wraps the field in one
   • eye / eye-slash icon, aria-pressed + aria-label for screen readers
   • keeps focus and caret position when toggled
   • re-hides the password just before the form submits (so browsers never
     save or autofill it as plain text)
   Opt out per field with data-no-toggle.
   ========================================================================== */
(() => {
  'use strict';

  const ICON = { hidden: 'bi-eye', visible: 'bi-eye-slash' };

  const makeButton = (input) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn pw-toggle';
    button.setAttribute('aria-controls', input.id || '');
    button.innerHTML = '<i class="bi" aria-hidden="true"></i>';
    return button;
  };

  const render = (input, button) => {
    const visible = input.type === 'text';
    button.querySelector('i').className = `bi ${visible ? ICON.visible : ICON.hidden}`;
    button.setAttribute('aria-pressed', String(visible));
    button.setAttribute('aria-label', visible ? 'Hide password' : 'Show password');
    button.title = visible ? 'Hide password' : 'Show password';
  };

  const enhance = (input) => {
    if (input.dataset.pwEnhanced || input.hasAttribute('data-no-toggle')) return;
    input.dataset.pwEnhanced = '1';

    let group = input.parentElement;
    if (!group.classList.contains('input-group')) {
      group = document.createElement('div');
      group.className = 'input-group pw-group';
      // Move spacing utilities (mb-2, mb-3…) from the input to the wrapper so layout is unchanged.
      [...input.classList].filter((c) => /^m[btsexy]?-\d$/.test(c)).forEach((c) => {
        input.classList.remove(c);
        group.classList.add(c);
      });
      input.replaceWith(group);
      group.append(input);
    }

    const button = makeButton(input);
    group.append(button);
    render(input, button);

    button.addEventListener('click', () => {
      const { selectionStart, selectionEnd } = input;
      input.type = input.type === 'password' ? 'text' : 'password';
      render(input, button);
      input.focus();
      try { input.setSelectionRange(selectionStart, selectionEnd); } catch { /* some browsers disallow */ }
    });

    input.form?.addEventListener('submit', () => {
      input.type = 'password';
      render(input, button);
    });
  };

  const run = () => document.querySelectorAll('input[type="password"]').forEach(enhance);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', run);
  else run();
})();
