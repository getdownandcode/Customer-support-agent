import { ApiError, createApi } from '../../api.js';
import { createAuthUi } from './auth-ui.js';
import {
  clearConversationId,
  conversationStorageKey,
  createSingleFlight,
  getOrCreateConversationId,
  reconcileRecoveredHistory,
} from '../../core.js';
import { createEl, replaceChildren } from '../../dom.js';
import { renderMarkdown } from '../../markdown.js';
import { createNotificationsUi } from './notifications-ui.js';
import { createRefundUi } from './refund-ui.js';
import { createRequestsUi, requestHref } from './requests-ui.js';
import {
  accountDisplayName,
  authErrorCopy,
  formatDateTime,
  formatRs,
  messageView,
  orderStatusLabel,
  sanitizeStatusMessage,
} from '../../view-models.js';

function getLocalStorage() {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

const api = createApi((...args) => window.fetch(...args));
const preferences = window.matchMedia?.('(prefers-reduced-motion: reduce)');
const sendGate = createSingleFlight();
const logoutGate = createSingleFlight();
const authUi = createAuthUi(document, {
  footerDefaultText: 'QuickBite order support.',
  footerDemoText: 'Local demo — demo customer only, no sign-in required.',
});

const chatLog = document.getElementById('chat-log');
const chatContent = document.getElementById('chat-content');
const chatEmpty = document.getElementById('chat-empty');
const chatForm = document.getElementById('chat-form');
const chatInput = document.getElementById('chat-input');
const chatSend = document.getElementById('chat-send');
const chatStatus = document.getElementById('chat-status');
const chatError = document.getElementById('chat-error');
const chatLoadError = document.getElementById('chat-load-error');
const chatLoadErrorMessage = document.getElementById('chat-load-error-message');
const chatRetry = document.getElementById('chat-retry');
const sampleButtons = Array.from(document.querySelectorAll('[data-sample-question]'));

const supportMain = document.getElementById('support-main');
const ordersDrawer = document.getElementById('orders-drawer');
const ordersToggle = document.getElementById('orders-toggle');
const ordersClose = document.getElementById('orders-close');
const ordersList = document.getElementById('orders-list');
const ordersSubtitle = document.getElementById('orders-subtitle');
const ordersStatus = document.getElementById('orders-status');
const ordersError = document.getElementById('orders-error');
const ordersErrorMessage = document.getElementById('orders-error-message');
const ordersRetry = document.getElementById('orders-retry');
const ordersRefresh = document.getElementById('orders-refresh');

let currentAuth = null;
let conversationId = null;
let activeConversationKey = null;
let authRequest = 0;
let authEpoch = 0;
let historyRequest = 0;
let historyReady = false;
let knownMessages = [];
let orders = [];
let ordersRequest = 0;
let composerEnabled = false;

const requestsUi = createRequestsUi(document, {
  api, onSessionExpired: handleSessionExpired,
  onNavigate: (hash) => { window.history.replaceState(null, '', hash); },
});

const notificationsUi = createNotificationsUi(document, {
  api, onSessionExpired: handleSessionExpired,
  onSameRoute: (hash) => requestsUi.navigate(hash),
});

const refundUi = createRefundUi(document, {
  api,
  getOrders: () => orders,
  onCommitted: async () => {
    void requestsUi.refresh();
    return loadOrders({ refreshing: true });
  },
  onSessionExpired: handleSessionExpired,
});

function autoGrowInput() {
  if (!chatInput.style || typeof chatInput.scrollHeight !== 'number') return;
  chatInput.style.height = 'auto';
  const nextHeight = Math.min(Math.max(chatInput.scrollHeight, 40), 144);
  chatInput.style.height = `${nextHeight}px`;
}

function syncSendButton() {
  const hasText = chatInput.value.trim().length > 0;
  chatSend.disabled = !composerEnabled || !hasText;
}

function errorText(error) {
  if (error instanceof ApiError && error.message) {
    if (error.retryAfter && !/\b\d+\s*second/i.test(error.message)) {
      return `${error.message} Try again in ${error.retryAfter} seconds.`;
    }
    return error.message;
  }
  if (error instanceof Error && error.message) return error.message;
  return 'Something went wrong. Please try again.';
}

function scrollChatToEnd() {
  const behavior = preferences?.matches ? 'auto' : 'smooth';
  if (typeof chatContent.scrollTo === 'function') {
    chatContent.scrollTo({ top: chatContent.scrollHeight, behavior });
  } else {
    chatContent.scrollTop = chatContent.scrollHeight;
  }
}

function renderSources(view) {
  const section = createEl(document, 'details', {
    className: 'message__sources',
    attrs: { 'aria-label': 'Sources for this answer' },
  });
  section.appendChild(createEl(document, 'summary', {
    className: 'message__source-summary',
    text: `Sources (${view.sources.length})`,
  }));
  const list = createEl(document, 'ul', { className: 'source-list' });
  for (const source of view.sources) {
    const item = createEl(document, 'li', { className: 'source-item' });
    const title = [source.filename, source.heading].filter(Boolean).join(' · ');
    item.appendChild(
      createEl(document, 'p', {
        className: 'source-item__title',
        text: title || 'Policy source',
      })
    );
    if (source.content) {
      const details = createEl(document, 'details', { className: 'source-item__details' });
      details.appendChild(createEl(document, 'summary', { text: 'View policy excerpt' }));
      details.appendChild(
        renderMarkdown(document, source.content, {
          className: 'md md--excerpt source-item__excerpt',
        })
      );
      item.appendChild(details);
    }
    list.appendChild(item);
  }
  section.appendChild(list);
  return section;
}

function renderActions(view) {
  const section = createEl(document, 'section', {
    className: 'message__actions',
    attrs: { 'aria-label': 'Actions taken for this reply' },
  });
  section.appendChild(createEl(document, 'h4', { className: 'message__subheading', text: 'Actions' }));
  const list = createEl(document, 'ul', { className: 'action-list' });
  for (const action of view.actions) {
    const item = createEl(document, 'li', { className: `action-item action-item--${action.tone}` });
    const header = createEl(document, 'div', { className: 'action-item__header' });
    header.appendChild(createEl(document, 'span', { className: 'action-item__title', text: action.title }));
    header.appendChild(createEl(document, 'span', { className: 'status-badge', text: action.outcome }));
    item.appendChild(header);
    if (action.message) {
      item.appendChild(createEl(document, 'p', { className: 'action-item__message', text: action.message }));
    }
    if (action.facts.length) {
      item.appendChild(createEl(document, 'p', { className: 'action-item__facts', text: action.facts.join(' · ') }));
    }
    for (const request of action.requests) {
      item.appendChild(createEl(document, 'a', {
        text: `Track ${request.kind} #${request.id}`,
        attrs: { href: requestHref(request.kind, request.id) },
      }));
    }
    list.appendChild(item);
  }
  section.appendChild(list);
  return section;
}

function renderMessage(rawMessage) {
  const view = messageView(rawMessage);
  const article = createEl(document, 'article', {
    className: `message message--${view.role}`,
  });
  const meta = createEl(document, 'header', { className: 'message__meta' });
  meta.appendChild(createEl(document, 'span', { className: 'message__author', text: view.label }));
  article.appendChild(meta);
  if (view.role === 'assistant') {
    article.appendChild(
      renderMarkdown(document, view.content, { className: 'md message__markdown' })
    );
    if (view.sources.length) article.appendChild(renderSources(view));
    if (view.actions.length) article.appendChild(renderActions(view));
  } else {
    article.appendChild(createEl(document, 'p', { className: 'message__body', text: view.content }));
  }
  return article;
}

function appendMessage(rawMessage) {
  chatEmpty.hidden = true;
  chatLog.appendChild(renderMessage(rawMessage));
  scrollChatToEnd();
}

function renderHistoryList(history) {
  knownMessages = history.slice();
  replaceChildren(document, chatLog, history.map(renderMessage));
  if (history.length === 0) {
    chatEmpty.hidden = false;
  } else {
    chatEmpty.hidden = true;
    scrollChatToEnd();
  }
}

function showChatError(message) {
  chatError.textContent = message;
  chatError.hidden = false;
}

function hideChatError() {
  chatError.textContent = '';
  chatError.hidden = true;
}

function setChatStatus(message, { active = false } = {}) {
  chatStatus.textContent = message;
  if (active && message) {
    chatStatus.setAttribute('data-active', 'true');
  } else {
    chatStatus.removeAttribute('data-active');
  }
}

function setComposerEnabled(enabled) {
  composerEnabled = enabled;
  chatInput.disabled = !enabled;
  syncSendButton();
  for (const button of sampleButtons) button.disabled = !enabled;
  chatForm.setAttribute('aria-busy', String(!enabled));
}

function showReloadControl(message) {
  chatLoadErrorMessage.textContent = message;
  chatRetry.textContent = 'Reload conversation';
  chatLoadError.hidden = false;
}

function setOrdersPlaceholder(message, subtitle = '') {
  if (ordersSubtitle) ordersSubtitle.textContent = subtitle;
  replaceChildren(document, ordersList, [
    createEl(document, 'p', { className: 'placeholder', text: message }),
  ]);
}

function clearPrivateData({ preserveDraft = false } = {}) {
  authEpoch += 1;
  refundUi.clear();
  requestsUi.clear({ preserveDraft });
  notificationsUi.clear();
  historyRequest += 1;
  ordersRequest += 1;
  historyReady = false;
  knownMessages = [];
  orders = [];
  conversationId = null;
  activeConversationKey = null;
  setComposerEnabled(false);
  replaceChildren(document, chatLog, []);
  chatEmpty.hidden = true;
  chatLoadError.hidden = true;
  hideChatError();
  setChatStatus('');
  ordersError.hidden = true;
  ordersStatus.textContent = '';
  ordersRefresh.disabled = true;
  ordersList.setAttribute('aria-busy', 'false');
  replaceChildren(document, ordersList, []);
  if (!preserveDraft) {
    chatInput.value = '';
    autoGrowInput();
    syncSendButton();
  }
}

function handleSessionExpired() {
  authRequest += 1;
  api.clearAuth();
  currentAuth = null;
  clearPrivateData({ preserveDraft: true });
  setOrdersPlaceholder('Sign in to see your orders.', 'Sign in required');
  authUi.renderSignedOut({
    title: 'Your session has expired',
    message: 'Your session has expired. Sign in again to continue. Any unsent draft is still in the box.',
    showRetry: true,
  });
}

async function bootstrapAuth() {
  const requestId = ++authRequest;
  currentAuth = null;
  clearPrivateData({ preserveDraft: true });
  authUi.renderLoading();
  setChatStatus('Checking your session…', { active: true });
  if (ordersSubtitle) ordersSubtitle.textContent = '';

  try {
    const auth = await api.getMe();
    if (requestId !== authRequest) return;
    if (!auth.authenticated) {
      currentAuth = null;
      setChatStatus('');
      if (!auth.auth_configured) {
        setOrdersPlaceholder('Orders are unavailable right now.', 'Sign-in unavailable');
        authUi.renderUnavailable({
          title: 'Sign-in is unavailable',
          message: 'Account sign-in is not available right now. Please try again later.',
          showRetry: true,
          showSignIn: false,
        });
      } else {
        setOrdersPlaceholder('Sign in to see your orders.', 'Sign in required');
        authUi.renderSignedOut({
          title: 'Sign in to QuickBite Support',
          message: 'Sign in to view your orders and chat with support.',
          loginUrl: auth.login_url,
        });
      }
      return;
    }

    currentAuth = auth;
    activeConversationKey = conversationStorageKey(auth);
    conversationId = getOrCreateConversationId(getLocalStorage(), undefined, activeConversationKey);
    authUi.renderAuthenticated(auth);
    if (ordersSubtitle) {
      ordersSubtitle.textContent = auth.local_demo ? 'Demo customer account' : accountDisplayName(auth);
    }
    void loadHistory();
    void loadOrders();
    if (auth.customer) void notificationsUi.start();
    void requestsUi.start(window.location?.hash, auth.customer?.id ?? null);
  } catch (error) {
    if (requestId !== authRequest) return;
    currentAuth = null;
    setChatStatus('');
    const status = error instanceof ApiError ? error.status : 0;
    if (status === 401) {
      setOrdersPlaceholder('Sign in to see your orders.', 'Sign in required');
      authUi.renderSignedOut({
        title: 'Your session has expired',
        message: authErrorCopy(error),
        showRetry: true,
      });
      return;
    }
    setOrdersPlaceholder('Orders are unavailable right now.', '');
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
  const epoch = authEpoch;
  const requestId = authRequest;
  authUi.clearError();
  const outcome = await logoutGate.run(async () => {
    authUi.setSignOutBusy(true);
    try {
      return await api.logout();
    } finally {
      if (epoch === authEpoch && requestId === authRequest) authUi.setSignOutBusy(false);
    }
  });
  if (!outcome.ran || epoch !== authEpoch || requestId !== authRequest) return;

  if (outcome.error) {
    if (outcome.error instanceof ApiError && outcome.error.status === 401) {
      const keyToClear = activeConversationKey;
      currentAuth = null;
      api.clearAuth();
      clearConversationId(getLocalStorage(), keyToClear);
      clearPrivateData({ preserveDraft: false });
      setOrdersPlaceholder('Sign in to see your orders.', 'Sign in required');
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

  const keyToClear = activeConversationKey;
  currentAuth = null;
  api.clearAuth();
  clearConversationId(getLocalStorage(), keyToClear);
  clearPrivateData({ preserveDraft: false });
  setOrdersPlaceholder('Sign in to see your orders.', 'Sign in required');
  authUi.renderSignedOut({
    title: 'You have signed out',
    message: 'Sign in again whenever you need help with an order.',
  });
}

async function loadHistory() {
  if (!currentAuth || !conversationId) {
    void bootstrapAuth();
    return;
  }
  const requestId = ++historyRequest;
  const epoch = authEpoch;
  const activeId = conversationId;
  historyReady = false;
  setComposerEnabled(false);
  chatLoadError.hidden = true;
  hideChatError();
  setChatStatus('Loading conversation…', { active: true });
  chatEmpty.hidden = true;
  replaceChildren(document, chatLog, []);
  const loading = createEl(document, 'p', { className: 'placeholder', text: 'Loading conversation…' });
  chatLog.appendChild(loading);

  try {
    const history = await api.getHistory(activeId);
    if (requestId !== historyRequest || epoch !== authEpoch) return;
    renderHistoryList(history);
    historyReady = true;
    setChatStatus('');
  } catch (error) {
    if (requestId !== historyRequest || epoch !== authEpoch) return;
    if (error instanceof ApiError && error.status === 401) {
      handleSessionExpired();
      return;
    }
    replaceChildren(document, chatLog, []);
    chatLoadErrorMessage.textContent =
      error instanceof ApiError && error.status === 403 ? authErrorCopy(error) : errorText(error);
    chatRetry.textContent = 'Try again';
    chatLoadError.hidden = false;
    setChatStatus('');
  } finally {
    if (requestId === historyRequest && epoch === authEpoch) {
      setComposerEnabled(historyReady && Boolean(currentAuth));
    }
  }
}

async function recoverAfterAmbiguousError(error, previousHistory, sentMessage, epoch, activeId) {
  setChatStatus('Checking whether your message was saved…', { active: true });
  let fresh;
  try {
    fresh = await api.getHistory(activeId);
    if (epoch !== authEpoch) return { shouldFocusInput: false };
  } catch (recoveryError) {
    if (epoch !== authEpoch) return { shouldFocusInput: false };
    if (recoveryError instanceof ApiError && recoveryError.status === 401) {
      handleSessionExpired();
      return { shouldFocusInput: false };
    }
    historyReady = false;
    const message =
      `${errorText(error)} We could not check your conversation history to confirm whether it was saved. Reload the conversation before sending again to avoid duplicate actions.`;
    setChatStatus('Could not confirm whether your message was saved.');
    showChatError(message);
    showReloadControl(message);
    return { shouldFocusInput: false };
  }

  const reconciliation = reconcileRecoveredHistory(fresh, previousHistory, sentMessage);
  if (reconciliation.status === 'committed') {
    renderHistoryList(fresh);
    if (chatInput.value.trim() === sentMessage) {
      chatInput.value = '';
      autoGrowInput();
    }
    hideChatError();
    chatLoadError.hidden = true;
    setChatStatus('Reply recovered from conversation history.');
    void loadOrders({ refreshing: true });
    void requestsUi.refresh();
    return { shouldFocusInput: false };
  }

  if (reconciliation.status === 'uncertain') {
    renderHistoryList(fresh);
    historyReady = false;
    const message =
      `${errorText(error)} The conversation changed, and we could not match a reply to your message. Your draft is preserved. Reload and review the conversation before sending again.`;
    setChatStatus('Could not confirm which reply belongs to your message.');
    showChatError(message);
    showReloadControl(message);
    void loadOrders({ refreshing: true });
    void requestsUi.refresh();
    return { shouldFocusInput: false };
  }

  if (reconciliation.status === 'partial') {
    renderHistoryList(fresh);
    historyReady = false;
    const message =
      `${errorText(error)} Your message appears in history without a finished reply. Refresh your orders and reload the conversation before sending again.`;
    setChatStatus('Reply did not finish.');
    showChatError(message);
    showReloadControl(message);
    void loadOrders({ refreshing: true });
    void requestsUi.refresh();
    return { shouldFocusInput: false };
  }

  setChatStatus('Message not sent.');
  showChatError(
    `${errorText(error)} No new reply was saved. Your message is still in the box to try again.`
  );
  return { shouldFocusInput: true };
}

async function handleSubmit(event) {
  event.preventDefault();
  if (!historyReady || !currentAuth || !conversationId) return;
  const message = chatInput.value.trim();
  if (!message) {
    showChatError('Type a message before sending.');
    chatInput.focus();
    return;
  }

  const previousHistory = knownMessages.slice();
  const epoch = authEpoch;
  const activeId = conversationId;
  hideChatError();
  const outcome = await sendGate.run(async () => {
    setComposerEnabled(false);
    setChatStatus('Sending your message…', { active: true });
    try {
      const response = await api.streamChat(activeId, message, {
        onStatus: (statusMessage) => {
          if (epoch !== authEpoch) return;
          setChatStatus(sanitizeStatusMessage(statusMessage), { active: true });
        },
      });
      if (epoch !== authEpoch) return { shouldFocusInput: false };
      appendMessage({ role: 'user', content: message, meta_json: {} });
      appendMessage({
        role: 'assistant',
        content: response.reply,
        meta_json: { sources: response.sources, actions: response.actions },
      });
      knownMessages.push(
        { role: 'user', content: message },
        { role: 'assistant', content: response.reply }
      );
      if (chatInput.value.trim() === message) {
        chatInput.value = '';
        autoGrowInput();
      }
      setChatStatus('Reply received.');
      if (response.actions.some((action) => action.result.ok || action.result.data?.handoff)) {
        void loadOrders({ refreshing: true });
        void requestsUi.refresh();
      }
      return { shouldFocusInput: false };
    } catch (error) {
      if (epoch !== authEpoch) return { shouldFocusInput: false };
      if (error instanceof ApiError && error.status === 401) {
        handleSessionExpired();
        return { shouldFocusInput: false };
      }
      if (error instanceof ApiError && error.status === 403) {
        setChatStatus('Message not sent.');
        showChatError(authErrorCopy(error));
        return { shouldFocusInput: true };
      }
      if (error instanceof ApiError && error.ambiguous) {
        return await recoverAfterAmbiguousError(error, previousHistory, message, epoch, activeId);
      }
      setChatStatus('Message not sent.');
      showChatError(errorText(error));
      return { shouldFocusInput: true };
    } finally {
      setComposerEnabled(historyReady && Boolean(currentAuth));
    }
  });

  if (!outcome.ran) return;
  if (outcome.value?.shouldFocusInput && currentAuth) {
    chatInput.focus();
  }
}

function renderOrder(order) {
  const card = createEl(document, 'article', {
    className: 'order-card',
    attrs: { 'aria-labelledby': `order-${order.id}-title` },
  });

  const top = createEl(document, 'div', { className: 'order-card__top' });
  top.appendChild(
    createEl(document, 'h3', {
      className: 'order-card__title',
      text: `Order #${order.id}`,
      attrs: { id: `order-${order.id}-title` },
    })
  );
  top.appendChild(
    createEl(document, 'span', {
      className: `status-badge status-badge--${order.status}`,
      text: orderStatusLabel(order.status),
    })
  );
  card.appendChild(top);
  card.appendChild(createEl(document, 'p', { className: 'order-card__restaurant', text: order.restaurant }));

  const meta = createEl(document, 'dl', { className: 'order-meta' });
  const addMeta = (label, value) => {
    const group = createEl(document, 'div', { className: 'order-meta__group' });
    group.appendChild(createEl(document, 'dt', { text: label }));
    group.appendChild(createEl(document, 'dd', { text: value }));
    meta.appendChild(group);
  };
  addMeta('Total', formatRs(order.total));
  addMeta('Delivery fee', formatRs(order.delivery_fee));
  if (order.status === 'delivered' && order.delivered_at) {
    addMeta('Delivered', formatDateTime(order.delivered_at));
  } else {
    addMeta('Estimated arrival', formatDateTime(order.eta));
  }
  addMeta('Placed', formatDateTime(order.placed_at));
  card.appendChild(meta);

  if (order.items.length) {
    const items = createEl(document, 'ul', {
      className: 'order-items',
      attrs: { 'aria-label': `Items in order ${order.id}` },
    });
    for (const item of order.items) {
      const line = createEl(document, 'li', { className: 'order-item' });
      line.appendChild(
        createEl(document, 'span', {
          className: 'order-item__name',
          text: `${item.qty} × ${item.name}`,
        })
      );
      line.appendChild(
        createEl(document, 'span', {
          className: 'order-item__price',
          text: formatRs(item.price * item.qty),
        })
      );
      items.appendChild(line);
    }
    card.appendChild(items);
  } else {
    card.appendChild(createEl(document, 'p', { className: 'muted', text: 'No items listed for this order.' }));
  }

  const refundButton = createEl(document, 'button', {
    className: 'button button--quiet order-refund', text: 'Request a refund',
    attrs: { type: 'button', 'aria-label': `Request a refund for order ${order.id}` },
  });
  refundButton.addEventListener('click', () => refundUi.open(order.id, refundButton));
  card.appendChild(refundButton);
  return card;
}

function renderOrders() {
  if (orders.length === 0) {
    replaceChildren(document, ordersList, [
      createEl(document, 'p', { className: 'placeholder', text: 'No orders on this account yet. You can still ask about QuickBite policies.' }),
    ]);
    return;
  }
  replaceChildren(document, ordersList, orders.map(renderOrder));
}

async function loadOrders({ refreshing = false } = {}) {
  if (!currentAuth) return;
  const requestId = ++ordersRequest;
  const epoch = authEpoch;
  ordersError.hidden = true;
  ordersRefresh.disabled = true;
  ordersList.setAttribute('aria-busy', 'true');
  ordersStatus.textContent = refreshing ? 'Refreshing orders…' : 'Loading orders…';
  if (!refreshing || orders.length === 0) {
    replaceChildren(document, ordersList, [
      createEl(document, 'p', { className: 'placeholder', text: 'Loading orders…' }),
    ]);
  }

  try {
    const fresh = await api.listOrders();
    if (requestId !== ordersRequest || epoch !== authEpoch) return;
    orders = fresh;
    renderOrders();
    ordersStatus.textContent = refreshing && fresh.length ? 'Orders updated.' : '';
    return true;
  } catch (error) {
    if (requestId !== ordersRequest || epoch !== authEpoch) return;
    if (error instanceof ApiError && error.status === 401) {
      handleSessionExpired();
      return;
    }
    if (orders.length === 0) replaceChildren(document, ordersList, []);
    ordersErrorMessage.textContent =
      error instanceof ApiError && error.status === 403 ? authErrorCopy(error) : errorText(error);
    ordersError.hidden = false;
    ordersStatus.textContent = '';
    return false;
  } finally {
    if (requestId === ordersRequest && epoch === authEpoch) {
      ordersRefresh.disabled = !currentAuth;
      ordersList.setAttribute('aria-busy', 'false');
    }
  }
}

chatForm.addEventListener('submit', handleSubmit);
chatInput.addEventListener('input', () => {
  autoGrowInput();
  syncSendButton();
});
chatInput.addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (typeof chatForm.requestSubmit === 'function') chatForm.requestSubmit();
  }
});
for (const button of sampleButtons) {
  button.addEventListener('click', () => {
    if (!composerEnabled || sendGate.busy) return;
    chatInput.value = button.getAttribute('data-sample-question') || button.textContent.trim();
    autoGrowInput();
    syncSendButton();
    hideChatError();
    chatForm.requestSubmit();
  });
}
chatRetry.addEventListener('click', () => {
  void loadHistory();
});

function setOrdersOpen(open) {
  // Move focus before applying inert on close; opening is explicitly user initiated.
  if (!open) ordersToggle.focus();
  supportMain.setAttribute('data-orders-open', String(open));
  ordersToggle.setAttribute('aria-expanded', String(open));
  ordersDrawer.setAttribute('aria-hidden', String(!open));
  if (open) {
    ordersDrawer.removeAttribute('inert');
    ordersClose.focus({ preventScroll: true });
  } else {
    ordersDrawer.setAttribute('inert', '');
  }
}

ordersToggle.addEventListener('click', () => {
  setOrdersOpen(ordersToggle.getAttribute('aria-expanded') !== 'true');
});
ordersClose.addEventListener('click', () => setOrdersOpen(false));
ordersDrawer.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    event.preventDefault();
    setOrdersOpen(false);
  }
});

ordersRefresh.addEventListener('click', () => {
  void loadOrders({ refreshing: orders.length > 0 });
});
ordersRetry.addEventListener('click', () => {
  void loadOrders({ refreshing: orders.length > 0 });
});
authUi.signOutButton?.addEventListener('click', () => {
  void handleSignOut();
});
authUi.retryButton?.addEventListener('click', () => {
  void bootstrapAuth();
});

void bootstrapAuth();

window.addEventListener?.('hashchange', () => {
  if (currentAuth) void requestsUi.navigate(window.location?.hash);
});
