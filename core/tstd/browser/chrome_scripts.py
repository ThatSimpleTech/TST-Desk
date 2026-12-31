"""Page scripts only the Chrome driver uses (TD-5591); the shared ones are in ``page_scripts``.

As there, each constant is the source of an arrow function that
``call_expression`` makes one expression of. They look at the page and don't
change it, except that a click's target is scrolled into view.
"""

from __future__ import annotations

#: What draws 3D in this page: the drawing program's own description, or "".
RENDERER_FN = """() => {
  const gl = document.createElement('canvas').getContext('webgl');
  if (!gl) return '';
  const info = gl.getExtension('WEBGL_debug_renderer_info');
  const name = gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER);
  const lose = gl.getExtension('WEBGL_lose_context');
  if (lose) lose.loseContext();
  return String(name || '');
}"""

#: How big the content is, and the title. The width of the window is not asked
#: here: on a phone it grows along with content that is too wide and hides the fault.
MEASURE_FN = """() => {
  const root = document.documentElement, body = document.body;
  return {
    url: location.href,
    title: document.title || '',
    width: Math.ceil(Math.max(root ? root.scrollWidth : 0, body ? body.scrollWidth : 0)),
    height: Math.ceil(Math.max(root ? root.scrollHeight : 0, body ? body.scrollHeight : 0)),
  };
}"""

#: A value as JSON text. Called on it: ``this`` is the value. What JSON leaves
#: empty is written out: a map, a set, a list of elements, an element itself.
PLAIN_FN = """function () {
  const tag = (el) => '<' + el.tagName.toLowerCase() + (el.id ? '#' + el.id : '')
    + (typeof el.className === 'string' && el.className.trim()
      ? '.' + el.className.trim().split(/\\s+/).join('.') : '') + '>';
  const listed = [Map, Set, NodeList, HTMLCollection];
  return JSON.stringify(this, (key, value) => {
    if (value instanceof Element) return tag(value);
    if (listed.some((kind) => value instanceof kind)) return [...value];
    return typeof value === 'bigint' ? String(value) : value;
  });
}"""

#: Resolves once letters are there and the page was drawn twice. A page that
#: never gets to it isn't waited for longer than the time given.
SETTLED_FN = """(ms) => Promise.race([
  Promise.all([
    document.fonts ? document.fonts.ready : 0,
    new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))),
  ]),
  new Promise((done) => setTimeout(done, ms)),
]).then(() => true)"""

#: Whether an element matches; false also for a text that is no selector. What a
#: step waits for can be either, "main canvas" or "window.ready", so both are tried.
MATCHES_FN = """(text) => {
  try { return document.querySelector(text) !== null; } catch (e) { return false; }
}"""

#: Finds what a person would mean by *wanted*: a button, link or field with
#: just that name, else a selector, else just that text, else part of a name
#: or text. Scrolls it into view and tells its middle, and what lies over it.
FIND_FN = """(wanted) => {
  const CLICKABLE = 'a[href], button, input, select, textarea, summary, label, [role], '
    + '[onclick], [contenteditable="true"], [tabindex]:not([tabindex="-1"])';
  const plain = (s) => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
  const all = [];
  const walk = (root) => {
    for (const el of root.querySelectorAll('*')) {
      all.push(el);
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  };
  walk(document);
  const shown = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== 'hidden' && cs.display !== 'none';
  };
  const names = (el) => [
    el.getAttribute('aria-label'), el.innerText,
    el.tagName === 'INPUT' && /^(button|submit|reset)$/i.test(el.type) ? el.value : '',
    el.labels && el.labels.length ? el.labels[0].innerText : '',
    el.getAttribute('placeholder'), el.getAttribute('title'), el.getAttribute('alt'),
  ].map(plain).filter(Boolean);
  const text = plain(wanted);
  const frame = /^(HTML|HEAD|BODY|SCRIPT|STYLE)$/;
  const useful = all.filter((el) => !frame.test(el.tagName) && shown(el));
  const buttons = useful.filter((el) => el.matches(CLICKABLE));
  const deepest = (list) => list.filter((el) => !list.some((o) => o !== el && el.contains(o)));
  const bySelector = () => {
    const found = [];
    const look = (root) => {
      found.push(...root.querySelectorAll(wanted));
      for (const el of root.querySelectorAll('*')) if (el.shadowRoot) look(el.shadowRoot);
    };
    try { look(document); } catch (e) { return []; }
    const visible = found.filter(shown);
    return visible.length ? visible : found;
  };
  const tries = [
    () => deepest(buttons.filter((el) => names(el).includes(text))),
    bySelector,
    () => deepest(useful.filter((el) => plain(el.innerText) === text)),
    () => deepest(buttons.filter((el) => names(el).some((n) => n.includes(text)))),
    () => deepest(useful.filter((el) => plain(el.innerText).includes(text))),
  ];
  let found = [];
  for (const attempt of tries) { found = text ? attempt() : []; if (found.length) break; }
  const label = (el) => {
    const id = el.id ? '#' + el.id : '';
    const cls = typeof el.className === 'string' && el.className.trim()
      ? '.' + el.className.trim().split(/\\s+/).slice(0, 2).join('.') : '';
    return '<' + el.tagName.toLowerCase() + id + cls + '>';
  };
  if (!found.length) {
    const known = [...new Set(buttons.map((el) => (el.getAttribute('aria-label') || el.innerText
      || el.value || el.getAttribute('placeholder') || '').replace(/\\s+/g, ' ').trim())
      .filter(Boolean).map((n) => n.slice(0, 40)))];
    return { found: 0, known: known.slice(0, 15) };
  }
  const el = found[0];
  if (!shown(el)) return { found: found.length, what: label(el), hidden: true };
  let r = el.getBoundingClientRect();
  const x0 = r.x + r.width / 2, y0 = r.y + r.height / 2;
  if (x0 < 0 || y0 < 0 || x0 > innerWidth || y0 > innerHeight) {
    el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
    r = el.getBoundingClientRect();
  }
  const x = r.x + r.width / 2, y = r.y + r.height / 2;
  const root = el.getRootNode();
  const top = (root.elementFromPoint ? root : document).elementFromPoint(x, y);
  const mine = !top || el.contains(top) || top.contains(el)
    || (el.labels && [...el.labels].some((l) => l.contains(top)))
    || (top.shadowRoot && top.shadowRoot.contains(el));
  return {
    found: found.length, what: label(el), x, y,
    off: Boolean(el.disabled) || el.getAttribute('aria-disabled') === 'true',
    cover: mine ? '' : label(top),
  };
}"""

#: Whether something in the page has the focus, so that typed text goes there.
FOCUSED_FN = """() => {
  const el = document.activeElement;
  return Boolean(el) && el !== document.body && el !== document.documentElement;
}"""

#: Whether the window shows anything: a letter, a picture, a field, a background picture.
#: ``innerText`` leaves out what a component of the page draws in its shadow.
SHOWS_FN = """() => {
  const things = 'img,canvas,svg,video,iframe,object,embed,input,textarea,select,button';
  const shows = (root) => [...root.querySelectorAll('*')].some((el) => {
    if (el.matches('script,style,template,noscript')) return false;
    if (el.shadowRoot && shows(el.shadowRoot)) return true;
    const box = el.getBoundingClientRect();
    if (!box.width || !box.height) return false;
    return el.matches(things) || getComputedStyle(el).backgroundImage !== 'none'
      || [...el.childNodes].some((node) => node.nodeType === 3 && node.data.trim());
  });
  return shows(document);
}"""
