import assert from 'node:assert/strict';
import test from 'node:test';

import { renderMarkdown } from '../markdown.js';
import { FakeDocument } from './fake_dom.mjs';

function makeDoc() {
  return new FakeDocument();
}

test('renders numbered orders with bold markers and paragraphs as semantic DOM', () => {
  const input = [
    'Here are your recent orders:',
    '',
    '1. **Order #1003** — Spice Route (**Placed**, Rs 420)',
    '2. **Order #1004** — Tandoor House (**Delivered**, Rs 630)',
    '3. **Order #1001** — Coastal Kitchen (**On the way**, Rs 310)',
    '',
    'Reply with an order number if you need help.',
  ].join('\n');

  const root = renderMarkdown(makeDoc(), input);
  assert.equal(root.tagName, 'DIV');
  assert.equal(root._innerHTMLTouched, false);

  const paragraphs = root.querySelectorAll('p');
  assert.equal(paragraphs.length, 2);
  assert.equal(paragraphs[0].textContent, 'Here are your recent orders:');
  assert.equal(paragraphs[1].textContent, 'Reply with an order number if you need help.');

  const orderedLists = root.querySelectorAll('ol');
  assert.equal(orderedLists.length, 1);
  const items = orderedLists[0].querySelectorAll('li');
  assert.equal(items.length, 3);

  const strongs = orderedLists[0].querySelectorAll('strong');
  assert.deepEqual(
    strongs.map((node) => node.textContent),
    ['Order #1003', 'Placed', 'Order #1004', 'Delivered', 'Order #1001', 'On the way']
  );
  assert.equal(root.textContent.includes('**'), false);
});

test('renders headings, bullet lists, nested lists, emphasis and inline code', () => {
  const input = [
    '## Refund rules',
    '',
    '- **Cold food**: flat `Rs 50` refund',
    '  - Must be reported within *24 hours*',
    '- **Missing item**: refund the item price',
    '',
    'See `order_id` on your receipt. Do not parse snake_case_value as italic.',
  ].join('\n');

  const root = renderMarkdown(makeDoc(), input);
  const h4s = root.querySelectorAll('h4');
  assert.equal(h4s.length, 1);
  assert.equal(h4s[0].textContent, 'Refund rules');

  const lists = root.querySelectorAll('ul');
  assert.equal(lists.length, 2);

  assert.deepEqual(
    root.querySelectorAll('strong').map((el) => el.textContent),
    ['Cold food', 'Missing item']
  );
  assert.deepEqual(
    root.querySelectorAll('em').map((el) => el.textContent),
    ['24 hours']
  );
  assert.deepEqual(
    root.querySelectorAll('code').map((el) => el.textContent),
    ['Rs 50', 'order_id']
  );
  assert.match(root.textContent, /snake_case_value/);
});

test('renders fenced code blocks literally without formatting markdown inside', () => {
  const input = [
    'Example payload:',
    '',
    '```json',
    '{ "note": "**not bold** <script>alert(1)</script>" }',
    '```',
  ].join('\n');

  const root = renderMarkdown(makeDoc(), input);
  const pres = root.querySelectorAll('pre');
  assert.equal(pres.length, 1);
  const codes = pres[0].querySelectorAll('code');
  assert.equal(codes.length, 1);
  assert.equal(codes[0].getAttribute('data-lang'), 'json');
  assert.equal(codes[0].textContent, '{ "note": "**not bold** <script>alert(1)</script>" }');
  assert.equal(root.querySelectorAll('strong').length, 0);
  assert.equal(root.querySelectorAll('script').length, 0);
});

test('preserves ordered list start attribute and combined bold-italic text', () => {
  const input = '3. ***Urgent*** check\n4. Follow-up step';
  const root = renderMarkdown(makeDoc(), input);
  const ol = root.querySelectorAll('ol')[0];
  assert.equal(ol.getAttribute('start'), '3');
  assert.equal(ol.querySelectorAll('li').length, 2);
  assert.equal(ol.querySelectorAll('strong').length, 1);
  assert.equal(ol.querySelectorAll('em').length, 1);
  assert.equal(ol.querySelectorAll('em')[0].textContent, 'Urgent');
});

