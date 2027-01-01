import React, { useEffect, useRef, useState } from 'react';
import { formatDateTime, formatRs, orderStatusLabel } from '../view-models.js';
import { Meta } from './admin-meta.jsx';

const quiet = 'button button--quiet button--compact';
const primary = 'button button--primary button--compact';
function Timeline({messages, conversation = false}) {
  return <ol className="request-timeline" aria-label={conversation ? 'Conversation' : 'Ticket thread'}>{messages.map((m,i) =>
    <li key={m.id ?? i}><p className="request-event-status">{conversation ? ({user:'Customer',assistant:'Assistant',tool:'Tool result'}[m.role] || m.role) :
      m.visibility === 'private' ? 'Private note (staff only)' : m.author_type === 'staff' ? 'Support team (public reply)' : 'Customer'}</p>
      <p>{m.body ?? m.content}</p><time dateTime={m.created_at} title="Shown in your local time">{formatDateTime(m.created_at)}</time></li>)}</ol>;
}

function BodyForm({kind,id,form,update,send,verify,lastId}) {
  const reply = kind === 'reply', key = kind+'-'+id, field = 'ticket-'+key;
  return <form noValidate className={'request-reply '+(reply ? 'ticket-public-reply' : 'ticket-private-note')} onSubmit={e => {e.preventDefault(); void send(id,kind,lastId);}}>
    <label htmlFor={field}>{reply ? 'Public reply to customer' : 'Private staff note (never shown to customer)'}</label>
    <textarea id={field} name="body" rows="3" maxLength="4000" disabled={!!form?.busy || !!form?.hold || !!form?.review} value={form?.body || ''}
      placeholder={reply ? 'Write a public reply visible in the customer request…' : 'Write a private note for staff only…'}
      onChange={e => update(key,{body:e.target.value})}/>
    <button className={primary} type="submit" disabled={!!form?.busy || !!form?.hold || !!form?.review}>{reply ? 'Send public reply' : 'Add private note'}</button>
    {form?.hold && <button type="button" className={quiet} disabled={!!form.busy} onClick={() => verify(id,kind)}>Reload thread</button>}
    {form?.review && <button type="button" className={quiet} onClick={() => update(key,{review:false,error:''})}>Reviewed thread: unlock draft</button>}
    <p className="status-line" role="status">{form?.busy ? (form?.hold ? 'Checking…' : 'Sending…') : form?.error}</p></form>;
}

