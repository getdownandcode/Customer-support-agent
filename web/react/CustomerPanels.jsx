import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ApiError } from '../api.js';
import { formatDateTime, formatRs, refundReasonLabel, refundStatusLabel } from '../view-models.js';

import { requestHref as href } from "./customer-shared.js";
const matches = (row, other) => row.kind === other.kind && row.id === other.id;
const titles = { refund_reviewed: 'Refund reviewed', ticket_reply: 'Support replied', ticket_resolved: 'Ticket resolved' };
const statuses = { pending: 'Pending review', approved: 'Approved', rejected: 'Rejected', open: 'Open', closed: 'Resolved' };
const filters = { refund: ['pending', 'approved', 'rejected'], ticket: ['open', 'closed'] };
const button = 'button button--quiet';
function route(hash) {
  const m = /^#requests\/(refund|ticket)\/([1-9]\d*)$/.exec(hash);
  return m && Number.isSafeInteger(Number(m[2])) ? { kind: m[1], id: Number(m[2]) } : null;
}
function useLive() {
  const live = useRef(true);
  useLayoutEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  return live;
}
// The HTTP client distinguishes an expired current session from an old token's late 401.
function expired(error, onExpired) {
  if (!(error instanceof ApiError) || error.status !== 401) return false;
  if (error.sessionExpired !== false) onExpired();
  return true;
}
function Stamp({ at }) { return <time dateTime={at} title="Shown in your local time">{formatDateTime(at)}</time>; }
function Summary({ row, detail = false, titleRef }) {
  const title = (row.kind === 'refund' ? 'Refund' : 'Ticket') + ' #' + row.id;
  return <article className="request-card">
    <div className="request-card__top"><h3 tabIndex={detail ? -1 : undefined} ref={titleRef}>{title}</h3>
      <span className={'status-badge status-badge--' + row.status}>{statuses[row.status] ?? refundStatusLabel(row.status)}</span></div>
    <p className="muted">{row.order_id ? `Order #${row.order_id}` : 'General support'}</p>
    {row.amount != null && <p className="request-amount">{formatRs(row.amount)}</p>}
    <p>{row.kind !== 'refund' ? row.reason : row.reason === 'cancelled' ? 'Order cancelled' : refundReasonLabel(row.reason)}</p>
    <Stamp at={row.created_at}/>
    {!detail && <a className="request-detail-link" href={href(row.kind, row.id)}>View {title.toLowerCase()}</a>}
  </article>;
}
function History({ row }) {
  return <section className="request-history" aria-labelledby="request-history-title">
    <h4 id="request-history-title">Request history</h4>
    {row.legacy_history && <p className="feedback">Limited history: this request predates tracking. Earlier changes and their times are unavailable.</p>}
    <ol className="request-timeline" aria-label="Request history">{row.events.map(e =>
      <li key={e.id}><div className="request-event-header"><p className="request-event-status">{e.kind === 'reopened' ? 'Reopened' : statuses[e.status]}</p>
        <Stamp at={e.created_at}/></div><p className="request-event-message">{e.customer_message}</p></li>)}</ol>
    {!row.events.length && <p className="muted">No recorded events.</p>}
  </section>;
}

