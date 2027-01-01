import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { submitRefundDecision } from '../core.js';
import { formatDateTime, formatRs, refundReasonLabel, refundStatusLabel } from '../view-models.js';
import { TicketDetail } from './admin-ticket.jsx';

import { Meta } from './admin-meta.jsx';

const emptyPage = {rows:[], busy:false, error:'', more:false};
const message = error => error?.message || 'Something went wrong. Please try again.';

function usePage(current, invalidate) {
  const [page, setPage] = useState(emptyPage);
  const seq = useRef(0);
  async function load(fetchPage, append = false) {
    if (!current()) return false;
    const id = ++seq.current;
    setPage(p => ({...(append ? p : emptyPage), busy:true, error:''}));
    try {
      const rows = await fetchPage();
      if (!current() || seq.current !== id) return false;
      setPage(p => ({rows:append ? [...p.rows, ...rows] : rows, busy:false, more:rows.length === 100, error:''}));
      return true;
    } catch (e) {
      if (current() && seq.current === id && !invalidate(e)) setPage(p => ({...(append ? p : emptyPage), busy:false, error:message(e)}));
      return false;
    }
  }
  return [page, load];
}

function ListRegion({name, page, loading, empty, retry, children, action = ''}) {
  return <><p id={name+'-status'} className="status-line" role="status" aria-live="polite">{action || (page.busy ? loading : '')}</p>
    <div id={name+'-error'} className="feedback feedback--error" role="alert" hidden={!page.error}>
      <p id={name+'-error-message'}>{page.error}</p><button id={name+'-retry'} type="button" className="button button--quiet" onClick={retry}>Try again</button></div>
    <div id={name+'-list'} className="admin-list" aria-busy={page.busy || !!action}>
      {page.rows.length ? children : !page.error && <p className="placeholder">{page.busy ? loading : empty}</p>}</div></>;
}

function Card({id, title, status, statusLabel, children}) {
  return <article className="admin-card" aria-labelledby={id}><div className="admin-card__top">
    <h3 id={id} className="admin-card__title">{title}</h3><span className={'status-badge status-badge--'+status}>{statusLabel}</span></div>{children}</article>;
}

