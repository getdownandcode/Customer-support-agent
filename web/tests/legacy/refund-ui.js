import { ApiError } from '../../api.js';
import { requestHref } from './requests-ui.js';
import { createSingleFlight } from '../../core.js';
import { createEl, replaceChildren } from '../../dom.js';
import { authErrorCopy, formatRs, refundReasonLabel } from '../../view-models.js';

const REASONS = ['missing', 'wrong', 'damaged', 'cold', 'late', 'not_arrived'];
const ITEM_REASONS = new Set(['missing', 'wrong', 'damaged']);

export function createRefundUi(doc, { api, getOrders, onCommitted, onSessionExpired }) {
  const root = doc.getElementById('refund-dialog-root');
  const background = doc.getElementById('support-workspace');
  const gate = createSingleFlight();
  let epoch = 0;
  let orderId = null;
  let reason = 'wrong';
  let itemIds = new Set();
  let preview = null;
  let result = null;
  let error = '';
  let status = '';
  let busy = false;
  let confirming = false;
  let uncertain = false;
  let returnFocus = null;
  let focusable = [];

  const token = () => preview?.proposal?.token;
  const node = (tag, text, attrs = {}, className = '') =>
    createEl(doc, tag, { text, attrs, className });

  function setBackground(blocked) {
    if (!background) return;
    background.inert = blocked;
    if (blocked) background.setAttribute('inert', '');
    else background.removeAttribute('inert');
  }

  function reset() {
    epoch += 1;
    preview = null;
    result = null;
    error = '';
    status = '';
    uncertain = false;
    busy = false;
    confirming = false;
    itemIds = new Set();
  }

  function close() {
    // Keep uncertain/in-flight confirmation in memory so reopening can retry the same token.
    if (!confirming && !uncertain) reset();
    root.hidden = true;
    setBackground(false);
    if (returnFocus?.isConnected !== false) returnFocus?.focus();
    else doc.getElementById('orders-refresh')?.focus();
  }

  function invalidate(focusId) {
    epoch += 1;
    preview = null;
    result = null;
    error = '';
    status = '';
    render(focusId);
  }

  function field(tag, text, attrs, disabled = busy || uncertain) {
    const control = node(tag, text, attrs);
    control.disabled = disabled;
    focusable.push(control);
    return control;
  }

  function button(text, action, disabled = false) {
    const control = field('button', text, { type: 'button' }, disabled);
    control.className = 'button button--quiet';
    control.addEventListener('click', action);
    return control;
  }

  function render(focusId) {
    focusable = [];
    const dialog = node('section', null, {
      role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'refund-title',
      'aria-describedby': 'refund-note', tabindex: '-1',
    }, 'refund-dialog');
    dialog.appendChild(node('h2', 'Request a refund', { id: 'refund-title' }));
    dialog.appendChild(node('p', 'Refunds are simulated. Nothing is submitted until you confirm.',
      { id: 'refund-note' }, 'muted'));
    dialog.appendChild(button('Close', close));
    const form = node('form', null, { 'aria-label': 'Refund selection' });
    form.addEventListener('submit', (event) => { event.preventDefault(); void check(); });
    const orderLabel = node('label', 'Order');
    const select = field('select', null, { id: 'refund-order' });
    for (const order of getOrders()) {
      const option = node('option', `Order #${order.id} · ${order.restaurant}`, { value: order.id });
      option.selected = order.id === orderId;
      select.appendChild(option);
    }
    select.value = String(orderId);
    select.addEventListener('change', () => {
      if (busy || uncertain) return;
      orderId = Number(select.value);
      itemIds = new Set();
      invalidate('refund-order');
    });
    orderLabel.appendChild(select);
    form.appendChild(orderLabel);
    const issues = node('fieldset');
    issues.appendChild(node('legend', 'What went wrong?'));
    for (const value of REASONS) {
      const label = node('label', null, {}, 'refund-choice');
      const radio = field('input', null, { type: 'radio', name: 'refund-reason',
        value, id: `refund-reason-${value}` });
      radio.checked = reason === value;
      radio.addEventListener('change', () => {
        if (busy || uncertain) return;
        reason = value;
        itemIds = new Set();
        invalidate(`refund-reason-${value}`);
      });
      label.appendChild(radio);
      label.appendChild(node('span', refundReasonLabel(value)));
      issues.appendChild(label);
    }
    form.appendChild(issues);
    const order = getOrders().find((candidate) => candidate.id === orderId);
    if (ITEM_REASONS.has(reason)) {
      const items = node('fieldset');
      items.appendChild(node('legend', 'Select affected item lines'));
      items.appendChild(node('p', 'Each selection includes the full quantity on that line.', {}, 'muted'));
      for (const item of order?.items || []) {
        const label = node('label', null, {}, 'refund-choice');
        const checkbox = field('input', null, { type: 'checkbox', id: `refund-item-${item.id}` });
        checkbox.checked = itemIds.has(item.id);
        checkbox.addEventListener('change', () => {
          if (busy || uncertain) return;
          if (checkbox.checked) itemIds.add(item.id);
          else itemIds.delete(item.id);
          invalidate(`refund-item-${item.id}`);
        });
        label.appendChild(checkbox);
        label.appendChild(node('span', `${item.qty} × ${item.name} · ${formatRs(item.price)} each`));
        items.appendChild(label);
      }
      form.appendChild(items);
    }
    form.appendChild(button(preview ? 'Check eligibility again' : 'Check eligibility', check,
      busy || uncertain || !order));
    dialog.appendChild(form);
    if (preview) {
      const panel = node('section', null, { 'aria-label': 'Server refund preview' }, 'refund-preview');
      const title = preview.outcome === 'eligible' ?
        (preview.refund_status === 'pending' ? 'Pending team review' : 'Eligible for approval') :
        preview.outcome === 'handoff' ? 'Human review' : 'Not eligible';
      panel.appendChild(node('h3', title));
      panel.appendChild(node('p', `Order #${preview.order_id} · ${refundReasonLabel(preview.reason)}`));
      if (preview.amount !== null) panel.appendChild(node('p', formatRs(preview.amount), {}, 'refund-amount'));
      panel.appendChild(node('p', preview.message));
      if (token() && !result) {
        panel.appendChild(button(uncertain ? 'Retry confirmation' :
          preview.outcome === 'handoff' ? 'Raise ticket for team' : 'Confirm refund request', confirm, busy));
      }
      dialog.appendChild(panel);
    }
    if (result) {
      for (const [kind, id] of [['refund', result.data?.refund_id], ['ticket', result.data?.ticket_id]]) {
        if (!Number.isInteger(id) || id < 1) continue;
        const link = node('a', `Track ${kind} #${id}`, { href: requestHref(kind, id) });
        link.addEventListener('click', close);
        focusable.push(link);
        dialog.appendChild(link);
      }
      const outcome = node('section', null, { 'aria-label': 'Committed refund outcome' }, 'refund-preview');
      outcome.appendChild(node('h3', result.ok ?
        (result.data.refund_status === 'pending' ? 'Pending review' : 'Refund approved') : 'Sent to our team'));
      outcome.appendChild(node('p', result.message));
      if (result.data.refund_id) outcome.appendChild(node('p', `Refund #${result.data.refund_id}`));
      if (result.data.ticket_id) outcome.appendChild(node('p', `Ticket #${result.data.ticket_id}`));
      dialog.appendChild(outcome);
    }
    dialog.appendChild(node('p', status, { role: 'status', 'aria-live': 'polite' }));
    if (error) dialog.appendChild(node('p', error, { role: 'alert' }, 'feedback feedback--error'));
    replaceChildren(doc, root, [dialog]);
    if (focusId) focusable.find((control) => control.getAttribute('id') === focusId)?.focus();
    else if (!root.hidden) focusable[0]?.focus();
  }

  function handleError(caught, isConfirm) {
    if (caught instanceof ApiError && caught.status === 401) {
      onSessionExpired();
      return;
    }
    if (isConfirm && (caught.ambiguous || caught.status >= 500 || !caught.status)) {
      uncertain = true;
      error = 'We could not confirm the outcome. Retry confirmation to check the same request safely.';
    } else if ([404, 409, 410].includes(caught.status)) {
      preview = null;
      uncertain = false;
      error = 'This preview is no longer available. Check eligibility again.';
    } else {
      error = caught.status === 403 ? authErrorCopy(caught) :
        (caught.message || 'Could not complete the request. Please try again.');
    }
  }

  async function check() {
    if (uncertain || busy) return;
    result = null;
    await gate.run(async () => {
      const current = epoch;
      busy = true;
      preview = null;
      error = '';
      status = 'Checking eligibility…';
      render();
      try {
        const response = await api.previewRefund({ order_id: orderId, reason, item_ids: [...itemIds] });
        if (current !== epoch) return;
        preview = response;
        status = 'Eligibility checked. Review the explanation before confirming.';
      } catch (caught) {
        if (current !== epoch) return;
        status = '';
        handleError(caught, false);
      } finally {
        if (current === epoch) { busy = false; render(); focusAction(); }
      }
    });
  }

  async function confirm() {
    if (!token() || busy || result) return;
    await gate.run(async () => {
      const current = epoch;
      const proposalToken = token();
      busy = true;
      confirming = true;
      error = '';
      status = 'Confirming your request…';
      render();
      try {
        const response = await api.confirmRefund(proposalToken);
        if (current !== epoch) return;
        result = response.result;
        uncertain = false;
        preview = null;
        status = 'Request confirmed. Refreshing orders…';
        render();
        let refreshed = false;
        try { refreshed = await onCommitted() === true; } catch { /* Keep committed result visible. */ }
        if (current !== epoch) return;
        status = refreshed ? 'Orders refreshed.' :
          'Your request was confirmed. Orders could not refresh; use Refresh to try again.';
      } catch (caught) {
        if (current !== epoch) return;
        status = '';
        handleError(caught, true);
      } finally {
        if (current === epoch) {
          busy = false;
          confirming = false;
          render();
          focusAction();
        }
      }
    });
  }

  function focusAction() {
    if (!root.hidden) focusable.filter((control) => !control.disabled).at(-1)?.focus();
  }

  root.addEventListener('keydown', (event) => {
    if (root.hidden) return;
    if (event.key === 'Escape') { event.preventDefault(); close(); }
    if (event.key === 'Tab') {
      const controls = focusable.filter((control) => !control.disabled);
      const first = controls[0];
      const last = controls.at(-1);
      if (event.shiftKey && (doc.activeElement === first || !controls.includes(doc.activeElement))) {
        event.preventDefault(); last?.focus();
      } else if (!event.shiftKey && (doc.activeElement === last || !controls.includes(doc.activeElement))) {
        event.preventDefault(); first?.focus();
      }
    }
  });

  return {
    open(id, trigger) {
      if (!confirming && !uncertain) { reset(); orderId = id; reason = 'wrong'; }
      returnFocus = trigger;
      render();
      root.hidden = false;
      setBackground(true);
      focusable[0]?.focus();
    },
    clear() {
      reset();
      root.hidden = true;
      setBackground(false);
      replaceChildren(doc, root, []);
      returnFocus = null;
    },
  };
}
