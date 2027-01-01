import { ApiError, createApi } from '../../api.js';
import { createAuthUi } from './auth-ui.js';
import { createSingleFlight, submitRefundDecision } from '../../core.js';
import { createEl, replaceChildren } from '../../dom.js';
import { createInboxUi } from './inbox-ui.js';
import {
  authErrorCopy,
  formatDateTime,
  formatRs,
  refundReasonLabel,
  refundStatusLabel,
} from '../../view-models.js';

const api = createApi((...args) => window.fetch(...args));
const decisionGate = createSingleFlight();
const logoutGate = createSingleFlight();
const authUi = createAuthUi(document, {
  footerDefaultText: 'QuickBite admin review.',
  footerDemoText: 'Local demo — decisions update the shared demo database.',
});

const adminGrid = document.getElementById('admin-grid');
const refundsList = document.getElementById('refunds-list');
const refundsStatus = document.getElementById('refunds-status');
const refundsError = document.getElementById('refunds-error');
const refundsErrorMessage = document.getElementById('refunds-error-message');
const refundsRetry = document.getElementById('refunds-retry');

const ticketsList = document.getElementById('tickets-list');
const ticketsStatus = document.getElementById('tickets-status');
const ticketsError = document.getElementById('tickets-error');
const ticketsErrorMessage = document.getElementById('tickets-error-message');
const ticketsMore = document.getElementById('tickets-more');
let ticketCursor = null;
const ticketsRetry = document.getElementById('tickets-retry');
const ticketFilterStatus = document.getElementById('ticket-filter-status');
const ticketFilterAssignment = document.getElementById('ticket-filter-assignment');

const refreshLists = document.getElementById('refresh-lists');
const feedback = document.getElementById('admin-feedback');
const adminError = document.getElementById('admin-error');

const inboxUi = createInboxUi(document, {
  api,
  onSessionExpired: () => { handleSessionExpired(); },
  onSuccess: (message) => {
    if (message) showSuccess(message);
  },
  onError: (message) => { showAdminError(message); },
  onReload: () => { void loadTickets(); },
});

let currentAuth = null;
let authRequest = 0;
let authEpoch = 0;
let refunds = [];
let tickets = [];
let refundsRequest = 0;
let ticketsRequest = 0;
let refundsLoading = false;

function errorText(error) {
  if (error instanceof Error && error.message) return error.message;
  return 'Something went wrong. Please try again.';
}

function showSuccess(message, refreshWarning = '') {
  adminError.hidden = true;
  adminError.textContent = '';
  feedback.textContent = message;
  feedback.hidden = false;
  if (refreshWarning) {
    adminError.textContent = refreshWarning;
    adminError.hidden = false;
  }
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
  const canAct = Boolean(currentAuth && currentAuth.role === 'staff');
  const locked = !canAct || decisionGate.busy || refundsLoading;
  for (const button of refundsList.querySelectorAll('button')) {
    button.disabled = locked;
  }
  for (const button of ticketsList.querySelectorAll('button')) {
    button.disabled = !canAct || decisionGate.busy;
  }
  refreshLists.disabled = !canAct || decisionGate.busy;
  if (ticketFilterStatus) ticketFilterStatus.disabled = !canAct || decisionGate.busy;
  if (ticketFilterAssignment) ticketFilterAssignment.disabled = !canAct || decisionGate.busy;
}

function clearAdminData() {
  authEpoch += 1;
  refundsRequest += 1;
  ticketsRequest += 1;
  refundsLoading = false;
  refunds = [];
  tickets = [];
  ticketCursor = null;
  ticketsMore.hidden = true;
  ticketsMore.disabled = true;
  clearFeedback();
  refundsError.hidden = true;
  refundsStatus.textContent = '';
  refundsList.setAttribute('aria-busy', 'false');
  replaceChildren(document, refundsList, []);
  ticketsError.hidden = true;
  ticketsStatus.textContent = '';
  ticketsList.setAttribute('aria-busy', 'false');
  replaceChildren(document, ticketsList, []);
  if (ticketFilterStatus) ticketFilterStatus.value = 'open';
  if (ticketFilterAssignment) ticketFilterAssignment.value = 'all';
  inboxUi.clear();
  if (adminGrid) adminGrid.hidden = true;
  refreshLists.disabled = true;
}

