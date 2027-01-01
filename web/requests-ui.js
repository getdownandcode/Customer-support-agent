import { ApiError } from './api.js';
import { createEl, replaceChildren } from './dom.js';
import { formatDateTime, formatRs, refundReasonLabel, refundStatusLabel } from './view-models.js';

export const requestHref = (kind, id) => `#requests/${kind}/${id}`;
const statusLabel = (status) => status === 'closed' ? 'Resolved' :
  status === 'open' ? 'Open' : refundStatusLabel(status);
const title = (request) => `${request.kind === 'refund' ? 'Refund' : 'Ticket'} #${request.id}`;

export function createRequestsUi(doc, { api, onSessionExpired, onNavigate = () => {} }) {
  const root = doc.getElementById('requests');
  const node = (tag, text, attrs = {}, className = '') => createEl(doc, tag, { text, attrs, className });
  const heading = doc.getElementById('requests-title');
  const list = doc.getElementById('requests-list');
  const detail = doc.getElementById('request-detail');
  const message = doc.getElementById('requests-status');
  const errorBox = doc.getElementById('requests-error');
  const filterKind = doc.getElementById('requests-kind');
  const filterStatus = doc.getElementById('requests-filter-status');
  const refresh = doc.getElementById('requests-refresh');
  const more = doc.getElementById('requests-more');
  const retry = doc.getElementById('requests-retry');
  const back = doc.getElementById('requests-back');
  let active = false;
  let listEpoch = 0;
  let detailEpoch = 0;
  let navigationEpoch = 0;
  let cursor = null;
  let selected = null;
  let failed = null;
  let items = [];

  function setError(error, again) {
    if (error instanceof ApiError && error.status === 401) { onSessionExpired(); return; }
    errorBox.textContent = error.status === 404 ? 'This request is unavailable.' :
      'Could not load your requests. Please try again.';
    errorBox.hidden = false;
    retry.hidden = false;
    failed = again;
  }

  function clearError() {
    errorBox.textContent = '';
    errorBox.hidden = true;
    retry.hidden = true;
    failed = null;
  }

  function time(value) {
    return node('time', formatDateTime(value), { datetime: value, title: 'Shown in your local time' });
  }

  function summary(request) {
    const card = node('article', null, {}, 'request-card');
    const top = node('div', null, {}, 'request-card__top');
    top.appendChild(node('h3', title(request)));
    top.appendChild(node('span', statusLabel(request.status), {}, 'status-badge'));
    card.appendChild(top);
    card.appendChild(node('p', request.order_id ? `Order #${request.order_id}` : 'General support', {}, 'muted'));
    if (request.amount !== null) card.appendChild(node('p', formatRs(request.amount), {}, 'request-amount'));
    card.appendChild(node('p', request.kind === 'refund' ?
      (request.reason === 'cancelled' ? 'Order cancelled' : refundReasonLabel(request.reason)) : request.reason));
    card.appendChild(time(request.created_at));
    return card;
  }

  function renderList() {
    replaceChildren(doc, list, items.map((request) => {
      const card = summary(request);
      const link = node('a', `View ${title(request).toLowerCase()}`, {
        href: requestHref(request.kind, request.id),
      }, 'request-detail-link');
      card.appendChild(link);
      return card;
    }));
    if (!items.length) list.appendChild(node('p', 'No requests match these filters.', {}, 'placeholder'));
    more.hidden = Boolean(selected) || !cursor;
  }

  async function load({ append = false } = {}) {
    if (!active) return;
    const epoch = ++listEpoch;
    const next = append ? cursor : null;
    clearError();
    refresh.disabled = true;
    more.disabled = true;
    list.setAttribute('aria-busy', 'true');
    message.textContent = 'Loading requests…';
    if (!append) {
      items = [];
      cursor = null;
      more.hidden = true;
      replaceChildren(doc, list, []);
    }
    try {
      const page = await api.listRequests({ cursor: next, kind: filterKind.value || null,
        status: filterStatus.value || null });
      if (!active || epoch !== listEpoch) return;
      items = append ? [...items, ...page.items] : page.items;
      cursor = page.next_cursor;
      renderList();
      message.textContent = `${items.length} request${items.length === 1 ? '' : 's'} shown. Times are local.`;
      if (append) {
        // The old Load more button may disappear on the last page. Move to the first new card.
        const newCard = list.children[items.length - page.items.length];
        newCard?.querySelectorAll('a')[0]?.focus();
      }
    } catch (error) {
      if (!active || epoch !== listEpoch) return;
      message.textContent = '';
      setError(error, () => load({ append }));
    } finally {
      if (active && epoch === listEpoch) {
        refresh.disabled = false;
        more.disabled = false;
        list.setAttribute('aria-busy', 'false');
      }
    }
  }

  async function open(kind, id, { focus = true } = {}) {
    if (!active) return;
    selected = { kind, id };
    const epoch = ++detailEpoch;
    clearError();
    list.hidden = true;
    more.hidden = true;
    back.hidden = false;
    detail.hidden = false;
    detail.setAttribute('aria-busy', 'true');
    replaceChildren(doc, detail, [node('p', 'Loading request…', {}, 'placeholder')]);
    try {
      const request = await api.getRequest(kind, id);
      if (!active || epoch !== detailEpoch) return;
      const card = summary(request);
      const detailHeading = card.querySelectorAll('h3')[0];
      detailHeading.setAttribute('tabindex', '-1');
      card.appendChild(node('h4', 'Request history'));
      if (request.legacy_history) card.appendChild(node('p',
        'Limited history: this request predates tracking. Earlier changes and their times are unavailable.',
        {}, 'feedback'));
      const timeline = node('ol', null, { 'aria-label': 'Request history' }, 'request-timeline');
      for (const event of request.events) {
        const entry = node('li');
        entry.appendChild(node('p', statusLabel(event.status), {}, 'request-event-status'));
        entry.appendChild(node('p', event.customer_message));
        entry.appendChild(time(event.created_at));
        timeline.appendChild(entry);
      }
      card.appendChild(timeline);
      if (!request.events.length) card.appendChild(node('p', 'No recorded events.', {}, 'muted'));
      replaceChildren(doc, detail, [card]);
      if (focus) detailHeading.focus();
    } catch (error) {
      if (!active || epoch !== detailEpoch) return;
      replaceChildren(doc, detail, []);
      setError(error, () => open(kind, id));
      if (focus && active) retry.focus();
    } finally {
      if (active && epoch === detailEpoch) detail.setAttribute('aria-busy', 'false');
    }
  }

  function showList({ focus = false } = {}) {
    navigationEpoch += 1;
    detailEpoch += 1;
    selected = null;
    clearError();
    detail.hidden = true;
    detail.setAttribute('aria-busy', 'false');
    replaceChildren(doc, detail, []);
    list.hidden = false;
    back.hidden = true;
    more.hidden = !cursor;
    if (focus) heading.focus();
  }

  function navigate(hash, { focus = true } = {}) {
    navigationEpoch += 1;
    const match = /^#requests\/(refund|ticket)\/([1-9]\d*)$/.exec(hash || '');
    if (match) return open(match[1], Number(match[2]), { focus });
    if (hash === '#requests') showList({ focus });
  }

  refresh.addEventListener('click', () => {
    void load();
    if (selected) void open(selected.kind, selected.id, { focus: false });
  });
  more.addEventListener('click', () => { void load({ append: true }); });
  retry.addEventListener('click', () => { if (failed) void failed(); });
  back.addEventListener('click', () => { showList({ focus: true }); });
  for (const control of [filterKind, filterStatus]) control.addEventListener('change', () => {
    onNavigate('#requests');
    showList();
    void load();
  });

  return {
    async start(hash) {
      const initialNavigation = ++navigationEpoch;
      active = true;
      filterKind.disabled = false;
      filterStatus.disabled = false;
      await load();
      if (active && initialNavigation === navigationEpoch) await navigate(hash, { focus: false });
    },
    navigate,
    async refresh() {
      if (!active) return;
      const previous = selected;
      await load();
      if (active && selected && selected === previous) await open(selected.kind, selected.id, { focus: false });
    },
    clear() {
      navigationEpoch += 1;
      active = false;
      listEpoch += 1;
      detailEpoch += 1;
      selected = null;
      cursor = null;
      items = [];
      clearError();
      list.hidden = false;
      list.setAttribute('aria-busy', 'false');
      replaceChildren(doc, list, []);
      replaceChildren(doc, detail, []);
      detail.hidden = true;
      detail.setAttribute('aria-busy', 'false');
      back.hidden = true;
      more.hidden = true;
      refresh.disabled = true;
      filterKind.value = '';
      filterStatus.value = '';
      filterKind.disabled = true;
      filterStatus.disabled = true;
      message.textContent = 'Sign in to see your requests.';
      root.removeAttribute('aria-busy');
    },
  };
}
