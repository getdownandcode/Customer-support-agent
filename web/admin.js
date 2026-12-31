import { createApi } from './api.js';
import { createSingleFlight, submitRefundDecision } from './core.js';
import { createEl, replaceChildren } from './dom.js';
import {
  formatDateTime,
  formatRs,
  refundReasonLabel,
  refundStatusLabel,
} from './view-models.js';

const api = createApi((...args) => window.fetch(...args));
const decisionGate = createSingleFlight();

const refundsList = document.getElementById('refunds-list');
const refundsStatus = document.getElementById('refunds-status');
const refundsError = document.getElementById('refunds-error');
const refundsErrorMessage = document.getElementById('refunds-error-message');
const refundsRetry = document.getElementById('refunds-retry');

const ticketsList = document.getElementById('tickets-list');
const ticketsStatus = document.getElementById('tickets-status');
const ticketsError = document.getElementById('tickets-error');
const ticketsErrorMessage = document.getElementById('tickets-error-message');
const ticketsRetry = document.getElementById('tickets-retry');

const refreshLists = document.getElementById('refresh-lists');
const feedback = document.getElementById('admin-feedback');
const adminError = document.getElementById('admin-error');

let refunds = [];
let tickets = [];
let refundsRequest = 0;
let ticketsRequest = 0;
let decisionBusy = false;
let refundsLoading = false;

function errorText(error) {
  if (error instanceof Error && error.message) return error.message;
  return 'Something went wrong. Please try again.';
}

function showSuccess(message) {
  adminError.hidden = true;
  adminError.textContent = '';
  feedback.textContent = message;
  feedback.hidden = false;
}

function showAdminError(message) {
  feedback.hidden = true;
  feedback.textContent = '';
  adminError.textContent = message;
  adminError.hidden = false;
}

function clearFeedback() {
  feedback.hidden = true;
  feedback.textContent = '';
  adminError.hidden = true;
  adminError.textContent = '';
}

function updateControls() {
  const locked = decisionBusy || refundsLoading;
  for (const button of refundsList.querySelectorAll('button')) {
    button.disabled = locked;
  }
  refreshLists.disabled = decisionBusy;
}

async function decide(refundId, decision) {
  if (decisionBusy) return;
  decisionBusy = true;
  clearFeedback();
  updateControls();
  refundsList.setAttribute('aria-busy', 'true');

  const outcome = await decisionGate.run(async () => {
    const verb = decision === 'approved' ? 'Approving' : 'Rejecting';
    refundsStatus.textContent = `${verb} refund #${refundId}…`;
    return submitRefundDecision({
      api,
      refundId,
      decision,
      refresh: refreshAdminLists,
    });
  });

  decisionBusy = false;
  refundsList.setAttribute('aria-busy', 'false');
  updateControls();
  if (!outcome.ran) return;
  refundsStatus.textContent = '';
  if (outcome.error) {
    showAdminError(errorText(outcome.error));
    return;
  }
  if (outcome.value.ok) {
    showSuccess(outcome.value.message);
  } else {
    showAdminError(outcome.value.message);
  }
}

function renderRefund(refund) {
  const card = createEl(document, 'article', {
    className: 'admin-card',
    attrs: { 'aria-labelledby': `refund-${refund.id}-title` },
  });
  const top = createEl(document, 'div', { className: 'admin-card__top' });
  top.appendChild(
    createEl(document, 'h3', {
      className: 'admin-card__title',
      text: `Refund #${refund.id}`,
      attrs: { id: `refund-${refund.id}-title` },
    })
  );
  top.appendChild(
    createEl(document, 'span', {
      className: 'status-badge status-badge--pending',
      text: refundStatusLabel(refund.status),
    })
  );
  card.appendChild(top);

  const meta = createEl(document, 'dl', { className: 'admin-meta' });
  const addMeta = (label, value) => {
    const group = createEl(document, 'div', { className: 'admin-meta__group' });
    group.appendChild(createEl(document, 'dt', { text: label }));
    group.appendChild(createEl(document, 'dd', { text: value }));
    meta.appendChild(group);
  };
  addMeta('Order', `#${refund.order_id}`);
  addMeta('Amount', formatRs(refund.amount));
  addMeta('Reason', refundReasonLabel(refund.reason));
  addMeta('Requested', formatDateTime(refund.created_at));
  card.appendChild(meta);

  const actions = createEl(document, 'div', { className: 'admin-card__actions' });
  const approve = createEl(document, 'button', {
    className: 'button button--primary',
    text: 'Approve',
    attrs: { type: 'button', 'aria-label': `Approve refund #${refund.id}` },
  });
  const reject = createEl(document, 'button', {
    className: 'button button--danger',
    text: 'Reject',
    attrs: { type: 'button', 'aria-label': `Reject refund #${refund.id}` },
  });
  approve.addEventListener('click', () => {
    void decide(refund.id, 'approved');
  });
  reject.addEventListener('click', () => {
    void decide(refund.id, 'rejected');
  });
  actions.appendChild(approve);
  actions.appendChild(reject);
  card.appendChild(actions);
  return card;
}

