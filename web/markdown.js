import { createEl } from './dom.js';

const HEADING_PATTERN = /^(#{1,6})\s+(.*)$/;
const FENCE_OPEN_PATTERN = /^(`{3,}|~{3,})([\w+-]*)\s*$/;
const ORDERED_ITEM_PATTERN = /^([ \t]*)(\d+)[.)]\s+(.*)$/;
const UNORDERED_ITEM_PATTERN = /^([ \t]*)([-*+])\s+(.*)$/;
const ESCAPABLE_CHARS = new Set(['\\', '*', '_', '`', '[', ']', '(', ')', '#', '+', '-', '.']);
const MAX_NESTING = 32;

function indentWidth(rawIndent) {
  let width = 0;
  for (const ch of rawIndent) {
    width += ch === '\t' ? 2 : 1;
  }
  return width;
}

function isSafeHttpUrl(rawUrl) {
  const trimmed = rawUrl.trim();
  if (!trimmed) return null;
  // Reject control characters and whitespace tricks before URL parsing.
  for (let i = 0; i < trimmed.length; i += 1) {
    const code = trimmed.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f) return null;
  }
  let parsed;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
  return parsed.href;
}

function findClosingDelimiter(text, startIndex, delimiter) {
  const len = delimiter.length;
  for (let i = startIndex; i <= text.length - len; i += 1) {
    if (text[i] === '\\' && i + 1 < text.length) {
      i += 1;
      continue;
    }
    if (text.startsWith(delimiter, i)) {
      // Do not close right after whitespace or an escaped char.
      if (i > startIndex && !/\s/.test(text[i - 1])) {
        return i;
      }
    }
  }
  return -1;
}

function isWordChar(ch) {
  return Boolean(ch) && /[A-Za-z0-9]/.test(ch);
}

function appendText(doc, parent, value) {
  if (!value) return;
  parent.appendChild(doc.createTextNode(value));
}

function parseLinkAt(text, startIndex) {
  if (text[startIndex] !== '[') return null;
  let depth = 0;
  let labelEnd = -1;
  for (let i = startIndex; i < text.length; i += 1) {
    if (text[i] === '\\' && i + 1 < text.length) {
      i += 1;
      continue;
    }
    if (text[i] === '[') {
      depth += 1;
    } else if (text[i] === ']') {
      depth -= 1;
      if (depth === 0) {
        labelEnd = i;
        break;
      }
    }
  }
  if (labelEnd === -1 || text[labelEnd + 1] !== '(') return null;

  let parenDepth = 0;
  let urlEnd = -1;
  for (let i = labelEnd + 1; i < text.length; i += 1) {
    if (text[i] === '\\' && i + 1 < text.length) {
      i += 1;
      continue;
    }
    if (text[i] === '(') {
      parenDepth += 1;
    } else if (text[i] === ')') {
      parenDepth -= 1;
      if (parenDepth === 0) {
        urlEnd = i;
        break;
      }
    }
  }
  if (urlEnd === -1) return null;

  const rawLabel = text.slice(startIndex + 1, labelEnd);
  const rawUrl = text.slice(labelEnd + 2, urlEnd);
  return {
    rawLabel,
    rawUrl,
    raw: text.slice(startIndex, urlEnd + 1),
    nextIndex: urlEnd + 1,
  };
}

function renderInlineInto(doc, parent, text, depth = 0) {
  if (depth >= MAX_NESTING) {
    appendText(doc, parent, text);
    return;
  }
  let buffer = '';
  const flushBuffer = () => {
    if (buffer) {
      appendText(doc, parent, buffer);
      buffer = '';
    }
  };

  let i = 0;
  while (i < text.length) {
    const ch = text[i];

    // Backslash escape for punctuation.
    if (ch === '\\' && i + 1 < text.length && ESCAPABLE_CHARS.has(text[i + 1])) {
      buffer += text[i + 1];
      i += 2;
      continue;
    }

    // Inline code span.
    if (ch === '`') {
      let tickLen = 1;
      while (text[i + tickLen] === '`') tickLen += 1;
      const ticks = '`'.repeat(tickLen);
      const closeIndex = text.indexOf(ticks, i + tickLen);
      if (closeIndex !== -1) {
        let codeText = text.slice(i + tickLen, closeIndex);
        if (codeText.length >= 2 && codeText.startsWith(' ') && codeText.endsWith(' ')) {
          codeText = codeText.slice(1, -1);
        }
        flushBuffer();
        parent.appendChild(createEl(doc, 'code', { className: 'md-inline-code', text: codeText }));
        i = closeIndex + tickLen;
        continue;
      }
      buffer += ticks;
      i += tickLen;
      continue;
    }

    // Link [label](url) — only safe http/https URLs become <a>.
    if (ch === '[') {
      const link = parseLinkAt(text, i);
      if (link) {
        const safeHref = isSafeHttpUrl(link.rawUrl);
        flushBuffer();
        if (safeHref) {
          const anchor = createEl(doc, 'a', {
            className: 'md-link',
            attrs: {
              href: safeHref,
              target: '_blank',
              rel: 'noopener noreferrer',
            },
          });
          renderInlineInto(doc, anchor, link.rawLabel, depth + 1);
          parent.appendChild(anchor);
        } else {
          // Keep unsafe protocols literal as plain text.
          appendText(doc, parent, link.raw);
        }
        i = link.nextIndex;
        continue;
      }
    }

    // Combined bold + italic: ***text*** or ___text___
    if ((ch === '*' || ch === '_') && text.startsWith(ch.repeat(3), i)) {
      const delimiter = ch.repeat(3);
      const prev = text[i - 1];
      const next = text[i + 3];
      const boundaryOk = ch === '*' || !isWordChar(prev);
      if (boundaryOk && next && !/\s/.test(next)) {
        const closeIndex = findClosingDelimiter(text, i + 3, delimiter);
        if (closeIndex !== -1) {
          const after = text[closeIndex + 3];
          if (ch === '*' || !isWordChar(after)) {
            flushBuffer();
            const strong = createEl(doc, 'strong');
            const em = createEl(doc, 'em');
            renderInlineInto(doc, em, text.slice(i + 3, closeIndex), depth + 1);
            strong.appendChild(em);
            parent.appendChild(strong);
            i = closeIndex + 3;
            continue;
          }
        }
      }
    }

    // Bold: **text** or __text__
    if ((ch === '*' || ch === '_') && text.startsWith(ch.repeat(2), i)) {
      const delimiter = ch.repeat(2);
      const prev = text[i - 1];
      const next = text[i + 2];
      const boundaryOk = ch === '*' || !isWordChar(prev);
      if (boundaryOk && next && !/\s/.test(next)) {
        const closeIndex = findClosingDelimiter(text, i + 2, delimiter);
        if (closeIndex !== -1) {
          const after = text[closeIndex + 2];
          if (ch === '*' || !isWordChar(after)) {
            flushBuffer();
            const strong = createEl(doc, 'strong');
            renderInlineInto(doc, strong, text.slice(i + 2, closeIndex), depth + 1);
            parent.appendChild(strong);
            i = closeIndex + 2;
            continue;
          }
        }
      }
    }

    // Italic: *text* or _text_
    if (ch === '*' || ch === '_') {
      const prev = text[i - 1];
      const next = text[i + 1];
      const boundaryOk = ch === '*' || !isWordChar(prev);
      if (boundaryOk && next && !/\s/.test(next) && next !== ch) {
        const closeIndex = findClosingDelimiter(text, i + 1, ch);
        if (closeIndex !== -1) {
          const after = text[closeIndex + 1];
          // Avoid closing inside a double delimiter like `**`.
          if (after !== ch && (ch === '*' || !isWordChar(after))) {
            flushBuffer();
            const em = createEl(doc, 'em');
            renderInlineInto(doc, em, text.slice(i + 1, closeIndex), depth + 1);
            parent.appendChild(em);
            i = closeIndex + 1;
            continue;
          }
        }
      }
    }

    buffer += ch;
    i += 1;
  }

  flushBuffer();
}

function matchListItem(line) {
  const ordered = ORDERED_ITEM_PATTERN.exec(line);
  if (ordered) {
    return {
      ordered: true,
      indent: indentWidth(ordered[1]),
      start: Number.parseInt(ordered[2], 10),
      content: ordered[3],
    };
  }
  const unordered = UNORDERED_ITEM_PATTERN.exec(line);
  if (unordered) {
    return {
      ordered: false,
      indent: indentWidth(unordered[1]),
      start: 1,
      content: unordered[3],
    };
  }
  return null;
}

function parseListBlock(lines, startIndex, baseIndent, ordered, depth = 0) {
  const items = [];
  let startNumber = 1;
  let i = startIndex;

  while (i < lines.length) {
    const line = lines[i];
    if (line.trim() === '') {
      // Peek past blank lines to see if the same list continues.
      let next = i + 1;
      while (next < lines.length && lines[next].trim() === '') next += 1;
      const nextItem = next < lines.length ? matchListItem(lines[next]) : null;
      if (nextItem && nextItem.indent === baseIndent && nextItem.ordered === ordered) {
        i = next;
        continue;
      }
      if (nextItem && nextItem.indent > baseIndent && items.length > 0) {
        i = next;
        continue;
      }
      break;
    }

    const itemMatch = matchListItem(line);
    if (itemMatch) {
      if (itemMatch.indent < baseIndent) break;
      if (itemMatch.indent === baseIndent && itemMatch.ordered !== ordered) break;
      if (itemMatch.indent === baseIndent) {
        if (items.length === 0 && ordered) startNumber = itemMatch.start;
        items.push({ textLines: [itemMatch.content], nested: [] });
        i += 1;
        continue;
      }
      if (itemMatch.indent > baseIndent && items.length > 0) {
        if (depth >= MAX_NESTING) {
          items[items.length - 1].textLines.push(line.trim());
          i += 1;
          continue;
        }
        const sub = parseListBlock(lines, i, itemMatch.indent, itemMatch.ordered, depth + 1);
        items[items.length - 1].nested.push(sub.block);
        i = sub.nextIndex;
        continue;
      }
    }

    // Check if this is a continuation line for the current item.
    if (items.length > 0 && !HEADING_PATTERN.test(line) && !FENCE_OPEN_PATTERN.test(line)) {
      const leadingIndent = indentWidth(/^[ \t]*/.exec(line)[0]);
      if (leadingIndent > baseIndent) {
        items[items.length - 1].textLines.push(line.trim());
        i += 1;
        continue;
      }
    }
    break;
  }

  return {
    block: { type: 'list', ordered, start: startNumber, items },
    nextIndex: i,
  };
}

// A table's separators are unescaped pipes; the outside pipes are optional.
// Remove only the pipe's escape, including within code spans.
function splitPipeRow(line) {
  const text = line.trim();
  const cells = [''];
  let lastSeparator = -1;
  for (let i = 0; i < text.length; i += 1) {
    if (text[i] === '\\' && text[i + 1] === '|') {
      cells[cells.length - 1] += '|';
      i += 1;
    } else if (text[i] === '\\' && text[i + 1] === '\\') {
      cells[cells.length - 1] += '\\\\';
      i += 1;
    } else if (text[i] === '|') {
      cells.push('');
      lastSeparator = i;
    } else {
      cells[cells.length - 1] += text[i];
    }
  }
  if (lastSeparator < 0) return null;
  if (text.startsWith('|')) cells.shift();
  if (lastSeparator === text.length - 1) cells.pop();
  return cells.map(cell => cell.trim());
}

function tableHeader(lines, index) {
  const marker = lines[index + 1];
  if (!marker?.includes('|') || /[^\s:|-]/.test(marker)) return null;
  const rules = splitPipeRow(marker);
  if (!rules?.length || !rules.every(rule => /^:?-{3,}:?$/.test(rule))) return null;
  const headers = splitPipeRow(lines[index]);
  if (headers?.length !== rules.length || !headers.some(Boolean)) return null;
  const aligns = rules.map(rule => rule.endsWith(':') ?
    (rule.startsWith(':') ? 'center' : 'right') : 'left');
  return { type: 'table', headers, aligns, rows: [] };
}

function parseBlocks(source) {
  const normalized = source.replace(/\r\n?/g, '\n');
  const lines = normalized.split('\n');
  const blocks = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    if (line.trim() === '') {
      i += 1;
      continue;
    }

    // Fenced code block.
    const fenceOpen = FENCE_OPEN_PATTERN.exec(line.trimStart());
    if (fenceOpen) {
      const marker = fenceOpen[1];
      const fenceChar = marker[0];
      const minLen = marker.length;
      const lang = fenceOpen[2] || '';
      const closePattern = new RegExp(`^\\s*${fenceChar}{${minLen},}\\s*$`);
      const codeLines = [];
      i += 1;
      while (i < lines.length && !closePattern.test(lines[i])) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      blocks.push({ type: 'code', lang, code: codeLines.join('\n') });
      continue;
    }

    // Heading (# .. ######).
    const heading = HEADING_PATTERN.exec(line);
    if (heading) {
      blocks.push({
        type: 'heading',
        level: heading[1].length,
        text: heading[2].replace(/\s+#+\s*$/, '').trim(),
      });
      i += 1;
      continue;
    }

    // List (ordered or unordered).
    const listMatch = matchListItem(line);
    if (listMatch) {
      const parsed = parseListBlock(lines, i, listMatch.indent, listMatch.ordered);
      blocks.push(parsed.block);
      i = parsed.nextIndex;
      continue;
    }

    const table = tableHeader(lines, i);
    if (table) {
      i += 2;
      while (i < lines.length) {
        if (!lines[i].trim() || tableHeader(lines, i) ||
            HEADING_PATTERN.test(lines[i]) || FENCE_OPEN_PATTERN.test(lines[i].trimStart()) ||
            matchListItem(lines[i])) break;
        const row = splitPipeRow(lines[i]);
        // Never silently drop a malformed row or invent a missing value.
        if (row?.length !== table.headers.length) break;
        table.rows.push(row);
        i += 1;
      }
      blocks.push(table);
      continue;
    }

    // Paragraph (consumes lines until blank line or another block starter).
    const paraLines = [];
    while (i < lines.length) {
      const current = lines[i];
      if (current.trim() === '') break;
      if (
        paraLines.length > 0 &&
        (FENCE_OPEN_PATTERN.test(current.trimStart()) ||
          HEADING_PATTERN.test(current) ||
          matchListItem(current) || tableHeader(lines, i))
      ) {
        break;
      }
      paraLines.push(current);
      i += 1;
    }
    blocks.push({ type: 'paragraph', lines: paraLines });
  }

  return blocks;
}

function renderListNode(doc, block) {
  const tag = block.ordered ? 'ol' : 'ul';
  const attrs = block.ordered && block.start > 1 ? { start: String(block.start) } : undefined;
  const listEl = createEl(doc, tag, {
    className: block.ordered ? 'md-list md-list--ordered' : 'md-list md-list--unordered',
    attrs,
  });

  for (const item of block.items) {
    const li = createEl(doc, 'li', { className: 'md-list__item' });
    for (let idx = 0; idx < item.textLines.length; idx += 1) {
      if (idx > 0) li.appendChild(createEl(doc, 'br'));
      renderInlineInto(doc, li, item.textLines[idx]);
    }
    for (const nested of item.nested) {
      li.appendChild(renderListNode(doc, nested));
    }
    listEl.appendChild(li);
  }
  return listEl;
}

function renderTableNode(doc, block) {
  const scroll = createEl(doc, 'div', {
    className: 'md-table-scroll',
    attrs: { role: 'region', 'aria-label': 'Scrollable table', tabindex: '0' },
  });
  const table = createEl(doc, 'table', { className: 'md-table' });
  function renderRow(values, heading) {
    const tr = createEl(doc, 'tr');
    for (const [index, value] of values.entries()) {
      const cell = createEl(doc, heading ? 'th' : 'td', {
        className: 'md-table--' + block.aligns[index],
        attrs: heading ? { scope: 'col' } : undefined,
      });
      renderInlineInto(doc, cell, value);
      tr.appendChild(cell);
    }
    return tr;
  }
  table.appendChild(createEl(doc, 'thead', {}, [renderRow(block.headers, true)]));
  table.appendChild(createEl(doc, 'tbody', {}, block.rows.map(row => renderRow(row, false))));
  scroll.appendChild(table);
  return scroll;
}

function headingTagForLevel(level) {
  // Keep headings nested cleanly under the page h1/h2 structure.
  const clamped = Math.min(Math.max(level, 1), 4);
  return `h${clamped + 2}`;
}

export function renderMarkdown(doc, source, { className = 'md' } = {}) {
  const container = createEl(doc, 'div', { className });
  const text = typeof source === 'string' ? source : String(source ?? '');
  if (!text) return container;

  const blocks = parseBlocks(text);
  for (const block of blocks) {
    if (block.type === 'code') {
      const codeAttrs = block.lang ? { 'data-lang': block.lang } : undefined;
      const pre = createEl(doc, 'pre', { className: 'md-code-block' });
      pre.appendChild(createEl(doc, 'code', { text: block.code, attrs: codeAttrs }));
      container.appendChild(pre);
    } else if (block.type === 'heading') {
      const tag = headingTagForLevel(block.level);
      const heading = createEl(doc, tag, { className: `md-heading md-heading--${block.level}` });
      renderInlineInto(doc, heading, block.text);
      container.appendChild(heading);
    } else if (block.type === 'list') {
      container.appendChild(renderListNode(doc, block));
    } else if (block.type === 'table') {
      container.appendChild(renderTableNode(doc, block));
    } else {
      const p = createEl(doc, 'p', { className: 'md-paragraph' });
      for (let idx = 0; idx < block.lines.length; idx += 1) {
        if (idx > 0) p.appendChild(createEl(doc, 'br'));
        renderInlineInto(doc, p, block.lines[idx]);
      }
      container.appendChild(p);
    }
  }

  return container;
}