function handleSessionExpired() {
  api.clearAuth();
  currentAuth = null;
  clearAdminData();
  authUi.renderSignedOut({
    title: 'Your session has expired',
    message: 'Your session has expired. Sign in with a staff account to continue.',
    showRetry: true,
  });
}

function handleForbidden(error, { roleDenied = true } = {}) {
  const copy = authErrorCopy(error);
  if (roleDenied) {
    const auth = currentAuth;
    clearAdminData();
    authUi.renderForbidden({
      auth,
      title: 'Staff access required',
      message: copy || 'This page is only available to support staff.',
      showHome: true,
      showRetry: true,
    });
    return;
  }
  showAdminError(copy);
}

async function bootstrapAuth() {
  const requestId = ++authRequest;
  clearAdminData();
  authUi.renderLoading();

  try {
    const auth = await api.getMe();
    if (requestId !== authRequest) return;
    if (!auth.authenticated) {
      currentAuth = null;
      if (!auth.auth_configured) {
        authUi.renderUnavailable({
          title: 'Sign-in is unavailable',
          message: 'Account sign-in is not available right now. Please try again later.',
          showRetry: true,
          showSignIn: false,
        });
      } else {
        authUi.renderSignedOut({
          title: 'Sign in required',
          message: 'Sign in with a staff account to review refunds and open tickets.',
          loginUrl: auth.login_url,
        });
      }
      return;
    }

    currentAuth = auth;
    if (auth.role !== 'staff') {
      authUi.renderForbidden({
        auth,
        title: 'Staff access required',
        message: 'This page is only available to support staff. Return to support chat to view your orders.',
        showHome: true,
      });
      return;
    }

    authUi.renderAuthenticated(auth);
    if (adminGrid) adminGrid.hidden = false;
    void refreshAdminLists();
  } catch (error) {
    if (requestId !== authRequest) return;
    currentAuth = null;
    const status = error instanceof ApiError ? error.status : 0;
    if (status === 401) {
      authUi.renderSignedOut({
        title: 'Your session has expired',
        message: authErrorCopy(error),
        showRetry: true,
      });
      return;
    }
    authUi.renderUnavailable({
      title: status === 503 ? 'Sign-in is unavailable' : 'Could not check your session',
      message: authErrorCopy(error),
      showRetry: true,
      showSignIn: false,
    });
  }
}

async function handleSignOut() {
  if (!currentAuth || currentAuth.local_demo) return;
  authUi.clearError();
  const outcome = await logoutGate.run(async () => {
    authUi.setSignOutBusy(true);
    try {
      return await api.logout();
    } finally {
      authUi.setSignOutBusy(false);
    }
  });
  if (!outcome.ran) return;

  if (outcome.error) {
    if (outcome.error instanceof ApiError && outcome.error.status === 401) {
      currentAuth = null;
      api.clearAuth();
      clearAdminData();
      authUi.renderSignedOut({
        title: 'Your session has ended',
        message: 'Your session has already expired. Sign in again to continue.',
      });
      return;
    }
    authUi.showError(authErrorCopy(outcome.error, { context: 'logout' }));
    return;
  }

  if (!outcome.value?.ok) {
    authUi.showError('Could not sign out. Please try again.');
    return;
  }

  currentAuth = null;
  api.clearAuth();
  clearAdminData();
  authUi.renderSignedOut({
    title: 'You have signed out',
    message: 'Sign in with a staff account to review refunds and open tickets.',
  });
}