function Requests({ api, onExpired, refreshKey, active, replyStore, onReplySettled, replyRefresh, setDraftActive, reread }) {
  const live = useLive(), listSeq = useRef(0), detailSeq = useRef(0);
  const [kind, setKind] = useState(''), [status, setStatus] = useState('');
  const [hash, setHash] = useState(() => window.location.hash);
  const current = route(hash);
  const [rows, setRows] = useState([]), [cursor, setCursor] = useState(null);
  const [listBusy, setListBusy] = useState(false), [listFailure, setListFailure] = useState(null);
  const [item, setItem] = useState(null), [detailBusy, setDetailBusy] = useState(false);
  const [detailFailure, setDetailFailure] = useState(''), [detailRevision, setDetailRevision] = useState(0);
  const [listRevision, setListRevision] = useState(0);
  const [, setDraftVersion] = useState(0), [, setSubmitVersion] = useState(0);
  const { values: draftStore, pending, errors } = replyStore;
  const title = useRef(null), list = useRef(null), detailTitle = useRef(null), retry = useRef(null);
  const focusLink = useRef(-1), focusRoute = useRef(window.location.hash), suppressFocus = useRef(false);
  const draft = current?.kind === 'ticket' ? draftStore.get(current.id) || '' : '';
  const detail = current && item && matches(current, item) ? item : null;
  useEffect(() => { setDraftActive(Boolean(draft)); return () => setDraftActive(false); }, [draft, setDraftActive]);

  useEffect(() => {
    const change = () => {
      focusRoute.current = suppressFocus.current ? '' : window.location.hash;
      suppressFocus.current = false;
      setHash(window.location.hash);
    };
    window.addEventListener('hashchange', change);
    return () => window.removeEventListener('hashchange', change);
  }, []);
  useLayoutEffect(() => {
    if (!active || focusRoute.current !== hash) return;
    const target = current ? (detailFailure ? retry.current : detail ? detailTitle.current : null) :
      (hash === '#requests' ? title.current : null);
    if (target) {
      focusRoute.current = ''; target.focus({ preventScroll: true });
      title.current?.closest('section')?.scrollIntoView({ block: 'start' });
    }
  }, [active, hash, detail, detailFailure, current]);
  useLayoutEffect(() => {
    if (focusLink.current >= 0) {
      list.current?.querySelectorAll('a')[focusLink.current]?.focus(); focusLink.current = -1;
    }
  }, [rows]);

  const loadList = useCallback(async (nextCursor = null) => {
    if (!active) return;
    const seq = ++listSeq.current;
    setListBusy(true); setListFailure(null);
    if (!nextCursor) { setRows([]); setCursor(null); }
    try {
      const page = await api.listRequests({ cursor: nextCursor, kind: kind || null, status: status || null });
      if (!live.current || seq !== listSeq.current) return;
      if (nextCursor) {
        focusLink.current = list.current?.querySelectorAll('a').length ?? -1;
        setRows(prev => [...prev, ...page.items.filter(row => !prev.some(old => matches(row, old)))]);
      } else setRows(page.items);
      setCursor(page.next_cursor);
    } catch (error) {
      if (!live.current || expired(error, onExpired) || seq !== listSeq.current) return;
      setListFailure({ cursor: nextCursor, message: 'Could not load your requests. Please try again.' });
    } finally { if (live.current && seq === listSeq.current) setListBusy(false); }
  }, [active, api, kind, status, live, onExpired]);
  useEffect(() => { void loadList(); return () => { listSeq.current++; }; }, [loadList, listRevision, refreshKey]);

  // Keep same-ticket content (including focus and draft) in place while a refresh is pending.
  useEffect(() => {
    const selected = route(hash), seq = ++detailSeq.current;
    if (!active || !selected) { setItem(null); setDetailFailure(''); setDetailBusy(false); return; }
    setDetailBusy(true); setDetailFailure('');
    // A snapshot started before an uncertain write settled is not proof of its outcome.
    const failure = errors.get(selected.id);
    api.getRequest(selected.kind, selected.id).then(result => {
      if (!live.current || seq !== detailSeq.current) return;
      if (result.kind === 'ticket' && failure?.hold && failure === errors.get(selected.id)) {
        const recorded = result.replies.some(reply => reply.id > failure.lastId && reply.author_type === 'customer' && reply.body === failure.text);
        if (recorded) {
          if (draftStore.get(selected.id)?.trim() === failure.text) draftStore.delete(selected.id);
          errors.delete(selected.id);
        } else errors.set(selected.id, { message: 'Thread refreshed. Check the replies before sending again.' });
      }
      setItem(result);
    }).catch(error => {
      if (!live.current || expired(error, onExpired) || seq !== detailSeq.current) return;
      setItem(null); setDetailFailure(error.status === 404 ? 'This request is unavailable.' : 'Could not load your requests. Please try again.');
    }).finally(() => { if (live.current && seq === detailSeq.current) setDetailBusy(false); });
    return () => { detailSeq.current++; };
  }, [active, api, hash, detailRevision, reread, refreshKey, replyRefresh, live, onExpired, draftStore, errors]);

  function filter(nextKind, nextStatus) {
    setKind(nextKind); setStatus(nextKind && nextStatus && !filters[nextKind].includes(nextStatus) ? '' : nextStatus);
    if (location.hash !== '#requests') { suppressFocus.current = true; window.location.hash = '#requests'; }
  }
  function updateDraft(id, text) {
    if (text) draftStore.set(id, text); else draftStore.delete(id);
    setDraftVersion(n => n + 1);
  }
  async function reply(event) {
    event.preventDefault();
    const id = current?.id, text = draft.trim();
    if (!id || current.kind !== 'ticket' || !text || pending.has(id) || errors.get(id)?.hold || !live.current) return;
    const lastId = Math.max(0, ...(detail?.replies ?? []).map(r => r.id));
    pending.add(id); errors.delete(id); setSubmitVersion(n => n + 1);
    let committed = false;
    try {
      await api.replyToTicket(id, text);
      committed = true;
      if (draftStore.get(id)?.trim() === text) draftStore.delete(id);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        if (live.current) expired(error, onExpired);
        return;
      }
      errors.set(id, error.ambiguous ? {
        message: 'Delivery could not be confirmed. Refresh the thread before sending again.', hold: true, text, lastId,
      } : { message: 'Could not send your reply. Please try again.' });
    } finally {
      // The original mount may have expired; settle the captured customer store,
      // retaining the retry lock and outcome for the next mount of that customer.
      pending.delete(id);
      onReplySettled(replyStore, committed);
    }
  }
  const failure = current ? detailFailure : listFailure?.message;
  const statusText = !active ? 'Sign in to see your requests.' : current || listFailure ? '' : listBusy ?
    'Loading requests…' : `${rows.length} request${rows.length === 1 ? '' : 's'} shown. Times are local.`;
  return <section id="requests" className="requests-workspace" aria-labelledby="requests-title">
    <div className="requests-header"><div><h2 id="requests-title" ref={title} tabIndex={-1}>Refunds &amp; support tickets</h2>
      {current?.kind !== 'ticket' && <p className="muted">Refund records are simulated, not bank payments.</p>}</div>
      <div className="request-filters" aria-label={current ? 'Request actions' : 'Request filters'}>
        {current ? <a id="requests-back" className={button} href="#requests" hidden={!active}>
          <span aria-hidden="true">←</span> Back to list</a> : <>
          <label><span className="sr-only">Request type</span><select id="requests-kind" disabled={!active} value={kind} onChange={e => filter(e.target.value, status)}>
            <option value="">All types</option><option value="refund">Refunds</option><option value="ticket">Support tickets</option></select></label>
          <label><span className="sr-only">Status</span><select id="requests-filter-status" disabled={!active} value={status} onChange={e => filter(kind, e.target.value)}>
            <option value="">All statuses</option>{Object.entries(statuses).map(([k,v]) =>
              <option key={k} value={k} disabled={Boolean(kind && !filters[kind].includes(k))}>{v}</option>)}</select></label>
        </>}
        <button id="requests-refresh" className={button} disabled={!active || listBusy || detailBusy} onClick={() => {
          setListRevision(n => n+1); setDetailRevision(n => n+1);
        }}>Refresh</button></div></div>
    <p id="requests-status" className="status-line" role="status" aria-live="polite">{statusText}</p>
    <p id="requests-error" className="feedback feedback--error" role="alert" hidden={!failure}>{failure}</p>
    <button id="requests-retry" className={button} hidden={!failure} ref={retry} onClick={() =>
      current ? setDetailRevision(n=>n+1) : void loadList(listFailure?.cursor)}>Try again</button>
    <div id="requests-list" className="requests-list" aria-busy={listBusy} hidden={active && Boolean(current)} ref={list}>
      {rows.map(row => <Summary key={href(row.kind,row.id)} row={row}/>)}
      {active && !rows.length && !listBusy && !listFailure && <p className="placeholder">{kind || status ? 'No requests match these filters.' :
        'No requests yet. Use chat or request a refund.'}</p>}</div>
    <div id="request-detail" aria-busy={detailBusy} hidden={!active || !current}>
      {!detail && detailBusy && <p className="placeholder">Loading request…</p>}
      {detail && <div className={'request-detail-grid' + (detail.kind === 'ticket' ? ' request-detail-grid--ticket' : '')}>
        <Summary row={detail} detail titleRef={detailTitle}/>
        {detail.kind === 'ticket' && <section className="request-thread" aria-labelledby="request-replies-title">
          <h4 id="request-replies-title">Replies</h4><p className="muted">Private staff notes are never shown here.</p>
          {detail.replies?.length ? <ol aria-label="Ticket replies" className="request-timeline">{detail.replies.map(r =>
            <li key={r.id}><p className="request-event-status">{r.author_type === 'staff' ? 'Support team' : 'You'}</p><p>{r.body}</p><Stamp at={r.created_at}/></li>)}</ol> :
            <p className="muted">No replies yet.</p>}
          <form className="request-reply" noValidate onSubmit={reply}>
            <label htmlFor={`request-reply-ticket-${detail.id}`}>Reply to support</label>
            <textarea id={`request-reply-ticket-${detail.id}`} name="body" rows={3} maxLength={4000} placeholder="Write a reply to support…"
              value={draft} onChange={e => updateDraft(detail.id, e.target.value)} disabled={pending.has(detail.id)}/>
            <button type="submit" className="button button--primary button--compact" disabled={pending.has(detail.id) || Boolean(errors.get(detail.id)?.hold)}>Send reply</button>
            <p role="alert" className="feedback feedback--error" hidden={!errors.has(detail.id)}>{errors.get(detail.id)?.message}</p>
          </form></section>}
        <History row={detail}/></div>}</div>
    <button id="requests-more" className={button} hidden={!active || Boolean(current) || !cursor} disabled={listBusy} onClick={() => void loadList(cursor)}>Load more requests</button>
  </section>;
}