export function StaffWorkspace({api, current, invalidate, Header}) {
  const [refunds, fetchRefunds] = usePage(current, invalidate), [tickets, fetchTickets] = usePage(current, invalidate);
  const [notice, setNotice] = useState({}), [decision, setDecision] = useState(''), deciding = useRef(false);
  const [filter, setFilter] = useState({status:'open', assignment:'all'}), filters = useRef(filter);
  const [selected, select] = useState(null), active = useRef(null), [revision, reload] = useState(0);
  const [forms, setForms] = useState({}), pending = useRef(new Set());
  const restoreTicket = useRef(null), inboxHeading = useRef(null);
  function open(id) { active.current = id; select(id); reload(v => v+1); }
  function closeTicket() { restoreTicket.current = active.current; open(null); }
  useLayoutEffect(() => {
    if (selected !== null || restoreTicket.current == null) return;
    const button = document.getElementById('open-ticket-'+restoreTicket.current);
    restoreTicket.current = null;
    if (button && !button.disabled) button.focus();
    if (!button || document.activeElement !== button) inboxHeading.current?.focus();
  }, [selected]);
  function loadRefunds() { return fetchRefunds(() => api.listPendingRefunds()); }
  function loadTickets(append = false) {
    return fetchTickets(() => api.listInboxTickets({...filters.current, beforeId:append ? tickets.rows.at(-1)?.id : null}), append);
  }
  async function refresh() { return (await Promise.all([loadRefunds(), loadTickets()])).every(Boolean); }
  useEffect(() => { void refresh(); }, []);
  function setOption(k, v) { filters.current = {...filters.current,[k]:v}; setFilter(filters.current); setNotice({}); void loadTickets(); }
  async function decide(id, value) {
    if (!current() || deciding.current) return;
    deciding.current = true; setDecision((value === 'approved' ? 'Approving' : 'Rejecting')+' refund #'+id+'…'); setNotice({});
    try {
      const result = await submitRefundDecision({api, refundId:id, decision:value, refresh});
      if (!current()) return;
      if (result.authError && invalidate(Object.assign(new Error(result.message), {status:result.status}))) return;
      setNotice(result.ok ? {success:result.message, error:result.refreshMessage} : {error:result.message});
    } finally { if (current()) { deciding.current = false; setDecision(''); } }
  }
  // Drafts and in-flight entries are scoped to this authenticated staff mount; never stored in the browser.
  function updateForm(key, patch) { setForms(s => ({...s, [key]:{...s[key], ...patch}})); }
  async function sendBody(id, kind, lastId) {
    const key = kind+'-'+id, draft = forms[key]?.body || '', text = draft.trim();
    if (!text || !current() || pending.current.has(key) || forms[key]?.hold || forms[key]?.review) return;
    pending.current.add(key); updateForm(key, {busy:true, error:''});
    try {
      const result = await (kind === 'reply' ? api.replyTicket(id,text) : api.noteTicket(id,text));
      if (!current()) return;
      if (!result.ok) throw new Error(result.message || 'Could not save.');
      updateForm(key,{body:'', error:''});
      if (active.current === id) { setNotice({success:result.message || (kind === 'reply' ? 'Public reply added.' : 'Private note added.')}); reload(v => v+1); }
      void loadTickets();
    } catch (e) {
      if (current() && !invalidate(e)) {
        const note = e.ambiguous ? 'Delivery could not be confirmed. Reload the thread before sending again.' : message(e);
        updateForm(key,{error:note, hold:e.ambiguous ? {text, lastId} : null});
        if (active.current === id) setNotice({error:note});
      }
    } finally { pending.current.delete(key); if (current()) updateForm(key,{busy:false}); }
  }
  async function verifyBody(id, kind) {
    const key = kind+'-'+id, hold = forms[key]?.hold;
    if (!hold || pending.current.has(key) || !current()) return;
    pending.current.add(key); updateForm(key, {busy:true});
    try {
      const detail = await api.getInboxTicket(id);
      if (!current()) return;
      const ownMatch = detail.thread.some(m => m.id > hold.lastId && m.author_type === 'staff' &&
        m.authored_by_me && m.visibility === (kind === 'reply' ? 'public' : 'private') && m.body === hold.text);
      updateForm(key, {hold:null, review:!ownMatch, ...(ownMatch ? {body:''} : {}), error:ownMatch ?
        'Your message is already in the thread.' : 'Delivery is still unconfirmed. Check the thread before using your draft again.'});
      if (active.current === id) { setNotice({}); reload(v => v+1); }
    } catch (e) {
      if (current() && !invalidate(e)) updateForm(key, {error:'Could not verify delivery. Reload the thread to try again.'});
    } finally { pending.current.delete(key); if (current()) updateForm(key,{busy:false}); }
  }
  const locked = !!decision;
  return <><Header disabled={locked} onRefresh={() => { setNotice({}); void refresh(); }}/>
    <div id="admin-feedback" className="feedback feedback--success" role="status" aria-live="polite" hidden={!notice.success}>{notice.success}</div>
    <div id="admin-error" className="feedback feedback--error" role="alert" hidden={!notice.error}>{notice.error}</div>
    <div id="admin-grid" className="admin-grid">
      <section className="admin-column" aria-labelledby="refunds-title"><div className="admin-column__header"><h2 id="refunds-title">Pending refunds</h2><p className="admin-column__subtitle">Awaiting review</p></div>
        <ListRegion name="refunds" page={refunds} loading="Loading pending refunds…" empty="No pending refunds. Everything is reviewed." retry={loadRefunds} action={decision}>
          {refunds.rows.map(r => <Card key={r.id} id={'refund-'+r.id+'-title'} title={'Refund #'+r.id} status="pending" statusLabel={refundStatusLabel(r.status)}>
            <Meta fields={[['Order','#'+r.order_id],['Amount',formatRs(r.amount)],['Reason',refundReasonLabel(r.reason)],['Requested',formatDateTime(r.created_at)]]}/>
            <div className="admin-card__actions">{[['Approve','approved','primary'],['Reject','rejected','destructive']].map(([label,val,style]) =>
              <button key={val} type="button" className={'button button--'+style} aria-label={label+' refund #'+r.id} disabled={locked || refunds.busy} onClick={() => decide(r.id,val)}>{label}</button>)}</div></Card>)}
        </ListRegion></section>
      <section className="admin-column" aria-labelledby="tickets-title"><div className="admin-column__header"><h2 id="tickets-title" ref={inboxHeading} tabIndex={-1}>Support inbox</h2><p className="admin-column__subtitle">Claim, reply and resolve tickets</p></div>
        <div className="request-filters" aria-label="Ticket inbox filters">
          {Object.entries({status:[['open','Open'],['closed','Resolved'],['all','All statuses']],assignment:[['all','All tickets'],['unassigned','Unassigned'],['mine','Assigned to me']]}).map(([name, options]) =>
            <label key={name} htmlFor={'ticket-filter-'+name}>{name === 'status' ? 'Status' : 'Assignment'}
              <select id={'ticket-filter-'+name} disabled={locked} value={filter[name]} onChange={e => setOption(name,e.target.value)}>
                {options.map(([value,text]) => <option key={value} value={value}>{text}</option>)}</select></label>)}</div>
        <ListRegion name="tickets" page={tickets} loading="Loading support tickets…" empty="No matching tickets." retry={() => loadTickets()}>
          {tickets.rows.map(t => <Card key={t.id} id={'ticket-'+t.id+'-title'} title={'Ticket #'+t.id} status={t.status} statusLabel={t.status === 'closed' ? 'Resolved' : 'Open'}>
            <p className="admin-card__summary">{t.summary}</p><Meta fields={[
              ['Customer','#'+t.customer_id+(t.customer_name ? ' '+t.customer_name : '')],['Order',t.order_id == null ? 'Not linked' : '#'+t.order_id],
              'assigned_at' in t && ['Assigned', !t.assigned_at ? 'Unassigned' : t.assigned_to_me ? 'You' : t.assigned_identity_id ? 'Staff #'+t.assigned_identity_id : 'Another staff member'],
              t.legacy_context && ['Conversation','No linked conversation'],['Opened',formatDateTime(t.created_at)]]}/>
            <button id={'open-ticket-'+t.id} type="button" className="button button--quiet button--compact" disabled={locked} onClick={() => open(t.id)}>Open ticket #{t.id}</button></Card>)}
        </ListRegion>
        <button id="tickets-more" type="button" className="button button--quiet" disabled={locked || tickets.busy} hidden={!tickets.more} onClick={() => loadTickets(true)}>Load more tickets</button>
      </section></div>
    {selected == null ? <section id="ticket-detail" className="ticket-detail" aria-label="Ticket detail" hidden/> :
      <TicketDetail key={selected} id={selected} revision={revision} api={api} current={() => current() && active.current === selected} invalidate={invalidate}
        close={closeTicket} forms={forms} updateForm={updateForm} sendBody={sendBody} verifyBody={verifyBody} notify={setNotice}
        reload={() => { if (active.current === selected) reload(v => v+1); void loadTickets(); }}/>}
  </>;
}