async function decide(refundId, decision) {
  if (!currentAuth || currentAuth.role !== 'staff') return;
  if (decisionGate.busy) return;
  clearFeedback();
  const epoch = authEpoch;
  const outcomePromise = decisionGate.run(async () => {
    const verb = decision === 'approved' ? 'Approving' : 'Rejecting';
    refundsStatus.textContent = `${verb} refund #${refundId}…`;
    return submitRefundDecision({
      api,
      refundId,
      decision,
      refresh: refreshAdminLists,
    });
  });
  updateControls();
  refundsList.setAttribute('aria-busy', 'true');

  const outcome = await outcomePromise;
  if (epoch !== authEpoch) return;
  refundsList.setAttribute('aria-busy', 'false');
  updateControls();
  if (!outcome.ran) return;
  refundsStatus.textContent = '';
  if (outcome.error) {
    if (outcome.error instanceof ApiError && outcome.error.status === 401) {
      handleSessionExpired();
      return;
    }
    showAdminError(errorText(outcome.error));
    return;
  }
  if (outcome.value.authError) {
    if (outcome.value.status === 401) {
      handleSessionExpired();
      return;
    }
    handleForbidden(new ApiError(outcome.value.message, { status: outcome.value.status }), {
      roleDenied: !/csrf/i.test(outcome.value.message || ''),
    });
    return;
  }
  if (outcome.value.ok) {
    showSuccess(
      outcome.value.message,
      outcome.value.refreshFailed ? outcome.value.refreshMessage : ''
    );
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
    className: 'button button--destructive',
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
  if (!currentAuth || currentAuth.role !== 'staff') return { ok: false, authError: true };
  const requestId = ++refundsRequest;
  const epoch = authEpoch;
  refundsLoading = true;
  refundsError.hidden = true;
  refundsStatus.textContent = 'Loading pending refunds…';
  refundsList.setAttribute('aria-busy', 'true');
  replaceChildren(document, refundsList, [
    createEl(document, 'p', { className: 'placeholder', text: 'Loading pending refunds…' }),
  ]);
  updateControls();

  let outcome = { ok: false };
  try {
    const fresh = await api.listPendingRefunds();
    if (requestId !== refundsRequest || epoch !== authEpoch) return { ok: false, superseded: true };
    refunds = fresh;
    renderRefunds();
    refundsStatus.textContent = '';
    outcome = { ok: true };
  } catch (error) {
    if (requestId !== refundsRequest || epoch !== authEpoch) return { ok: false, superseded: true };
    if (error instanceof ApiError && error.status === 401) {
      handleSessionExpired();
      return { ok: false, authError: true };
    }
    if (error instanceof ApiError && error.status === 403) {
      handleForbidden(error, { roleDenied: true });
      return { ok: false, authError: true };
    }
    refunds = [];
    replaceChildren(document, refundsList, []);
    refundsErrorMessage.textContent = errorText(error);
    refundsError.hidden = false;
    refundsStatus.textContent = '';
    outcome = { ok: false, error: errorText(error) };
  } finally {
    if (requestId === refundsRequest && epoch === authEpoch) {
      refundsLoading = false;
      refundsList.setAttribute('aria-busy', 'false');
      updateControls();
    }
  }
  return outcome;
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
  const resolved = ticket.status === 'closed';
  top.appendChild(
    createEl(document, 'span', {
      className: `status-badge status-badge--${resolved ? 'closed' : 'open'}`,
      text: resolved ? 'Resolved' : 'Open',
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
  addMeta('Customer', ticket.customer_name ?
    `#${ticket.customer_id} ${ticket.customer_name}` : `#${ticket.customer_id}`);
  addMeta('Order', ticket.order_id === null ? 'Not linked' : `#${ticket.order_id}`);
  if (ticket.assigned_at) {
    addMeta('Assigned', ticket.assigned_to_me === true ? 'You' :
      (ticket.assigned_identity_id ? `Staff #${ticket.assigned_identity_id}` : 'Another staff member'));
  } else if ('assigned_at' in ticket) {
    addMeta('Assigned', 'Unassigned');
  }
  if (ticket.legacy_context === true) addMeta('Conversation', 'Legacy ticket — context unavailable');
  addMeta('Opened', formatDateTime(ticket.created_at));
  card.appendChild(meta);

  const openButton = createEl(document, 'button', {
    className: 'button button--quiet button--compact',
    text: `Open ticket #${ticket.id}`,
    attrs: { type: 'button', 'aria-label': `Open ticket #${ticket.id}` },
  });
  openButton.addEventListener('click', () => {
    void inboxUi.open(ticket.id);
  });
  card.appendChild(openButton);
  return card;
}

function renderTickets() {
  if (tickets.length === 0) {
    replaceChildren(document, ticketsList, [
      createEl(document, 'p', { className: 'placeholder', text: 'No matching tickets.' }),
    ]);
  } else {
    replaceChildren(document, ticketsList, tickets.map(renderTicket));
  }
  updateControls();
}

async function loadTickets({ append = false } = {}) {
  if (!currentAuth || currentAuth.role !== 'staff') return { ok: false, authError: true };
  const requestId = ++ticketsRequest;
  const epoch = authEpoch;
  ticketsError.hidden = true;
  ticketsStatus.textContent = 'Loading support tickets…';
  ticketsList.setAttribute('aria-busy', 'true');
  ticketsMore.disabled = true;
  if (!append) { ticketCursor = null; ticketsMore.hidden = true; }
  if (!append) replaceChildren(document, ticketsList, [
    createEl(document, 'p', { className: 'placeholder', text: 'Loading support tickets…' }),
  ]);

  let outcome = { ok: false };
  try {
    const status = ticketFilterStatus ? ticketFilterStatus.value : 'open';
    const assignment = ticketFilterAssignment ? ticketFilterAssignment.value : 'all';
    const fresh = await api.listInboxTickets({ status, assignment, beforeId: append ? ticketCursor : null });
    if (requestId !== ticketsRequest || epoch !== authEpoch) return { ok: false, superseded: true };
    tickets = append ? [...tickets, ...fresh] : fresh;
    ticketCursor = fresh.at(-1)?.id ?? null;
    ticketsMore.hidden = fresh.length < 100;
    renderTickets();
    ticketsStatus.textContent = '';
    outcome = { ok: true };
  } catch (error) {
    if (requestId !== ticketsRequest || epoch !== authEpoch) return { ok: false, superseded: true };
    if (error instanceof ApiError && error.status === 401) {
      handleSessionExpired();
      return { ok: false, authError: true };
    }
    if (error instanceof ApiError && error.status === 403) {
      handleForbidden(error, { roleDenied: true });
      return { ok: false, authError: true };
    }
    tickets = [];
    replaceChildren(document, ticketsList, []);
    ticketsErrorMessage.textContent = errorText(error);
    ticketsError.hidden = false;
    ticketsStatus.textContent = '';
    outcome = { ok: false, error: errorText(error) };
  } finally {
    if (requestId === ticketsRequest && epoch === authEpoch) {
      ticketsList.setAttribute('aria-busy', 'false');
      ticketsMore.disabled = false;
    }
  }
  return outcome;
}

async function refreshAdminLists() {
  const [refundsOutcome, ticketsOutcome] = await Promise.all([loadRefunds(), loadTickets()]);
  return refundsOutcome.ok === true && ticketsOutcome.ok === true;
}

refreshLists.addEventListener('click', () => {
  clearFeedback();
  void refreshAdminLists();
});
refundsRetry.addEventListener('click', () => {
  void loadRefunds();
});
ticketsRetry.addEventListener('click', () => {
  void loadTickets();
});
for (const control of [ticketFilterStatus, ticketFilterAssignment]) {
  control?.addEventListener('change', () => {
    clearFeedback();
    void loadTickets();
  });
}
authUi.signOutButton?.addEventListener('click', () => {
  void handleSignOut();
});
authUi.retryButton?.addEventListener('click', () => {
  void bootstrapAuth();
});

void bootstrapAuth();

ticketsMore.addEventListener('click', () => { void loadTickets({ append: true }); });
