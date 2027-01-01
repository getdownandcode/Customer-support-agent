import { ApiError } from '../../api.js';
import { createEl, replaceChildren } from '../../dom.js';
import { formatDateTime, formatRs, orderStatusLabel } from '../../view-models.js';

const statusLabel = (status) => (status === 'closed' ? 'Resolved' : 'Open');

function errorMessage(error, fallback) {
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

export function createInboxUi(
  doc,
  { api, onSessionExpired = () => {}, onSuccess = () => {}, onError = () => {}, onReload = () => {} }
) {
  const root = doc.getElementById('ticket-detail');
  const node = (tag, text, attrs = {}, className = '') =>
    createEl(doc, tag, { text, attrs, className });
  let active = false;
  let current = null;
  let epoch = 0;
  let summaryBusy = false;
  let summaryText = '';
  let summaryLabel = '';
  const drafts = new Map();
  const pendingForms = new Map();

  function time(value) {
    return node('time', formatDateTime(value), {
      datetime: value,
      title: 'Shown in your local time',
    });
  }

  function messageList(messages, { conversation = false } = {}) {
    const list = node('ol', null, { 'aria-label': conversation ? 'Conversation' : 'Ticket thread' },
      'request-timeline');
    for (const message of messages) {
      const entry = node('li');
      let label;
      if (conversation) {
        label = message.role === 'user' ? 'Customer'
          : message.role === 'assistant' ? 'Assistant'
            : message.role === 'tool' ? 'Tool result' : message.role;
      } else if (message.visibility === 'private') {
        label = 'Private note (staff only)';
      } else {
        label = message.author_type === 'staff' ? 'Support team (public reply)' : 'Customer';
      }
      entry.appendChild(node('p', label, {}, 'request-event-status'));
      entry.appendChild(node('p', message.body ?? message.content));
      entry.appendChild(time(message.created_at));
      list.appendChild(entry);
    }
    return list;
  }

  function actionButton(label, handler, className = 'button button--quiet button--compact') {
    const button = node('button', label, { type: 'button' }, className);
    button.addEventListener('click', () => { void handler(button); });
    return button;
  }

  async function runAction(button, action, success, { reload = true } = {}) {
    const actionEpoch = epoch;
    button.disabled = true;
    try {
      const result = await action();
      if (!active || actionEpoch !== epoch) return;
      if (result && result.ok === false) {
        onError(result.message || 'Action failed.');
      } else {
        onSuccess(typeof success === 'function' ? success(result) : success);
      }
      if (reload && current) await open(current.id, { focus: false });
      onReload();
    } catch (error) {
      if (!active || actionEpoch !== epoch) return;
      if (error instanceof ApiError && error.status === 401) {
        onSessionExpired();
        return;
      }
      onError(errorMessage(error, 'Action failed. Please try again.'));
      if (reload && current) await open(current.id, { focus: false });
      onReload();
    } finally {
      button.disabled = false;
    }
  }

  function replyForm({ title, fieldId, ticketId, placeholder, submitLabel, onSubmit, className = '' }) {
    const form = node('form', null, { novalidate: true },
      `request-reply ${className}`.trim());
    const label = node('label', title);
    label.setAttribute('for', fieldId);
    const input = node('textarea', null, {
      id: fieldId,
      name: 'body',
      rows: '3',
      maxlength: '4000',
      placeholder,
    });
    const button = node('button', submitLabel, { type: 'submit' },
      'button button--primary button--compact');
    const status = node('p', null, { role: 'status' }, 'status-line');
    form.appendChild(label);
    form.appendChild(input);
    form.appendChild(button);
    form.appendChild(status);
    input.value = drafts.get(fieldId) || '';
    input.addEventListener('input', () => drafts.set(fieldId, input.value));
    button.disabled = pendingForms.has(fieldId);
    input.disabled = button.disabled;
    if (button.disabled) status.textContent = 'Sending…';
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const body = String(input.value || '').trim();
      if (!body || pendingForms.has(fieldId)) return;
      const formEpoch = epoch;
      const submittedText = input.value;
      drafts.set(fieldId, submittedText);
      const submission = {};
      pendingForms.set(fieldId, submission);
      button.disabled = true;
      input.disabled = true;
      status.textContent = 'Sending…';
      try {
        await onSubmit(body);
        if (pendingForms.get(fieldId) === submission && drafts.get(fieldId) === submittedText) {
          drafts.delete(fieldId);
          input.value = '';
        }
        if (!active || formEpoch !== epoch) return;
        status.textContent = '';
      } catch (error) {
        if (!active || formEpoch !== epoch) return;
        if (error instanceof ApiError && error.status === 401) {
          onSessionExpired();
          return;
        }
        status.textContent = errorMessage(error, 'Could not save. Please try again.');
        onError(status.textContent);
      } finally {
        if (pendingForms.get(fieldId) === submission) {
          pendingForms.delete(fieldId);
          if (active && current?.id === ticketId && current.detail) render(current.detail);
        }
      }
    });
    return form;
  }

  function render(detail, { focus = false } = {}) {
    const fragment = [];
    const header = node('div', null, {}, 'request-card__top');
    const heading = node('h2', `Ticket #${detail.id}`, { tabindex: '-1' });
    header.appendChild(heading);
    header.appendChild(node('span', statusLabel(detail.status), {}, 'status-badge'));
    fragment.push(header);
    fragment.push(node('p', detail.summary, {}, 'admin-card__summary'));

    const controls = node('div', null, {}, 'admin-card__actions');
    if (!detail.assigned_at) {
      controls.appendChild(actionButton('Claim ticket', async (button) => {
        await runAction(button, () => api.claimTicket(detail.id), 'Ticket claimed.');
      }, 'button button--primary button--compact'));
    } else if (detail.assigned_to_me) {
      controls.appendChild(node('p', 'Assigned to you', {}, 'status-line'));
    } else {
      const who = detail.assigned_identity_id === null ? 'another staff member' :
        `staff #${detail.assigned_identity_id}`;
      controls.appendChild(node('p', `Assigned to ${who}`, {}, 'status-line'));
    }
    if (detail.status === 'open') {
      controls.appendChild(actionButton('Resolve ticket', async (button) => {
        await runAction(button, () => api.resolveTicket(detail.id), 'Support request resolved.');
      }));
    } else {
      controls.appendChild(actionButton('Reopen ticket', async (button) => {
        await runAction(button, () => api.reopenTicket(detail.id), 'Support request reopened.');
      }));
    }
    const renderEpoch = epoch;
    const summaryButton = actionButton('Generate AI summary', async () => {
      if (summaryBusy) return;
      summaryBusy = true;
      summaryText = '';
      summaryLabel = '';
      if (epoch === renderEpoch && current?.detail) render(current.detail);
      try {
        const result = await api.summarizeTicket(detail.id);
        if (!active || epoch !== renderEpoch || current?.id !== detail.id) return;
        summaryText = result.summary;
        summaryLabel = result.label;
        onSuccess('AI summary generated.');
      } catch (error) {
        if (!active || epoch !== renderEpoch || current?.id !== detail.id) return;
        if (error instanceof ApiError && error.status === 401) {
          onSessionExpired();
          return;
        }
        summaryText = errorMessage(error, 'Summary unavailable. The inbox is still usable.');
        summaryLabel = 'Summary unavailable';
        onError(summaryText);
      } finally {
        if (active && epoch === renderEpoch && current?.detail) {
          summaryBusy = false;
          render(current.detail);
        }
      }
    });
    summaryButton.disabled = summaryBusy;
    controls.appendChild(summaryButton);
    controls.appendChild(actionButton('Back to inbox', async () => { close(); }));
    fragment.push(controls);

    const meta = node('dl', null, {}, 'admin-meta');
    const addMeta = (label, value) => {
      const group = node('div', null, {}, 'admin-meta__group');
      group.appendChild(node('dt', label));
      group.appendChild(node('dd', value));
      meta.appendChild(group);
    };
    addMeta('Customer', `#${detail.customer_id} ${detail.customer_name}`);
    addMeta('Order', detail.order_id === null ? 'Not linked' : `#${detail.order_id}`);
    addMeta('Opened', formatDateTime(detail.created_at));
    fragment.push(meta);

    const assignForm = node('form', null, { novalidate: true }, 'request-reply ticket-assign');
    const assignLabel = node('label', 'Assign to staff ID');
    assignLabel.setAttribute('for', `ticket-assign-${detail.id}`);
    const assignInput = node('input', null, {
      id: `ticket-assign-${detail.id}`,
      name: 'identity_id',
      type: 'number',
      min: '1',
      step: '1',
      inputmode: 'numeric',
      value: detail.assigned_identity_id === null ? '' : String(detail.assigned_identity_id),
    });
    const assignButton = node('button', 'Assign', { type: 'submit' },
      'button button--quiet button--compact');
    const assignStatus = node('p', null, { role: 'status' }, 'status-line');
    assignForm.appendChild(assignLabel);
    assignForm.appendChild(assignInput);
    assignForm.appendChild(assignButton);
    assignForm.appendChild(assignStatus);
    assignForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      const staffId = Number(String(assignInput.value || '').trim());
      if (!Number.isSafeInteger(staffId) || staffId < 1) {
        assignStatus.textContent = 'Enter a positive staff ID.';
        return;
      }
      const assignEpoch = epoch;
      assignButton.disabled = true;
      assignStatus.textContent = 'Assigning…';
      try {
        const result = await api.assignTicket(detail.id, staffId);
        if (!active || assignEpoch !== epoch) return;
        if (result && result.ok === false) {
          assignStatus.textContent = result.message || 'Could not assign ticket.';
        } else {
          onSuccess(result?.message || 'Ticket assigned.');
          onReload();
          if (current?.id === detail.id) await open(detail.id, { focus: false });
        }
      } catch (error) {
        if (!active || assignEpoch !== epoch) return;
        if (error instanceof ApiError && error.status === 401) {
          onSessionExpired();
          return;
        }
        assignStatus.textContent = errorMessage(error, 'Could not assign ticket.');
        onError(assignStatus.textContent);
      } finally {
        assignButton.disabled = false;
      }
    });
    fragment.push(assignForm);

    if (summaryBusy || summaryText) {
      const box = node('section', null, { 'aria-live': 'polite' }, 'feedback');
      box.appendChild(node('p', summaryLabel || 'AI-generated summary', {}, 'request-event-status'));
      box.appendChild(node('p', summaryBusy ? 'Generating AI summary…' : summaryText));
      if (!summaryBusy && summaryText && summaryLabel === 'Summary unavailable') {
        box.appendChild(node('p', 'The inbox is still usable.', {}, 'muted'));
      }
      fragment.push(box);
    }

    fragment.push(node('h3', 'Order context'));
    if (detail.order) {
      const order = detail.order;
      fragment.push(node('p',
        `Order #${order.id} · ${order.restaurant} · ${orderStatusLabel(order.status)} · ${formatRs(order.total)}`));
      const items = node('ul');
      for (const item of order.items) {
        items.appendChild(node('li', `${item.qty} × ${item.name} — ${formatRs(item.price)}`));
      }
      fragment.push(items);
    } else {
      fragment.push(node('p', detail.order_id === null ?
        'No order linked to this ticket.' : 'Order context is unavailable for this ticket.', {}, 'muted'));
    }

    fragment.push(node('h3', 'Originating conversation'));
    if (detail.legacy_context) {
      fragment.push(node('p',
        'Legacy ticket: originating conversation context is unavailable.', {}, 'feedback'));
    } else if (detail.conversation_messages.length) {
      fragment.push(messageList(detail.conversation_messages, { conversation: true }));
    } else {
      fragment.push(node('p', 'No conversation messages recorded.', {}, 'muted'));
    }

    fragment.push(node('h3', 'Staff replies and private notes'));
    if (detail.thread.length) {
      fragment.push(messageList(detail.thread));
    } else {
      fragment.push(node('p', 'No replies or notes yet.', {}, 'muted'));
    }

    fragment.push(replyForm({
      title: 'Public reply to customer',
      fieldId: `ticket-reply-${detail.id}`,
      ticketId: detail.id,
      placeholder: 'Write a public reply visible in the customer request…',
      submitLabel: 'Send public reply',
      className: 'ticket-public-reply',
      onSubmit: async (body) => {
        const requestEpoch = epoch;
        const result = await api.replyTicket(detail.id, body);
        if (result && result.ok === false) throw new Error(result.message || 'Could not save reply.');
        if (!active || requestEpoch !== epoch) return;
        onSuccess(result?.message || 'Public reply added.');
        await open(detail.id, { focus: false });
        onReload();
      },
    }));
    fragment.push(replyForm({
      title: 'Private staff note (never shown to customer)',
      fieldId: `ticket-note-${detail.id}`,
      ticketId: detail.id,
      placeholder: 'Write a private note for staff only…',
      submitLabel: 'Add private note',
      className: 'ticket-private-note',
      onSubmit: async (body) => {
        const requestEpoch = epoch;
        const result = await api.noteTicket(detail.id, body);
        if (result && result.ok === false) throw new Error(result.message || 'Could not save note.');
        if (!active || requestEpoch !== epoch) return;
        onSuccess(result?.message || 'Private note added.');
        await open(detail.id, { focus: false });
        onReload();
      },
    }));
    replaceChildren(doc, root, fragment);
    if (focus) heading.focus();
  }

  function close() {
    epoch += 1;
    current = null;
    summaryBusy = false;
    summaryText = '';
    summaryLabel = '';
    root.hidden = true;
    root.setAttribute('aria-busy', 'false');
    replaceChildren(doc, root, []);
  }

  async function open(ticketId, { focus = true } = {}) {
    active = true;
    current = { id: ticketId, detail: null };
    summaryBusy = false;
    summaryText = '';
    summaryLabel = '';
    const requestEpoch = ++epoch;
    root.hidden = false;
    root.setAttribute('aria-busy', 'true');
    replaceChildren(doc, root, [node('p', 'Loading ticket…', {}, 'placeholder')]);
    try {
      const detail = await api.getInboxTicket(ticketId);
      if (!active || requestEpoch !== epoch) return;
      current = { id: ticketId, detail };
      render(detail, { focus });
    } catch (error) {
      if (!active || requestEpoch !== epoch) return;
      if (error instanceof ApiError && error.status === 401) {
        onSessionExpired();
        return;
      }
      replaceChildren(doc, root, [
        node('p', errorMessage(error, 'Could not load this ticket.'), {}, 'feedback feedback--error'),
        actionButton('Try again', async () => { await open(ticketId, { focus }); }),
        actionButton('Back to inbox', async () => { close(); }),
      ]);
    } finally {
      if (active && requestEpoch === epoch) root.setAttribute('aria-busy', 'false');
    }
  }

  return {
    open,
    close,
    clear() {
      active = false;
      drafts.clear();
      pendingForms.clear();
      close();
    },
  };
}