export function TicketDetail({id, revision, api, current, invalidate, close, notify, reload, forms, updateForm, sendBody, verifyBody}) {
  const [detail, setDetail] = useState(null), [loading, setLoading] = useState(true), [error, setError] = useState(''), [retry, setRetry] = useState(0);
  const [staff, setStaff] = useState(''), [assignError, setAssignError] = useState(''), [busy, setBusy] = useState('');
  const [summary, setSummary] = useState(null), [generating, setGenerating] = useState(false);
  const mounted = useRef(false), mutation = useRef(false), summaryLock = useRef(false), heading = useRef(null), focus = useRef(true);
  const live = () => mounted.current && current();
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    let stale = false; setLoading(true); setError('');
    api.getInboxTicket(id).then(d => {
      if (!stale && live()) { setDetail(d); setStaff(String(d.assigned_identity_id ?? '')); }
    }).catch(e => { if (!stale && live() && !invalidate(e)) { setDetail(null); setError(e.message || 'Could not load this ticket.'); } })
      .finally(() => { if (!stale && live()) setLoading(false); });
    return () => { stale = true; };
  }, [id, revision, retry]);
  useEffect(() => { if (!loading && detail && focus.current) { heading.current?.focus(); focus.current = false; } }, [loading, detail]);

  async function act(name, send, fallback) {
    if (mutation.current || !live()) return;
    mutation.current = true; setBusy(name); setAssignError(''); setSummary(null);
    try {
      const result = await send(); if (!live()) return;
      if (result.ok === false) throw new Error(result.message || 'Action failed.');
      notify({success:result.message || fallback}); reload();
    } catch (e) {
      if (live() && !invalidate(e)) { const text = e.message || 'Action failed. Please try again.'; notify({error:text}); if (name === 'assign') setAssignError(text); else reload(); }
    } finally { mutation.current = false; if (live()) setBusy(''); }
  }
  async function summarize() {
    if (summaryLock.current || !live()) return;
    summaryLock.current = true; setGenerating(true); setSummary(null);
    try { const result = await api.summarizeTicket(id); if (live()) { setSummary({label:result.label, text:result.summary}); notify({success:'AI summary generated.'}); } }
    catch (e) { if (live() && !invalidate(e)) { const text = e.message || 'Summary unavailable.'; setSummary({label:'Summary unavailable',text,failed:true}); notify({error:text}); } }
    finally { summaryLock.current = false; if (live()) setGenerating(false); }
  }
  const back = <button type="button" className={quiet} onClick={close}>Back to inbox</button>;
  return <section id="ticket-detail" className="ticket-detail" aria-label="Ticket detail" aria-busy={loading}>
    {error ? <><p className="feedback feedback--error">{error}</p><button type="button" className={quiet} onClick={() => setRetry(v => v+1)}>Try again</button>{back}</> :
    !detail ? <p className="placeholder">Loading ticket…</p> : <>
      <div className="request-card__top"><h2 ref={heading} tabIndex={-1}>Ticket #{detail.id}</h2><span className="status-badge">{detail.status === 'closed' ? 'Resolved' : 'Open'}</span></div>
      <p className="admin-card__summary">{detail.summary}</p>
      <div className="admin-card__actions">
        {detail.assigned_at ? <p className="status-line">{detail.assigned_to_me ? 'Assigned to you' : 'Assigned to '+(detail.assigned_identity_id == null ? 'another staff member' : 'staff #'+detail.assigned_identity_id)}</p> :
          <button type="button" className={primary} disabled={!!busy || loading} onClick={() => act('claim',() => api.claimTicket(id),'Ticket claimed.')}>Claim ticket</button>}
        {detail.status === 'open' ? <button type="button" className={quiet} disabled={!!busy || loading} onClick={() => act('resolve',() => api.resolveTicket(id),'Support request resolved.')}>Resolve ticket</button> :
          <button type="button" className={quiet} disabled={!!busy || loading} onClick={() => act('reopen',() => api.reopenTicket(id),'Support request reopened.')}>Reopen ticket</button>}
        <button type="button" className={quiet} disabled={generating} onClick={summarize}>Generate AI summary</button>{back}</div>
      <Meta fields={[[ 'Customer','#'+detail.customer_id+' '+detail.customer_name ],['Order',detail.order_id == null ? 'Not linked' : '#'+detail.order_id],['Opened',formatDateTime(detail.created_at)]]}/>
      <form noValidate className="request-reply ticket-assign" onSubmit={e => { e.preventDefault(); const n = Number(staff.trim());
        if (!Number.isSafeInteger(n) || n < 1) { setAssignError('Enter a positive staff ID.'); return; }
        void act('assign',() => api.assignTicket(id,n),'Ticket assigned.'); }}>
        <label htmlFor={'ticket-assign-'+id}>Assign to staff ID</label>
        <input id={'ticket-assign-'+id} name="identity_id" type="number" min="1" step="1" inputMode="numeric" disabled={!!busy || loading} value={staff} onChange={e => setStaff(e.target.value)}/>
        <button className={quiet} type="submit" disabled={!!busy || loading}>Assign</button><p className="status-line" role="status">{busy === 'assign' ? 'Assigning…' : assignError}</p></form>
      {(generating || summary) && <section className="feedback" aria-live="polite"><p className="request-event-status">{summary?.label || 'AI-generated summary'}</p>
        <p>{generating ? 'Generating AI summary…' : summary?.text}</p>{summary?.failed && <p className="muted">The inbox is still usable.</p>}</section>}
      <h3>Order context</h3>{detail.order ? <><p>Order #{detail.order.id} · {detail.order.restaurant} · {orderStatusLabel(detail.order.status)} · {formatRs(detail.order.total)}</p>
        <ul>{detail.order.items.map((i,k) => <li key={i.id ?? k}>{i.qty} × {i.name} — {formatRs(i.price)}</li>)}</ul></> :
        <p className="muted">{detail.order_id === null ? 'No order linked to this ticket.' : 'Order context is unavailable for this ticket.'}</p>}
      <h3>Originating conversation</h3>{detail.legacy_context ? <p className="feedback">Legacy ticket: originating conversation context is unavailable.</p> :
        detail.conversation_messages.length ? <Timeline messages={detail.conversation_messages} conversation/> : <p className="muted">No conversation messages recorded.</p>}
      <h3>Staff replies and private notes</h3>{detail.thread.length ? <Timeline messages={detail.thread}/> : <p className="muted">No replies or notes yet.</p>}
      {['reply','note'].map(kind => <BodyForm key={kind} kind={kind} id={id} form={forms[kind+'-'+id]} update={updateForm} send={sendBody} verify={verifyBody} lastId={detail.thread.reduce((max,m) => Math.max(max,m.id),0)}/>)}
    </>}</section>;
}