function Notifications({ api, onExpired, active, updatesOpen, setUnreadCount, draftActive, onSameRoute }) {
  const live = useLive(), seq = useRef(0), op = useRef('');
  const page = useRef({ rows: [], cursor: null, paged: false });
  const [state, setState] = useState(page.current), [busy, setBusy] = useState(''), [status, setStatus] = useState('Loading updates…');
  const heading = useRef(null), more = useRef(null), list = useRef(null), focus = useRef(null);
  function apply(next) { page.current = next; setState(next); }
  useLayoutEffect(() => { if (updatesOpen && active) heading.current?.focus(); }, [updatesOpen, active]);
  useLayoutEffect(() => {
    const key = focus.current;
    if (!key) return;
    focus.current = null;
    const target = list.current?.querySelector(`[data-notice-focus="link-${key}"]`) || heading.current;
    target?.focus();
  }, [state]);
  const load = useCallback(async (mode = 'first') => {
    const old = page.current;
    if (!active || document.hidden || op.current || (mode === 'more' && !old.cursor)) return;
    const token = ++seq.current; op.current = 'read'; setBusy('read');
    try {
      const result = await api.listNotifications({ cursor: mode === 'more' ? old.cursor : null });
      if (!live.current || token !== seq.current) return;
      setUnreadCount(result.unread_count);
      if (old.paged && mode === 'poll') {
        const fresh = new Map(result.items.map(item => [item.id,item.read_at]));
        apply({ ...old, rows: old.rows.map(item => fresh.has(item.id) ? { ...item, read_at: fresh.get(item.id) } : item) });
        setStatus('Viewing older updates. Refresh to see the latest.');
      } else {
        const rows = mode === 'more' ? [...new Map([...old.rows,...result.items].map(row => [row.id,row])).values()] : result.items;
        if (mode === 'more' && !result.next_cursor && document.activeElement === more.current)
          focus.current = rows[old.rows.length]?.id || 'heading';
        apply({ rows, cursor: result.next_cursor, paged: mode === 'more' });
        setStatus(rows.length ? '' : 'No updates yet.');
      }
    } catch (error) {
      if (live.current && !expired(error, onExpired) && token === seq.current) setStatus('Could not load updates. Check your connection and refresh.');
    } finally { if (live.current && token === seq.current) { op.current=''; setBusy(''); } }
  }, [api, active, live, onExpired, setUnreadCount]);
  useEffect(() => {
    if (!active) return;
    let timer;
    const watch = () => {
      clearInterval(timer);
      if (!document.hidden) { void load('poll'); timer = setInterval(() => void load('poll'), 60000); }
    };
    watch(); document.addEventListener('visibilitychange', watch);
    return () => { clearInterval(timer); document.removeEventListener('visibilitychange', watch); seq.current++; op.current=''; };
  }, [active, load]);
  async function mark(row) {
    if (!live.current || document.hidden || op.current === 'write' || !page.current.rows.some(r => r.id===row.id && r.read_at === null)) return;
    const token=++seq.current;
    op.current = 'write'; setBusy('write');
    try {
      const result = await api.markNotificationRead(row.id);
      if (!live.current || token!==seq.current) return;
      if (document.activeElement?.getAttribute('data-notice-focus') === 'mark-' + row.id) focus.current = row.id;
      apply({ ...page.current, rows: page.current.rows.map(r => r.id===row.id ? {...r,read_at:result.read_at} : r) });
      setUnreadCount(result.unread_count); setStatus('Marked as read.');
    } catch (error) {
      if (live.current && !expired(error,onExpired) && token===seq.current) setStatus('Read status could not be confirmed. Refresh to check.');
    } finally { if (live.current && token===seq.current) { op.current=''; setBusy(''); } }
  }
  return <section id="notifications" className="requests-workspace" aria-labelledby="notifications-title" hidden={!active || !updatesOpen}>
    <div className="requests-header"><div><h2 id="notifications-title" ref={heading} tabIndex={-1}>Your updates</h2>
      <p className="muted">Refund decisions and replies from support.</p></div>
      <button id="notifications-refresh" className={button} disabled={Boolean(busy)} onClick={()=>void load()}>Refresh</button></div>
    <p id="notifications-status" className="status-line" role="status">{status}</p>
    <div id="notifications-list" className="requests-list" ref={list}>{state.rows.map(row => {
      const unseen = row.read_at === null, hash = href(row.request_kind,row.request_id);
      return <article key={row.id} className={'request-card' + (unseen ? ' notification-unread' : '')}>
        <h3>{titles[row.kind]}{unseen && ' · Unread'}</h3><p>{row.message}</p><Stamp at={row.created_at}/>
        <a href={hash} className="request-detail-link" data-notice-focus={'link-'+row.id} target={draftActive ? '_blank' : undefined}
          rel={draftActive ? 'noopener' : undefined} onClick={e => {
            if (!draftActive && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey && window.location.hash===hash) {
              e.preventDefault(); onSameRoute();
            }
          }}>View {row.request_kind} #{row.request_id}</a>
        {unseen && <button type="button" className={button} data-notice-focus={'mark-'+row.id} disabled={busy === 'write'}
          aria-label={`Mark ${row.request_kind} #${row.request_id} update as read`} onClick={() => void mark(row)}>Mark as read</button>}
      </article>;
    })}</div>
    <button id="notifications-more" ref={more} className={button} aria-disabled={Boolean(busy)}
      hidden={!state.cursor} onClick={()=>void load('more')}>Load older updates</button>
  </section>;
}
function AccountPanels({ active, hasCustomer, replyStore, ...props }) {
  const [draftActive,setDraftActive] = useState(false), [reread,setReread] = useState(0);
  return <><Notifications {...props} active={hasCustomer} draftActive={draftActive} onSameRoute={()=>setReread(n=>n+1)}/>
    <Requests {...props} active={active} replyStore={replyStore} setDraftActive={setDraftActive} reread={reread}/></>;
}
export default function CustomerPanels({ auth, epoch, clearDraft, setUpdatesOpen, setUnreadCount, ...props }) {
  const customer = auth?.customer?.id ?? null;
  // Drafts and their submission guards are memory-only, scoped to this customer.
  const store = useRef(null);
  if (!store.current || (customer != null && customer !== store.current.owner) || (clearDraft && store.current.owner !== null)) {
    store.current = { owner: customer, values: new Map(), pending: new Set(), errors: new Map() };
  }
  const [replyChange, setReplyChange] = useState({ refresh: 0 });
  const onReplySettled = useCallback((source, committed) => {
    // Ignore late completions for a logged-out or different account.
    if (store.current === source) setReplyChange(old => ({ refresh: old.refresh + Number(committed) }));
  }, []);
  useLayoutEffect(() => { setUnreadCount(0); setUpdatesOpen(false); }, [customer, epoch, setUnreadCount, setUpdatesOpen]);
  return <AccountPanels key={`${epoch}:${Boolean(auth?.authenticated)}:${customer}`} {...props}
    active={Boolean(auth?.authenticated && customer != null)} hasCustomer={Boolean(auth?.authenticated && customer != null)}
    replyStore={store.current} onReplySettled={onReplySettled} replyRefresh={replyChange.refresh} setUnreadCount={setUnreadCount}/>;
}
