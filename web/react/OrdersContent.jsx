import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { accountDisplayName, authErrorCopy, formatDateTime, formatRs, orderStatusLabel, refundReasonLabel } from '../view-models.js';

const reasons = ['missing', 'wrong', 'damaged', 'cold', 'late', 'not_arrived'];
const itemReasons = new Set(['missing', 'wrong', 'damaged']);
const newForm = orderId => ({ orderId, reason: 'wrong', items: [], preview: null, result: null,
  busy: '', uncertain: false, error: '', status: '' });

function OrderCard({ order: o, open }) {
  const delivered = o.status === 'delivered' && o.delivered_at;
  const facts = [['Total', formatRs(o.total)], ['Delivery fee', formatRs(o.delivery_fee)],
    [delivered ? 'Delivered' : 'Estimated arrival', formatDateTime(delivered || o.eta)],
    ['Placed', formatDateTime(o.placed_at)]];
  return <article className="order-card" aria-labelledby={`order-${o.id}-title`}>
    <div className="order-card__top"><h3 className="order-card__title" id={`order-${o.id}-title`}>Order #{o.id}</h3>
      <span className={`status-badge status-badge--${o.status}`}>{orderStatusLabel(o.status)}</span></div>
    <p className="order-card__restaurant">{o.restaurant}</p>
    <dl className="order-meta">{facts.map(([key, value]) => <div key={key} className="order-meta__group">
      <dt>{key}</dt><dd>{value}</dd></div>)}</dl>
    {o.items.length ? <ul className="order-items" aria-label={`Items in order ${o.id}`}>
      {o.items.map(item => <li className="order-item" key={item.id}>
        <span className="order-item__name">{item.qty} × {item.name}</span>
        <span className="order-item__price">{formatRs(item.price * item.qty)}</span></li>)}</ul> :
      <p className="muted">No items listed for this order.</p>}
    <button type="button" className="button button--quiet order-refund" aria-label={`Request a refund for order ${o.id}`}
      onClick={e => open(o.id, e.currentTarget)}>Request a refund</button>
  </article>;
}

