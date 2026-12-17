"""Page scripts shared by the browser drivers (TD-711, TD-1710, TD-5471).

Each constant is the source of a JavaScript arrow function. Playwright
runs it with ``page.evaluate(source, arg)``; the panel browser's ``eval``
takes one synchronous expression, which :func:`call_expression` builds.
The scripts only read the page, except ``SCROLL_FN``, which scrolls.
"""

from __future__ import annotations

import json

# Visible interactive elements as tag, role, best name and box. No page
# HTML, value or URL leaves the page: the schema is the isolation boundary
# for judgment-based selection (TD-711). ``inView`` keeps only elements
# whose centre is in the viewport, which is what a click can reach.
_ELEMENTS_FN = """(limit, inView) => {
  const SELECTOR = 'a[href], button, input, select, textarea, summary, '
    + '[role="button"], [role="link"], [role="textbox"], [role="checkbox"], '
    + '[role="menuitem"], [role="tab"], [role="option"], [role="switch"], '
    + '[role="radio"], [role="combobox"], [contenteditable="true"], '
    + '[onclick], [tabindex]:not([tabindex="-1"])';
  const text = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const labelOf = (el) => {
    const by = el.getAttribute('aria-labelledby');
    if (by) {
      const parts = by.split(/\\s+/).map((id) => document.getElementById(id))
        .filter(Boolean).map((n) => text(n.innerText || n.textContent));
      if (parts.join('')) return parts.join(' ');
    }
    if (el.labels && el.labels.length) return text(el.labels[0].innerText);
    const img = el.querySelector && el.querySelector('img[alt]');
    return text(el.getAttribute('aria-label'))
      || (el.tagName === 'INPUT' ? '' : text(el.innerText))
      || (img ? text(img.getAttribute('alt')) : '')
      || text(el.getAttribute('title'))
      || text(el.getAttribute('placeholder'))
      || text(el.getAttribute('name'))
      || text(el.id);
  };
  const out = [];
  for (const el of document.querySelectorAll(SELECTOR)) {
    if (out.length >= limit) break;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none') continue;
    const cx = r.x + r.width / 2;
    const cy = r.y + r.height / 2;
    if (inView && (cx < 0 || cy < 0 || cx > innerWidth || cy > innerHeight)) continue;
    out.push({
      tag: el.tagName.toLowerCase(),
      type: el.tagName === 'INPUT' ? (el.getAttribute('type') || 'text') : '',
      role: el.getAttribute('role') || '',
      name: labelOf(el).slice(0, 120),
      attributes: {},
      box: { x: r.x, y: r.y, width: r.width, height: r.height },
    });
  }
  return out;
}"""

CANDIDATES_FN = f"() => ({_ELEMENTS_FN})(50, false)"

# Observe-only: elementFromPoint plus a short xpath. Never clicks.
HIT_TEST_FN = """([x, y]) => {
  const el = document.elementFromPoint(x, y);
  if (!el) {
    return {
      xpath: null, role: null, attributes: {},
      box: {x, y, width: 0, height: 0}, styles: {},
    };
  }
  function xpathOf(node) {
    if (node.id) return '//*[@id="' + node.id + '"]';
    const parts = [];
    let cur = node;
    while (cur && cur.nodeType === 1) {
      let i = 1;
      let sib = cur.previousElementSibling;
      while (sib) {
        if (sib.nodeName === cur.nodeName) i += 1;
        sib = sib.previousElementSibling;
      }
      parts.unshift(cur.nodeName.toLowerCase() + '[' + i + ']');
      cur = cur.parentElement;
    }
    return '/' + parts.join('/');
  }
  const rect = el.getBoundingClientRect();
  const cs = getComputedStyle(el);
  const attributes = {};
  for (const a of el.attributes) attributes[a.name] = a.value;
  return {
    xpath: xpathOf(el),
    role: el.getAttribute('role'),
    attributes,
    box: { x: rect.x, y: rect.y, width: rect.width, height: rect.height },
    styles: {
      display: cs.display,
      position: cs.position,
      'font-size': cs.fontSize,
      color: cs.color,
      'background-color': cs.backgroundColor,
    },
  };
}"""

# The page as text for browser_read. The caps apply here so a huge page
# is not shipped over the socket; the daemon applies them again.
READ_PAGE_FN = f"""(lim) => {{
  const body = document.body ? (document.body.innerText || '') : '';
  const root = document.scrollingElement || document.documentElement;
  return {{
    url: location.href,
    title: document.title || '',
    text: body.slice(0, lim.text),
    text_chars: body.length,
    elements: ({_ELEMENTS_FN})(lim.elements + 1, true),
    view: {{
      width: innerWidth, height: innerHeight,
      scroll_y: Math.round(root ? root.scrollTop : scrollY),
      page_height: Math.round(root ? root.scrollHeight : innerHeight),
    }},
  }};
}}"""

# Scrolls the scrollable box under the viewport's centre, else the page,
# and reports how far it really moved, so the end of a list is visible.
# Smooth scrolling is switched off for the step: an animated scroll would
# report zero movement.
SCROLL_FN = """([dx, dy]) => {
  const canScroll = (el) => {
    const cs = getComputedStyle(el);
    const y = dy && /(auto|scroll|overlay)/.test(cs.overflowY)
      && el.scrollHeight > el.clientHeight;
    const x = dx && /(auto|scroll|overlay)/.test(cs.overflowX)
      && el.scrollWidth > el.clientWidth;
    return Boolean(x || y);
  };
  const page = document.scrollingElement || document.documentElement;
  let el = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
  while (el && el !== document.body && el !== document.documentElement && !canScroll(el)) {
    el = el.parentElement;
  }
  const box = (el && el !== document.body && el !== document.documentElement) ? el : page;
  const before = [box.scrollLeft, box.scrollTop];
  const smooth = box.style.scrollBehavior;
  box.style.scrollBehavior = 'auto';
  box.scrollLeft += dx;
  box.scrollTop += dy;
  box.style.scrollBehavior = smooth;
  return { dx: box.scrollLeft - before[0], dy: box.scrollTop - before[1] };
}"""

SELECTOR_FN = "(selector) => document.querySelector(selector) !== null"


def call_expression(function: str, arg: object = None) -> str:
    """One expression that calls *function* with *arg*, for the panel's ``eval``.

    The argument goes in as a JSON literal, which is valid JavaScript, so a
    selector or text from the model cannot break out of the call.
    """
    if arg is None:
        return f"({function})()"
    return f"({function})({json.dumps(arg)})"
