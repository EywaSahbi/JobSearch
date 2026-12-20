() => {
  const clean = (text) => (text || '').replace(/\s+/g, ' ').trim();
  const shown = (el) => {
    if (!el || !el.isConnected) return false;
    const style = getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none') return false;
    const box = el.getBoundingClientRect();
    return box.width > 0 && box.height > 0;
  };
  const all = [];
  const walk = (root) => {
    for (const el of root.querySelectorAll('*')) {
      all.push(el);
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  };
  walk(document);
  window.__jsApplyNext = window.__jsApplyNext || 0;
  window.__jsApplyToken = window.__jsApplyToken || Math.random().toString(36).slice(2, 8);
  const mark = (el) => {
    if (!el.dataset.jsApply) el.dataset.jsApply = `${window.__jsApplyToken}-${window.__jsApplyNext++}`;
    return el.dataset.jsApply;
  };
  const textOf = (el) => clean(el.innerText || el.textContent);
  const byId = (el, id) => (el.getRootNode().getElementById ? el.getRootNode().getElementById(id) : null) || document.getElementById(id);
  const nearby = (el) => {
    let node = el;
    for (let depth = 0; depth < 3; depth += 1) {
      node = node.parentElement;
      if (!node) return '';
      const parts = [];
      for (const child of node.childNodes) {
        if (child === el || (child.contains && child.contains(el))) continue;
        if (child.nodeType === 3) parts.push(child.textContent);
        else if (child.matches && !child.matches('input, select, textarea, button, script, style')) parts.push(child.innerText || '');
      }
      const text = clean(parts.join(' '));
      if (text) return text.slice(0, 200);
    }
    return '';
  };
  const labelOf = (el) => {
    const parts = [];
    if (el.labels && el.labels.length) parts.push(...[...el.labels].map(textOf));
    const by = el.getAttribute('aria-labelledby');
    if (by) for (const id of by.split(/\s+/)) { const ref = byId(el, id); if (ref) parts.push(textOf(ref)); }
    if (el.getAttribute('aria-label')) parts.push(el.getAttribute('aria-label'));
    if (!parts.length && el.placeholder) parts.push(el.placeholder);
    if (!parts.length) parts.push(nearby(el));
    if (!clean(parts.join(' '))) parts.push(el.name || el.id || '');
    return clean(parts.join(' ')).slice(0, 300);
  };
  const hintOf = (el) => {
    const by = el.getAttribute('aria-describedby');
    return by ? clean(by.split(/\s+/).map((id) => { const ref = byId(el, id); return ref ? textOf(ref) : ''; }).join(' ')).slice(0, 200) : '';
  };
  const required = (el, label) => el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$|\(pflicht|\(required/i.test(label);

  const fields = [];
  const groups = new Map();
  for (const el of all) {
    if (!['INPUT', 'SELECT', 'TEXTAREA'].includes(el.tagName)) continue;
    const type = el.tagName === 'INPUT' ? (el.getAttribute('type') || 'text').toLowerCase() : el.tagName.toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search', 'password'].includes(type) || el.disabled) continue;
    const label = labelOf(el);
    const visibleHere = shown(el) || [...(el.labels || [])].some(shown);
    if (type !== 'file' && !visibleHere) continue;
    if (type === 'radio') {
      const key = el.name || el.id;
      const group = el.closest('fieldset, [role=radiogroup]');
      const groupLabel = group ? clean((group.querySelector('legend') || {}).innerText || group.getAttribute('aria-label') || '') || nearby(group) : nearby(el.parentElement || el);
      if (!groups.has(key)) {
        const field = { id: mark(el), type: 'radio', label: groupLabel || label, hint: '', required: false, value: '', options: [] };
        groups.set(key, field);
        fields.push(field);
      }
      const field = groups.get(key);
      field.options.push({ id: mark(el), label });
      field.required = field.required || required(el, field.label);
      if (el.checked) field.value = label;
      continue;
    }
    const field = {
      id: mark(el), type: type === 'select-one' ? 'select' : type, label, hint: hintOf(el), required: required(el, label),
      autocomplete: el.getAttribute('autocomplete') || '',
    };
    if (el.tagName === 'SELECT') {
      field.type = 'select';
      field.options = [...el.options].map((option) => clean(option.text));
      const chosen = el.selectedOptions[0];
      field.value = chosen && (chosen.value || el.selectedIndex > 0) ? clean(chosen.text) : '';
    } else if (type === 'checkbox') {
      field.value = el.checked ? 'true' : '';
    } else if (type === 'file') {
      field.value = el.files && el.files.length ? el.files[0].name : '';
      field.accept = el.getAttribute('accept') || '';
      field.multiple = el.multiple;
    } else {
      field.value = el.value || '';
      if (el.maxLength > 0) field.maxlength = el.maxLength;
      if (el.getAttribute('role') === 'combobox' || el.getAttribute('aria-autocomplete')) field.combobox = true;
    }
    fields.push(field);
  }

  const clicks = [];
  for (const el of all) {
    if (!el.matches || !el.matches('a[href], button, input[type=submit], input[type=button], [role=button], [role=link]')) continue;
    if (!shown(el)) continue;
    const text = clean(el.innerText || el.value || el.getAttribute('aria-label') || el.title || '');
    if (!text || text.length > 120) continue;
    clicks.push({
      id: mark(el), text: text.slice(0, 80), href: el.href ? String(el.href).slice(0, 300) : '',
      submit: (el.getAttribute('type') || '').toLowerCase() === 'submit' || (el.tagName === 'BUTTON' && !el.getAttribute('type') && !!el.closest('form')),
    });
    if (clicks.length >= 120) break;
  }

  const body = document.body ? clean(document.body.innerText) : '';
  const frames = all.filter((el) => el.tagName === 'IFRAME' && shown(el));
  return {
    fields,
    clicks,
    url: location.href,
    host: location.hostname,
    title: document.title,
    text: body.slice(0, 12000),
    password: all.some((el) => el.tagName === 'INPUT' && (el.getAttribute('type') || '').toLowerCase() === 'password' && shown(el)),
    captcha: frames.some((el) => /recaptcha\/(api2|enterprise)\/anchor|hcaptcha\.com\/.*(checkbox|frame)|challenges\.cloudflare\.com/.test(el.src || '') && el.getBoundingClientRect().height > 40),
    mailto: [...new Set(all.filter((el) => el.tagName === 'A' && /^mailto:/i.test(el.getAttribute('href') || '')).map((el) => el.getAttribute('href').slice(7).split('?')[0]))].slice(0, 3),
  };
};