function RefundDialog({ form: f, orders, change, close, run, orderError }) {
  const frame = useRef(null), closeButton = useRef(null), focusAction = useRef(null);
  const statusRef = useRef(null), outcomeHeading = useRef(null);
  const root = document.getElementById('refund-dialog-root');
  useLayoutEffect(() => {
    if (!root) return;
    const background = document.getElementById('support-workspace');
    const wasInert = background?.inert;
    root.hidden = false;
    if (background) background.inert = true;
    closeButton.current?.focus();
    return () => { root.hidden = true; if (background) background.inert = wasInert; };
  }, [root]);
  useLayoutEffect(() => {
    // Disabling the submitted button otherwise leaves focus on BODY while a request
    // runs, outside the modal's keyboard handler. The status remains focusable.
    if (f.busy) {
      statusRef.current?.focus();
    } else if (f.preview || f.result || f.error) {
      const action = focusAction.current;
      (action && !action.disabled ? action : outcomeHeading.current || closeButton.current)?.focus();
    }
  }, [f.busy, f.preview, f.result, f.error]);
  if (!root) return null;
  const locked = Boolean(f.busy || f.uncertain);
  const { preview: p, result: r } = f;
  const order = orders.find(o => o.id === f.orderId);
  function handleKey(e) {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
    if (e.key !== 'Tab') return;
    const controls = [...frame.current.querySelectorAll('button:not(:disabled), select:not(:disabled), input:not(:disabled), a[href]')];
    const first = controls[0], last = controls.at(-1), current = document.activeElement;
    if (e.shiftKey && (current === first || !controls.includes(current))) { e.preventDefault(); last?.focus(); }
    else if (!e.shiftKey && (current === last || !controls.includes(current))) { e.preventDefault(); first?.focus(); }
  }
  return createPortal(<section ref={frame} className="refund-dialog" role="dialog" aria-modal="true"
    aria-labelledby="refund-title" aria-describedby="refund-note" onKeyDown={handleKey} tabIndex={-1}>
    <h2 id="refund-title">Request a refund</h2>
    <p id="refund-note" className="muted">Refunds are simulated. Nothing is submitted until you confirm.</p>
    <button className="button button--quiet" ref={closeButton} type="button" onClick={close}>Close</button>
    <form aria-label="Refund selection" onSubmit={e => { e.preventDefault(); run(false); }}>
      <label>Order<select id="refund-order" disabled={locked} value={f.orderId}
        onChange={e => change({ orderId: Number(e.target.value), items: [] })}>
        {orders.map(o => <option key={o.id} value={o.id}>Order #{o.id} · {o.restaurant}</option>)}</select></label>
      <fieldset><legend>What went wrong?</legend>{reasons.map(reason => <label className="refund-choice" key={reason}>
        <input id={`refund-reason-${reason}`} name="refund-reason" type="radio" value={reason}
          checked={f.reason === reason} disabled={locked} onChange={() => change({ reason, items: [] })}/>
        <span>{refundReasonLabel(reason)}</span></label>)}</fieldset>
      {itemReasons.has(f.reason) && <fieldset><legend>Select affected item lines</legend>
        <p className="muted">Each selection includes the full quantity on that line.</p>
        {order?.items.map(item => <label className="refund-choice" key={item.id}>
          <input id={`refund-item-${item.id}`} type="checkbox" checked={f.items.includes(item.id)}
            disabled={locked} onChange={e => change({ items: e.target.checked ?
              [...f.items, item.id] : f.items.filter(id => id !== item.id) })}/>
          <span>{item.qty} × {item.name} · {formatRs(item.price)} each</span></label>)}</fieldset>}
      <button className="button button--quiet" type="submit" disabled={locked || !order} ref={!p && !r ? focusAction : null}>
        {p ? 'Check eligibility again' : 'Check eligibility'}</button>
    </form>
    {p && <section className="refund-preview" aria-label="Server refund preview">
      <h3 ref={outcomeHeading} tabIndex={-1}>{p.outcome === 'eligible' ? (p.refund_status === 'pending' ? 'Pending team review' : 'Eligible for approval')
        : p.outcome === 'handoff' ? 'Human review' : 'Not eligible'}</h3>
      <p>Order #{p.order_id} · {refundReasonLabel(p.reason)}</p>
      {p.amount != null && <p className="refund-amount">{formatRs(p.amount)}</p>}<p>{p.message}</p>
      {p.proposal?.token && !r && <button className="button button--quiet" type="button" ref={focusAction}
        disabled={Boolean(f.busy)} onClick={() => run(true)}>{f.uncertain ? 'Retry confirmation' :
          p.outcome === 'handoff' ? 'Raise ticket for team' : 'Confirm refund request'}</button>}</section>}
    {r && <section className="refund-preview" aria-label="Committed refund outcome">
      <h3 ref={outcomeHeading} tabIndex={-1}>{r.ok ? (r.data.refund_status === 'pending' ? 'Pending review' : 'Refund approved') : 'Sent to our team'}</h3>
      <p>{r.message}</p>
      {['refund', 'ticket'].map(kind => {
        const id = r.data?.[kind + '_id'];
        return Number.isInteger(id) && id > 0 && <a key={kind} ref={focusAction}
          href={`#requests/${kind}/${id}`} onClick={close}>Track {kind} #{id}</a>;
      })}</section>}
    <p ref={statusRef} tabIndex={-1} role="status" aria-live="polite">{r && orderError ? 'Your request was confirmed. Orders could not refresh; use Refresh to try again.' : f.status}</p>
    {f.error && <p role="alert" className="feedback feedback--error">{f.error}</p>}
  </section>, root);
}

function ShowcaseStarter({ api, onExpired, onLoaded }) {
  const [eligible, setEligible] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const scope = useRef(0), pending = useRef(false);
  useLayoutEffect(() => () => { scope.current++; }, []);
  useEffect(() => {
    let current = true;
    api.getShowcase().then(({ eligible }) => { if (current) setEligible(eligible); })
      .catch(e => { if (current && e.status === 401) onExpired.current(); });
    return () => { current = false; };
  }, [api, onExpired]);
  async function load() {
    if (!eligible || pending.current) return;
    pending.current = true;
    const current = scope.current;
    setBusy(true); setError('');
    try {
      await api.loadShowcase();
      if (scope.current === current) { setEligible(false); onLoaded(); }
    } catch (e) {
      if (scope.current !== current) return;
      if (e.status === 401) onExpired.current();
      else if ([404, 403, 409].includes(e.status)) {
        setEligible(false); setError('Sample data is not available for this account. Refresh orders.');
      } else setError('Could not confirm setup. Refresh orders, or retry to safely check the same sample set.');
    } finally {
      if (scope.current === current) { pending.current = false; setBusy(false); }
    }
  }
  return <>{eligible && <div className="order-card"><p className="muted">Try fictional orders, simulated refunds, and support tickets.</p>
    <button type="button" className="button button--quiet" disabled={busy} onClick={load}>
      {busy ? 'Loading samples…' : 'Load sample orders'}</button></div>}
    {error && <p className="feedback feedback--error" role="alert">{error}</p>}</>;
}

function OrdersView({ api, auth, refreshKey, onExpired, closeRef, onClose, refresh, placeholder }) {
  const signedIn = Boolean(auth?.authenticated);
  const [orders, setOrders] = useState([]), [error, setError] = useState(''), [loading, setLoading] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [reload, setReload] = useState(0), [form, setForm] = useState(null), [visible, setVisible] = useState(false);
  const opener = useRef(null), pending = useRef(''), sequence = useRef(0), expiry = useRef(onExpired);
  useLayoutEffect(() => { expiry.current = onExpired; }, [onExpired]);
  useLayoutEffect(() => () => { sequence.current++; pending.current = ''; }, []);
  useEffect(() => {
    if (!signedIn) return;
    let current = true;
    setLoading(true); setError('');
    (async () => {
      try { const fresh = await api.listOrders(); if (current) { setOrders(fresh); setLoaded(true); } }
      catch (e) { if (current) {
        if (e.status === 401) expiry.current();
        else setError(e.status === 403 ? authErrorCopy(e) : (e.message || 'Could not load orders.'));
      } } finally { if (current) setLoading(false); }
    })();
    return () => { current = false; };
  }, [api, signedIn, refreshKey, reload]);
  const patch = values => setForm(old => old && ({ ...old, ...values }));
  function open(orderId, element) {
    opener.current = element;
    if (pending.current !== 'confirm' && !form?.uncertain) {
      sequence.current++; pending.current = ''; setForm(newForm(orderId));
    }
    setVisible(true);
  }
  function close() {
    if (pending.current !== 'confirm' && !form?.uncertain) {
      sequence.current++; pending.current = ''; setForm(null);
    }
    setVisible(false);
    // The portal's layout cleanup releases inert before restoring the caller's focus.
    const target = opener.current;
    requestAnimationFrame(() => (target?.isConnected ? target : document.getElementById('orders-refresh'))?.focus());
  }
  async function run(confirm) {
    if (pending.current || !form || (!confirm && form.uncertain) ||
        (confirm && (!form.preview?.proposal?.token || form.result))) return;
    const current = ++sequence.current;
    const busy = confirm ? 'confirm' : 'preview';
    pending.current = busy;
    patch({ busy, error: '', result: null, ...(confirm ? {} : { preview: null }),
      status: confirm ? 'Confirming your request…' : 'Checking eligibility…' });
    try {
      if (confirm) {
        const response = await api.confirmRefund(form.preview.proposal.token);
        if (current !== sequence.current) return;
        patch({ result: response.result, preview: null, uncertain: false, status: 'Request confirmed.' });
        // A refresh error cannot undo a committed refund or justify another write.
        try { await refresh(); } catch {
          if (current === sequence.current) patch({ status: 'Your request was confirmed. Orders could not refresh; use Refresh to try again.' });
        }
      } else {
        const preview = await api.previewRefund({ order_id: form.orderId, reason: form.reason, item_ids: form.items });
        if (current === sequence.current) patch({ preview, status: 'Eligibility checked. Review the explanation before confirming.' });
      }
    } catch (e) {
      if (current !== sequence.current) return;
      if (e.status === 401) { setVisible(false); setForm(null); expiry.current(); return; }
      const uncertain = confirm && (e.ambiguous || !e.status || e.status >= 500);
      const stale = [404, 409, 410].includes(e.status);
      patch({ ...(stale ? { preview: null } : {}), uncertain: Boolean(uncertain || (!stale && form.uncertain)), status: '',
        error: uncertain ? 'We could not confirm the outcome. Retry confirmation to check the same request safely.'
          : stale ? 'This preview is no longer available. Check eligibility again.'
            : e.status === 403 ? authErrorCopy(e) : e.message || 'Could not complete the request. Please try again.' });
    } finally {
      if (current === sequence.current) { pending.current = ''; patch({ busy: '' }); }
    }
  }
  const retry = () => setReload(n => n + 1);
  return <aside className="orders-sidebar" aria-labelledby="orders-title">
    <div className="orders-sidebar__header"><div><h2 id="orders-title">Your orders</h2>
      <p id="orders-subtitle" className="orders-sidebar__subtitle">{signedIn ? auth.local_demo ?
        'Demo customer account' : accountDisplayName(auth) : 'Sign in required'}</p></div>
      <div className="orders-sidebar__actions"><button className="button button--quiet" id="orders-refresh" type="button"
        disabled={!signedIn || loading} onClick={retry}>Refresh</button>
        <button ref={closeRef} className="orders-close" id="orders-close" type="button" aria-label="Close orders" onClick={onClose}>
          <svg aria-hidden="true" viewBox="0 0 20 20" width="18" height="18" fill="none"
            stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"><path d="m5 5 10 10M15 5 5 15"/></svg></button></div></div>
    <p className="status-line" id="orders-status" role="status" aria-live="polite">{loading ?
      (orders.length ? 'Refreshing orders…' : 'Loading orders…') : reload && !error ? 'Orders updated.' : ''}</p>
    <div className="feedback feedback--error" id="orders-error" role="alert" hidden={!error}>
      <p id="orders-error-message">{error}</p><button className="button button--quiet" id="orders-retry" type="button" onClick={retry}>Try again</button></div>
    <div className="orders-list" id="orders-list" aria-busy={loading}>{orders.length ? orders.map(o =>
      <OrderCard key={o.id} order={o} open={open}/>) : !error && <p className="placeholder">{!signedIn ?
        (placeholder || 'Sign in to see your orders.') : loading ? 'Loading orders…' :
          'No orders on this account yet. You can still ask about QuickBite policies.'}</p>}
      {signedIn && loaded && !orders.length && !loading && !error &&
        <ShowcaseStarter api={api} onExpired={expiry} onLoaded={refresh}/>}</div>
    {visible && form && <RefundDialog form={form} orders={orders} orderError={error} close={close} run={run}
      change={v => { if (!pending.current && !form.uncertain) patch({ ...v, preview: null, result: null, error: '', status: '' }); }}/>}
  </aside>;
}

export default function OrdersContent(props) {
  // Auth changes discard private order rows, proposal tokens, and all pending UI callbacks.
  return <OrdersView key={`${props.epoch}:${props.auth?.customer?.id ?? 'anonymous'}`} {...props}/>;
}
