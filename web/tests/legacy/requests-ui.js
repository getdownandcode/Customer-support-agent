import { ApiError } from '../../api.js';
import { createEl, replaceChildren } from '../../dom.js';
import { formatDateTime, formatRs, refundReasonLabel, refundStatusLabel } from '../../view-models.js';

export const requestHref = (kind, id) => `#requests/${kind}/${id}`;
const statusLabel = (status) => status === 'closed' ? 'Resolved' :
  status === 'open' ? 'Open' : status === 'pending' ? 'Pending review' : refundStatusLabel(status);
const statusClass = (status) => ['pending', 'approved', 'rejected', 'open', 'closed'].includes(status)
  ? `status-badge status-badge--${status}` : 'status-badge';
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
  const pendingReplies = new Map();
  let active = false;
  let customerId = null;
  let replyDraft = null;
  let authEpoch = 0;
  let listEpoch = 0;
  let detailEpoch = 0;
  let cursor = null;
  let selected = null;
  let filterNavigation = false;
  const errors = { list: null, detail: null };
  let listStatus = '';
  let items = [];

  function renderFeedback() {
    const failure = errors[selected ? 'detail' : 'list'];
    errorBox.textContent = failure?.message || '';
    errorBox.hidden = !failure;
    retry.hidden = !failure;
    message.textContent = selected ? '' : listStatus;
  }

  function setError(error, again, view) {
    if (error instanceof ApiError && error.status === 401) {
      if (error.sessionExpired !== false) onSessionExpired();
      return;
    }
    errors[view] = {
      message: error.status === 404 ? 'This request is unavailable.' :
        'Could not load your requests. Please try again.',
      retry: again,
    };
    renderFeedback();
  }

  function clearError(view) {
    errors[view] = null;
    renderFeedback();
  }

  function time(value) {
    return node('time', formatDateTime(value), { datetime: value, title: 'Shown in your local time' });
  }

  function summary(request) {
    const card = node('article', null, {}, 'request-card');
    const top = node('div', null, {}, 'request-card__top');
    top.appendChild(node('h3', title(request)));
    top.appendChild(node('span', statusLabel(request.status), {}, statusClass(request.status)));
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
    if (!items.length) list.appendChild(node('p', filterKind.value || filterStatus.value ?
      'No requests match these filters.' :
      'No requests yet. Use chat or request a refund.', {}, 'placeholder'));
    more.hidden = Boolean(selected) || !cursor;
  }

  async function load({ append = false } = {}) {
    if (!active) return;
    const epoch = ++listEpoch;
    const sessionEpoch = authEpoch;
    const next = append ? cursor : null;
    clearError('list');
    refresh.disabled = true;
    more.disabled = true;
    list.setAttribute('aria-busy', 'true');
    listStatus = 'Loading requests…';
    renderFeedback();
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
      listStatus = `${items.length} request${items.length === 1 ? '' : 's'} shown. Times are local.`;
      renderFeedback();
      if (append) {
        // The old Load more button may disappear on the last page. Move to the first new card.
        const newCard = list.children[items.length - page.items.length];
        newCard?.querySelectorAll('a')[0]?.focus();
      }
    } catch (error) {
      if (active && sessionEpoch === authEpoch && error instanceof ApiError &&
          error.status === 401 && error.sessionExpired !== false) {
        onSessionExpired();
        return;
      }
      if (!active || epoch !== listEpoch) return;
      listStatus = '';
      setError(error, () => load({ append }), 'list');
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
    focus = focus || Boolean(selected?.kind === kind && selected?.id === id && selected.focusPending);
    selected = { kind, id, focusPending: focus };
    const epoch = ++detailEpoch;
    const sessionEpoch = authEpoch;
    clearError('detail');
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
      const history = node('section', null, { 'aria-labelledby': 'request-history-title' }, 'request-history');
      history.appendChild(node('h4', 'Request history', { id: 'request-history-title' }));
      if (request.legacy_history) history.appendChild(node('p',
        'Limited history: this request predates tracking. Earlier changes and their times are unavailable.',
        {}, 'feedback'));
      const timeline = node('ol', null, { 'aria-label': 'Request history' }, 'request-timeline');
      for (const event of request.events) {
        const entry = node('li');
        const eventHeader = node('div', null, {}, 'request-event-header');
        eventHeader.appendChild(node('p', event.kind === 'reopened' ? 'Reopened' : statusLabel(event.status), {}, 'request-event-status'));
        eventHeader.appendChild(time(event.created_at));
        entry.appendChild(eventHeader);
        entry.appendChild(node('p', event.customer_message, {}, 'request-event-message'));
        timeline.appendChild(entry);
      }
      history.appendChild(timeline);
      if (!request.events.length) history.appendChild(node('p', 'No recorded events.', {}, 'muted'));
      if (request.kind === 'ticket') {
        card.appendChild(node('h4', 'Replies'));
        card.appendChild(node('p', 'Private staff notes are never shown here.', {}, 'muted'));
        if (request.replies?.length) {
          const replies = node('ol', null, { 'aria-label': 'Ticket replies' }, 'request-timeline');
          for (const reply of request.replies) {
            const entry = node('li');
            entry.appendChild(node('p',
              reply.author_type === 'staff' ? 'Support team' : 'You',
              {}, 'request-event-status'));
            entry.appendChild(node('p', reply.body));
            entry.appendChild(time(reply.created_at));
            replies.appendChild(entry);
          }
          card.appendChild(replies);
        } else {
          card.appendChild(node('p', 'No replies yet.', {}, 'muted'));
        }
        const form = node('form', null, { novalidate: true }, 'request-reply');
        const label = node('label', 'Reply to support');
        label.setAttribute('for', `request-reply-${kind}-${id}`);
        const input = node('textarea', null, {
          id: `request-reply-${kind}-${id}`,
          name: 'body',
          rows: '2',
          maxlength: '4000',
          placeholder: 'Write a reply to support…',
        });
        if (replyDraft?.customerId === customerId && replyDraft.ticketId === id) {
          input.value = replyDraft.text;
        }
        const send = node('button', 'Send reply', { type: 'submit' }, 'button button--primary button--compact');
        const replyError = node('p', null, { role: 'alert' }, 'feedback feedback--error');
        replyError.hidden = true;
        form.appendChild(label);
        form.appendChild(input);
        form.appendChild(send);
        form.appendChild(replyError);
        const inFlight = pendingReplies.get(id);
        if (inFlight) {
          input.value = inFlight.text;
          input.disabled = true;
          send.disabled = true;
          inFlight.controls = { input, send, replyError };
        }
        form.addEventListener('submit', async (event) => {
          event.preventDefault();
          const text = String(input.value || '').trim();
          if (!text || !active || epoch !== detailEpoch || sessionEpoch !== authEpoch ||
              pendingReplies.has(id) || typeof api.replyToTicket !== 'function') return;
          const submission = { text, controls: { input, send, replyError } };
          pendingReplies.set(id, submission);
          input.disabled = true;
          send.disabled = true;
          replyError.hidden = true;
          try {
            await api.replyToTicket(id, text);
            if (!active || sessionEpoch !== authEpoch) return;
            const currentInput = submission.controls.input;
            if (String(currentInput.value || '').trim() === text) currentInput.value = '';
            if (replyDraft?.customerId === customerId && replyDraft.ticketId === id) replyDraft = null;
            if (epoch !== detailEpoch) return;
            pendingReplies.delete(id);
            await open(kind, id, { focus: false });
          } catch (error) {
            if (!active || sessionEpoch !== authEpoch) return;
            if (error instanceof ApiError && error.status === 401) {
              if (error.sessionExpired !== false) onSessionExpired();
              return;
            }
            if (selected?.kind !== kind || selected?.id !== id) return;
            submission.controls.replyError.textContent = 'Could not send your reply. Please try again.';
            submission.controls.replyError.hidden = false;
          } finally {
            if (pendingReplies.get(id) === submission) {
              pendingReplies.delete(id);
              submission.controls.input.disabled = false;
              submission.controls.send.disabled = false;
            }
          }
        });
        card.appendChild(form);
      }
      const layout = node('div', null, {}, 'request-detail-grid');
      layout.appendChild(card);
      layout.appendChild(history);
      replaceChildren(doc, detail, [layout]);
      if (focus) {
        detailHeading.focus({ preventScroll: true });
        root.scrollIntoView?.({ block: 'start', behavior: 'auto' });
      }
      selected.focusPending = false;
    } catch (error) {
      if (active && sessionEpoch === authEpoch && error instanceof ApiError &&
          error.status === 401 && error.sessionExpired !== false) {
        onSessionExpired();
        return;
      }
      if (!active || epoch !== detailEpoch) return;
      replaceChildren(doc, detail, []);
      setError(error, () => open(kind, id), 'detail');
      if (focus && active) retry.focus();
      if (active) selected.focusPending = false;
    } finally {
      if (active && epoch === detailEpoch) detail.setAttribute('aria-busy', 'false');
    }
  }

  function showList({ focus = false } = {}) {
    detailEpoch += 1;
    selected = null;
    clearError('detail');
    detail.hidden = true;
    detail.setAttribute('aria-busy', 'false');
    replaceChildren(doc, detail, []);
    list.hidden = false;
    back.hidden = true;
    more.hidden = !cursor;
    if (focus) {
      heading.focus({ preventScroll: true });
      root.scrollIntoView?.({ block: 'start', behavior: 'auto' });
    }
  }

  function navigate(hash, { focus = true } = {}) {
    const preserveFilterFocus = hash === '#requests' && filterNavigation;
    filterNavigation = false;
    const match = /^#requests\/(refund|ticket)\/([1-9]\d*)$/.exec(hash || '');
    if (match) return open(match[1], Number(match[2]), { focus });
    showList({ focus: focus && hash === '#requests' && !preserveFilterFocus });
  }

  refresh.addEventListener('click', () => {
    void refreshRequests();
  });
  more.addEventListener('click', () => { void load({ append: true }); });
  retry.addEventListener('click', () => {
    const failure = errors[selected ? 'detail' : 'list'];
    if (failure) void failure.retry();
  });
  back.addEventListener('click', (event) => {
    event.preventDefault();
    onNavigate('#requests');
    showList({ focus: true });
  });
  function syncStatusOptions() {
    const allowed = filterKind.value === 'refund' ? ['', 'pending', 'approved', 'rejected'] :
      filterKind.value === 'ticket' ? ['', 'open', 'closed'] : null;
    if (allowed && !allowed.includes(filterStatus.value)) filterStatus.value = '';
    for (const option of filterStatus.querySelectorAll('option')) {
      option.disabled = Boolean(allowed && !allowed.includes(option.value));
    }
  }
  for (const control of [filterKind, filterStatus]) control.addEventListener('change', () => {
    syncStatusOptions();
    filterNavigation = true;
    onNavigate('#requests');
    showList();
    void load();
  });

  async function refreshRequests() {
    if (!active) return;
    const current = selected;
    await Promise.all([load(), current ? open(current.kind, current.id, { focus: false }) : null]);
  }

  return {
    async start(hash, authenticatedCustomerId = null) {
      if (authenticatedCustomerId !== customerId) replyDraft = null;
      customerId = authenticatedCustomerId;
      pendingReplies.clear();
      authEpoch += 1;
      active = true;
      filterKind.disabled = false;
      filterStatus.disabled = false;
      // Start both reads immediately; route changes invalidate the detail through detailEpoch.
      const listing = load();
      await Promise.all([listing, navigate(hash)]);
    },
    navigate,
    refresh: refreshRequests,
    clear({ preserveDraft = false } = {}) {
      const input = detail.querySelectorAll('textarea')[0];
      if (!preserveDraft) replyDraft = null;
      else if (customerId !== null && selected?.kind === 'ticket' && input) {
        replyDraft = input.value ? { customerId, ticketId: selected.id, text: input.value } : null;
      }
      pendingReplies.clear();
      authEpoch += 1;
      active = false;
      listEpoch += 1;
      detailEpoch += 1;
      selected = null;
      filterNavigation = false;
      cursor = null;
      items = [];
      errors.list = null;
      errors.detail = null;
      renderFeedback();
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
      syncStatusOptions();
      filterKind.disabled = true;
      filterStatus.disabled = true;
      message.textContent = 'Sign in to see your requests.';
      root.removeAttribute('aria-busy');
    },
  };
}