function renderRefunds() {
  if (refunds.length === 0) {
    replaceChildren(document, refundsList, [
      createEl(document, 'p', {
        className: 'placeholder',
        text: 'No pending refunds. Everything is reviewed.',
      }),
    ]);
  } else {
    replaceChildren(document, refundsList, refunds.map(renderRefund));
  }
  updateControls();
}

async function loadRefunds() {
  const requestId = ++refundsRequest;
  refundsLoading = true;
  refundsError.hidden = true;
  refundsStatus.textContent = 'Loading pending refunds…';
  refundsList.setAttribute('aria-busy', 'true');
  replaceChildren(document, refundsList, [
    createEl(document, 'p', { className: 'placeholder', text: 'Loading pending refunds…' }),
  ]);
  updateControls();

  try {
    const fresh = await api.listPendingRefunds();
    if (requestId !== refundsRequest) return;
    refunds = fresh;
    renderRefunds();
    refundsStatus.textContent = '';
  } catch (error) {
    if (requestId !== refundsRequest) return;
    refunds = [];
    replaceChildren(document, refundsList, []);
    refundsErrorMessage.textContent = errorText(error);
    refundsError.hidden = false;
    refundsStatus.textContent = '';
  } finally {
    if (requestId === refundsRequest) {
      refundsLoading = false;
      refundsList.setAttribute('aria-busy', 'false');
      updateControls();
    }
  }
}

function renderTicket(ticket) {
  const card = createEl(document, 'article', {
    className: 'admin-card',
    attrs: { 'aria-labelledby': `ticket-${ticket.id}-title` },
  });
  const top = createEl(document, 'div', { className: 'admin-card__top' });
  top.appendChild(
    createEl(document, 'h3', {
      className: 'admin-card__title',
      text: `Ticket #${ticket.id}`,
      attrs: { id: `ticket-${ticket.id}-title` },
    })
  );
  top.appendChild(
    createEl(document, 'span', {
      className: 'status-badge status-badge--open',
      text: 'Open',
    })
  );
  card.appendChild(top);
  card.appendChild(createEl(document, 'p', { className: 'admin-card__summary', text: ticket.summary }));

  const meta = createEl(document, 'dl', { className: 'admin-meta' });
  const addMeta = (label, value) => {
    const group = createEl(document, 'div', { className: 'admin-meta__group' });
    group.appendChild(createEl(document, 'dt', { text: label }));
    group.appendChild(createEl(document, 'dd', { text: value }));
    meta.appendChild(group);
  };
  addMeta('Customer', `#${ticket.customer_id}`);
  addMeta('Order', ticket.order_id === null ? 'Not linked' : `#${ticket.order_id}`);
  addMeta('Opened', formatDateTime(ticket.created_at));
  card.appendChild(meta);
  return card;
}

function renderTickets() {
  if (tickets.length === 0) {
    replaceChildren(document, ticketsList, [
      createEl(document, 'p', { className: 'placeholder', text: 'No open tickets.' }),
    ]);
  } else {
    replaceChildren(document, ticketsList, tickets.map(renderTicket));
  }
}

async function loadTickets() {
  const requestId = ++ticketsRequest;
  ticketsError.hidden = true;
  ticketsStatus.textContent = 'Loading open tickets…';
  ticketsList.setAttribute('aria-busy', 'true');
  replaceChildren(document, ticketsList, [
    createEl(document, 'p', { className: 'placeholder', text: 'Loading open tickets…' }),
  ]);

  try {
    const fresh = await api.listOpenTickets();
    if (requestId !== ticketsRequest) return;
    tickets = fresh;
    renderTickets();
    ticketsStatus.textContent = '';
  } catch (error) {
    if (requestId !== ticketsRequest) return;
    tickets = [];
    replaceChildren(document, ticketsList, []);
    ticketsErrorMessage.textContent = errorText(error);
    ticketsError.hidden = false;
    ticketsStatus.textContent = '';
  } finally {
    if (requestId === ticketsRequest) {
      ticketsList.setAttribute('aria-busy', 'false');
    }
  }
}

async function refreshAdminLists() {
  await Promise.all([loadRefunds(), loadTickets()]);
}

refreshLists.addEventListener('click', () => {
  void refreshAdminLists();
});
refundsRetry.addEventListener('click', () => {
  void loadRefunds();
});
ticketsRetry.addEventListener('click', () => {
  void loadTickets();
});

void refreshAdminLists();
