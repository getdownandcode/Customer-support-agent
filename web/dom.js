function appendChildren(doc, parent, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    if (Array.isArray(child)) {
      appendChildren(doc, parent, child);
    } else if (typeof child === 'string' || typeof child === 'number') {
      parent.appendChild(doc.createTextNode(String(child)));
    } else {
      parent.appendChild(child);
    }
  }
}

export function createEl(doc, tag, options = {}, children = []) {
  const node = doc.createElement(tag);
  if (options.className) node.className = options.className;
  if (options.text !== undefined && options.text !== null) {
    node.textContent = String(options.text);
  }
  if (options.attrs) {
    for (const [name, value] of Object.entries(options.attrs)) {
      if (value === undefined || value === null || value === false) continue;
      node.setAttribute(name, value === true ? '' : String(value));
    }
  }
  appendChildren(doc, node, Array.isArray(children) ? children : [children]);
  return node;
}

export function replaceChildren(doc, parent, children = []) {
  parent.replaceChildren();
  appendChildren(doc, parent, Array.isArray(children) ? children : [children]);
}