test('allows only http and https links and keeps unsafe protocols literal', () => {
  const input = [
    'Visit [QuickBite Help](https://example.com/help) or [Docs](http://example.com/docs).',
    'Unsafe: [click](javascript:alert(1)) and [data](data:text/html,<script>x</script>) and [vb](vbscript:msgbox(1)).',
  ].join('\n\n');

  const root = renderMarkdown(makeDoc(), input);
  const links = root.querySelectorAll('a');
  assert.equal(links.length, 2);
  assert.equal(links[0].getAttribute('href'), 'https://example.com/help');
  assert.equal(links[0].getAttribute('target'), '_blank');
  assert.equal(links[0].getAttribute('rel'), 'noopener noreferrer');
  assert.equal(links[0].textContent, 'QuickBite Help');
  assert.equal(links[1].getAttribute('href'), 'http://example.com/docs');

  assert.match(root.textContent, /\[click\]\(javascript:alert\(1\)\)/);
  assert.match(root.textContent, /\[data\]\(data:text\/html,<script>x<\/script>\)/);
  assert.match(root.textContent, /\[vb\]\(vbscript:msgbox\(1\)\)/);
  assert.equal(root.querySelectorAll('script').length, 0);
});

test('keeps raw HTML payloads literal and never creates unsafe elements', () => {
  const hostile = '**Alert:** <img src=x onerror="alert(1)"><script>steal()</script>';
  const root = renderMarkdown(makeDoc(), hostile);
  assert.equal(root.querySelectorAll('img').length, 0);
  assert.equal(root.querySelectorAll('script').length, 0);
  assert.equal(root.querySelectorAll('strong')[0].textContent, 'Alert:');
  assert.match(root.textContent, /<img src=x onerror="alert\(1\)"><script>steal\(\)<\/script>/);
});

test('preserves single line breaks inside paragraphs and handles empty input', () => {
  const empty = renderMarkdown(makeDoc(), '');
  assert.equal(empty.children.length, 0);

  const multiline = renderMarkdown(makeDoc(), 'Order #1003\nStatus: Placed');
  const p = multiline.querySelectorAll('p')[0];
  assert.equal(p.querySelectorAll('br').length, 1);
  assert.equal(p.textContent, 'Order #1003Status: Placed');
});

test('deep inline nesting falls back to literal text without breaking history rendering', () => {
  const depth = 4000;
  const hostile = '['.repeat(depth) + 'Nested reply' + '](https://example.com)'.repeat(depth);
  const root = renderMarkdown(makeDoc(), hostile);
  assert.equal(root.querySelectorAll('a').length, 32);
  assert.match(root.textContent, /Nested reply/);
  assert.match(root.textContent, /\]\(https:\/\/example\.com\)/);
});

test('deep list nesting is bounded and preserves the remaining lines', () => {
  const source = Array.from({ length: 80 }, (_, index) => `${'  '.repeat(index)}- Item ${index}`).join('\n');
  const root = renderMarkdown(makeDoc(), source);
  assert.equal(root.querySelectorAll('ul').length, 33);
  assert.match(root.textContent, /Item 79/);
});

