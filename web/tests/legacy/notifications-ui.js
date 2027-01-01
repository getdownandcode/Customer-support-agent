import { ApiError } from '../../api.js';
import { createEl, replaceChildren } from '../../dom.js';
import { requestHref } from './requests-ui.js';
import { formatDateTime } from '../../view-models.js';

// Notification refreshes never rerender the chat, request detail, or reply composer.
export function createNotificationsUi(doc, { api, onSessionExpired, clock = doc.defaultView,
  currentHash = () => doc.defaultView?.location.hash, onSameRoute = () => {} }) {
  const get = (id) => doc.getElementById('notifications' + id);
  const toggle = get('-toggle'), panel = get(''), badge = get('-badge');
  const list = get('-list'), status = get('-status'), refresh = get('-refresh'), more = get('-more');
  let active = false, generation = 0, operation = 0, timer = null;
  let loading = false, writing = false, paged = false, cursor = null, rows = [];
  const visible = () => doc.visibilityState !== 'hidden';
  const el = (tag, text, className = '', attrs = {}) => createEl(doc, tag, { text, className, attrs });

  function controls() {
    refresh.disabled = loading || writing;
    // Keep the pager focusable while its request is pending.
    more.setAttribute('aria-disabled', String(loading || writing));
    more.hidden = !cursor;
    for (const button of list.querySelectorAll('button')) button.disabled = writing;
  }
  function count(value) {
    badge.textContent = String(value);
    badge.hidden = value === 0;
    toggle.setAttribute('aria-label', `Updates, ${value} unread`);
  }
  function cards() {
    const session = generation;
    const focusId = doc.activeElement?.getAttribute('data-notice-focus');
    replaceChildren(doc, list, rows.map((row) => {
      const unread = row.read_at === null;
      const card = el('article', null, 'request-card' + (unread ? ' notification-unread' : ''));
      const title = { refund_reviewed: 'Refund reviewed', ticket_reply: 'Support replied', ticket_resolved: 'Ticket resolved' }[row.kind];
      card.appendChild(el('h3', title + (unread ? ' · Unread' : '')));
      card.appendChild(el('p', row.message));
      card.appendChild(el('time', formatDateTime(row.created_at), '', { datetime: row.created_at }));
      const link = el('a', `View ${row.request_kind} #${row.request_id}`, 'request-detail-link',
        { href: requestHref(row.request_kind, row.request_id), 'data-notice-focus': 'link-' + row.id });
      // Routing normally replaces the current request detail. Leave its unsent reply intact.
      link.addEventListener('click', (event) => {
        if (!active || session !== generation) { event.preventDefault(); return; }
        const draft = doc.getElementById('request-detail')?.querySelectorAll('textarea')[0]?.value;
        if (draft) { link.setAttribute('target', '_blank'); link.setAttribute('rel', 'noopener'); }
        else {
          link.removeAttribute('target');
          // A same-fragment click never fires hashchange. Explicitly reload that request
          // for normal clicks only; modifier clicks retain native new-tab behavior.
          const hash = link.getAttribute('href');
          if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey &&
              currentHash() === hash) {
            event.preventDefault();
            return onSameRoute(hash);
          }
        }
      });
      card.appendChild(link);
      if (unread) {
        const button = el('button', 'Mark as read', 'button button--quiet', {
          type: 'button', 'aria-label': `Mark ${row.request_kind} #${row.request_id} update as read`,
          'data-notice-focus': 'mark-' + row.id });
        button.addEventListener('click', () => session === generation && mark(row.id));
        card.appendChild(button);
      }
      return card;
    }));
    if (focusId) {
      const targets = [...list.querySelectorAll('a'), ...list.querySelectorAll('button')];
      const find = (id) => targets.find((node) => node.getAttribute('data-notice-focus') === id);
      (find(focusId) || find(focusId.replace('mark-', 'link-')))?.focus();
    }
  }
  function failed(error, fallback) {
    if (error instanceof ApiError && error.status === 401) {
      if (error.sessionExpired !== false) onSessionExpired();
    } else status.textContent = fallback;
  }
  async function load(mode = 'first') {
    if (!active || !visible() || loading || writing || (mode === 'more' && !cursor)) return;
    const session = generation, seq = ++operation;
    loading = true; controls();
    try {
      const page = await api.listNotifications({ cursor: mode === 'more' ? cursor : null });
      if (seq !== operation) return;
      count(page.unread_count);
      // Don't discard older pages or shift the user's reading position during a poll.
      if (paged && mode === 'poll') {
        const readTimes = new Map(page.items.map((row) => [row.id, row.read_at]));
        const next = rows.map((row) => {
          const readAt = readTimes.get(row.id);
          return readAt === undefined || readAt === row.read_at ? row : { ...row, read_at: readAt };
        });
        if (next.some((row, index) => row !== rows[index])) {
          rows = next;
          cards();
        }
        status.textContent = 'Viewing older updates. Refresh to see the latest.';
        return;
      }
      const firstAppendedIndex = rows.length;
      const next = mode === 'more'
        ? [...new Map([...rows, ...page.items].map((row) => [row.id, row])).values()] : page.items;
      paged = mode === 'more'; cursor = page.next_cursor;
      if (JSON.stringify(next) !== JSON.stringify(rows)) { rows = next; cards(); }
      if (mode === 'more' && !cursor && !panel.hidden && doc.activeElement === more) {
        const link = list.children[firstAppendedIndex]?.querySelectorAll('a')[0];
        (link ?? get('-title')).focus();
      }
      status.textContent = rows.length ? '' : 'No updates yet.';
    } catch (error) {
      if (session === generation && (seq === operation || (error instanceof ApiError && error.status === 401))) failed(error, 'Could not load updates. Check your connection and refresh.');
    } finally {
      if (seq === operation) { loading = false; controls(); }
    }
  }
  async function mark(id) {
    if (!active || !visible() || writing || !rows.some((row) => row.id === id && row.read_at === null)) return;
    const seq = ++operation; // A previous poll must not restore the old badge.
    loading = false; writing = true; controls();
    try {
      const result = await api.markNotificationRead(id);
      if (seq !== operation) return;
      rows = rows.map((row) => row.id === id ? { ...row, read_at: result.read_at } : row);
      count(result.unread_count); cards();
      status.textContent = 'Marked as read.';
    } catch (error) {
      if (seq === operation) failed(error, 'Read status could not be confirmed. Refresh to check.');
    } finally {
      if (seq === operation) { writing = false; controls(); }
    }
  }
  function stopTimer() {
    if (timer !== null) clock?.clearInterval(timer);
    timer = null;
  }
  function watch() {
    stopTimer();
    if (!active || !visible()) return;
    timer = clock?.setInterval(() => { void load('poll'); }, 60000) ?? null;
    return load('poll');
  }
  doc.addEventListener?.('visibilitychange', watch);
  refresh.addEventListener('click', () => load());
  more.addEventListener('click', () => load('more'));
  toggle.addEventListener('click', () => {
    if (!active) return;
    panel.hidden = !panel.hidden;
    toggle.setAttribute('aria-expanded', String(!panel.hidden));
    if (!panel.hidden) get('-title').focus();
  });
  function clear() {
    stopTimer(); generation++; operation++;
    active = loading = writing = paged = false;
    cursor = null; rows = []; replaceChildren(doc, list, []);
    status.textContent = ''; badge.textContent = ''; badge.hidden = true;
    toggle.hidden = panel.hidden = true;
    toggle.setAttribute('aria-expanded', 'false'); toggle.removeAttribute('aria-label'); controls();
  }
  return { clear, start() {
    clear(); toggle.hidden = false; active = true; status.textContent = 'Loading updates…';
    return watch();
  } };
}
