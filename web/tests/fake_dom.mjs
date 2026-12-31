// Small DOM stand-in for controller tests. It parses static IDs/buttons from the
// real HTML files and records text, attributes and listeners without a browser.

export class FakeText {
  constructor(text) {
    this.nodeType = 3;
    this.textContent = String(text);
  }
}

export class FakeElement {
  constructor(tag, attrs = {}) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.attributes = { ...attrs };
    this.className = attrs.class || '';
    this.ownText = '';
    this.hidden = 'hidden' in attrs;
    this.disabled = 'disabled' in attrs;
    this.value = '';
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.focusCount = 0;
    this.listeners = new Map();
    this._innerHTMLTouched = false;
  }

  set textContent(value) {
    this.ownText = String(value);
    this.children = [];
  }

  get textContent() {
    return this.ownText + this.children.map((child) => child.textContent).join('');
  }

  set innerHTML(value) {
    this._innerHTMLTouched = true;
    throw new Error(`innerHTML must never be assigned: ${value}`);
  }

  appendChild(child) {
    this.children.push(child);
    this.scrollHeight = this.children.length * 100;
    return child;
  }

  replaceChildren(...next) {
    this.children = [];
    this.ownText = '';
    for (const child of next) this.appendChild(child);
  }

  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }

  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attributes, name)
      ? this.attributes[name]
      : null;
  }

  removeAttribute(name) {
    delete this.attributes[name];
  }

  addEventListener(type, listener) {
    const list = this.listeners.get(type) || [];
    list.push(listener);
    this.listeners.set(type, list);
  }

  async dispatchEvent(event) {
    const current = { preventDefault() {}, ...event };
    current.target = current.target || this;
    current.currentTarget = this;
    const results = [];
    for (const listener of this.listeners.get(current.type) || []) {
      results.push(listener(current));
    }
    await Promise.all(results);
    return results;
  }

  click() {
    if (this.disabled) return Promise.resolve([]);
    return this.dispatchEvent({ type: 'click' });
  }

  requestSubmit() {
    return this.dispatchEvent({ type: 'submit' });
  }

  focus() {
    this.focusCount += 1;
  }

  scrollTo(options) {
    if (options && typeof options.top === 'number') this.scrollTop = options.top;
  }

  querySelectorAll(selector) {
    const found = [];
    const wantClass = selector.startsWith('.') ? selector.slice(1) : null;
    const wantTag = wantClass ? null : selector.toUpperCase();
    const visit = (node) => {
      for (const child of node.children || []) {
        if (!(child instanceof FakeElement)) continue;
        if (wantClass) {
          const classes = (child.className || '').split(/\s+/).filter(Boolean);
          if (classes.includes(wantClass)) found.push(child);
        } else if (child.tagName === wantTag) {
          found.push(child);
        }
        visit(child);
      }
    };
    visit(this);
    return found;
  }
}

function parseAttrs(source) {
  const attrs = {};
  const attrPattern = /([^\s=/>]+)(?:\s*=\s*"([^"]*)")?/g;
  let match;
  while ((match = attrPattern.exec(source))) {
    attrs[match[1]] = match[2] === undefined ? '' : match[2];
  }
  return attrs;
}

export class FakeDocument {
  constructor(html = '') {
    this.elementsById = new Map();
    this.sampleButtons = [];
    if (html) this.parse(html);
  }

  parse(html) {
    const tagPattern = /<([a-zA-Z][\w-]*)([^>]*)>/g;
    let match;
    while ((match = tagPattern.exec(html))) {
      const tag = match[1];
      const attrs = parseAttrs(match[2]);
      if (!attrs.id && !('data-sample-question' in attrs)) continue;
      const element = new FakeElement(tag, attrs);
      if (attrs.id) this.elementsById.set(attrs.id, element);
      const closeIndex = html.indexOf(`</${tag}>`, tagPattern.lastIndex);
      if ('data-sample-question' in attrs) {
        if (closeIndex !== -1) {
          element.ownText = html
            .slice(tagPattern.lastIndex, closeIndex)
            .replace(/<[^>]*>/g, '')
            .trim();
        }
        this.sampleButtons.push(element);
      } else if (attrs.id && closeIndex !== -1) {
        element.ownText = html
          .slice(tagPattern.lastIndex, closeIndex)
          .replace(/<[^>]*>/g, ' ')
          .replace(/\s+/g, ' ')
          .trim();
      }
    }
  }

  createElement(tag) {
    return new FakeElement(tag);
  }

  createTextNode(text) {
    return new FakeText(text);
  }

  getElementById(id) {
    return this.elementsById.get(id) || null;
  }

  querySelectorAll(selector) {
    if (selector === '[data-sample-question]') return [...this.sampleButtons];
    return [];
  }
}

export function createFakeDocument(html = '') {
  return new FakeDocument(html);
}

export async function waitFor(predicate, label = 'condition', attempts = 200) {
  for (let index = 0; index < attempts; index += 1) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
  throw new Error(`Timed out waiting for ${label}`);
}

export function createDeferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}