test('renders a refund table with semantic column headers, alignment, and inline Markdown', () => {
  const source = [
    'Here are your recent refunds:',
    '| Refund | Status | Amount |',
    '| :--- | :---: | ---: |',
    '| **#401** | Pending | Rs 50 |',
    '| #402 | Approved | Rs 120 |',
    'Amounts are simulated.',
  ].join('\n');
  const root = renderMarkdown(makeDoc(), source);
  const table = root.querySelectorAll('table')[0];
  assert.ok(table);
  const wrapper = root.children.find(node => node.className === 'md-table-scroll');
  assert.equal(wrapper.getAttribute('tabindex'), '0');
  assert.equal(wrapper.getAttribute('role'), 'region');
  assert.equal(wrapper.getAttribute('aria-label'), 'Scrollable table');
  const headers = table.querySelectorAll('thead')[0].querySelectorAll('th');
  assert.deepEqual(headers.map(h => h.textContent), ['Refund', 'Status', 'Amount']);
  assert.deepEqual(headers.map(h => h.getAttribute('scope')), ['col', 'col', 'col']);
  assert.deepEqual(headers.map(h => h.className), ['md-table--left', 'md-table--center', 'md-table--right']);
  assert.deepEqual(table.querySelectorAll('tbody')[0].querySelectorAll('tr').map(row =>
    row.querySelectorAll('td').map(cell => cell.textContent)), [
    ['#401', 'Pending', 'Rs 50'],
    ['#402', 'Approved', 'Rs 120'],
  ]);
  assert.equal(table.querySelectorAll('strong')[0].textContent, '#401');
  assert.deepEqual(root.querySelectorAll('p').map(p => p.textContent),
    ['Here are your recent refunds:', 'Amounts are simulated.']);
});

test('accepts optional outer pipes and retains escaped pipes including code spans', () => {
  const source = [
    'Description | Details',
    '--- | ---',
    'Cold \\| damaged | `fee\\|refund`',
    String.raw`Path ending in backslash \\ | Ready`,
    '| Empty detail | |',
  ].join('\n');
  const cells = renderMarkdown(makeDoc(), source).querySelectorAll('td');
  assert.deepEqual(cells.map(cell => cell.textContent),
    ['Cold | damaged', 'fee|refund', 'Path ending in backslash \\', 'Ready', 'Empty detail', '']);
});

test('does not treat prose or malformed headers as a table, and preserves malformed body rows', () => {
  for (const source of [
    'A pipe | in a sentence',
    '| Refund | Amount |\n| --- |\n| #1 | Rs 50 |',
    'Refund | Amount\n--- | nonsense\n#1 | Rs 50',
  ]) {
    const root = renderMarkdown(makeDoc(), source);
    assert.equal(root.querySelectorAll('table').length, 0);
    assert.equal(root.textContent, source.replace(/\n/g, ''));
  }
  const root = renderMarkdown(makeDoc(),
    '| Refund | Amount |\n| --- | --- |\n| #1 | Rs 50 |\n| #2 | Rs 60 | Extra data |');
  assert.equal(root.querySelectorAll('td').length, 2);
  assert.match(root.textContent, /\| #2 \| Rs 60 \| Extra data \|/);
});

test('renders pipe rows in fenced code literally, not as a table', () => {
  const source = '```markdown\nA | B\n--- | ---\n1 | 2\n```';
  const root = renderMarkdown(makeDoc(), source);
  assert.equal(root.querySelectorAll('table').length, 0);
  assert.equal(root.querySelectorAll('code')[0].textContent, 'A | B\n--- | ---\n1 | 2');
});

test('table cells use the same safe URL and text rendering as paragraphs', () => {
  const source = '| Details | Link |\n| --- | --- |\n| <img src="test" alt="test"> | [Unsupported](ftp://example.com/test) |\n' +
    '| **Policy** | [Read policy](https://example.com/help) |';
  const root = renderMarkdown(makeDoc(), source);
  assert.equal(root.querySelectorAll('td').length, 4);
  assert.equal(root.querySelectorAll('img').length, 0);
  assert.equal(root.querySelectorAll('script').length, 0);
  assert.equal(root.querySelectorAll('a').length, 1);
  assert.equal(root.querySelectorAll('a')[0].getAttribute('href'), 'https://example.com/help');
  assert.match(root.textContent, /<img src="test" alt="test">/);
  assert.match(root.textContent, /\[Unsupported\]\(ftp:\/\/example\.com\/test\)/);
});
