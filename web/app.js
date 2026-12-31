import { ApiError, createApi } from './api.js';
import {
  createSingleFlight,
  getOrCreateConversationId,
  reconcileRecoveredHistory,
} from './core.js';
import { createEl, replaceChildren } from './dom.js';
import { renderMarkdown } from './markdown.js';
import {
  formatDateTime,
  formatRs,
  messageView,
  orderStatusLabel,
  sanitizeStatusMessage,
} from './view-models.js';

function getLocalStorage() {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

const api = createApi((...args) => window.fetch(...args));
const conversationId = getOrCreateConversationId(getLocalStorage());
const preferences = window.matchMedia?.('(prefers-reduced-motion: reduce)');
const sendGate = createSingleFlight();

const chatLog = document.getElementById('chat-log');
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

const ordersList = document.getElementById('orders-list');
const ordersStatus = document.getElementById('orders-status');
const ordersError = document.getElementById('orders-error');
const ordersErrorMessage = document.getElementById('orders-error-message');
const ordersRetry = document.getElementById('orders-retry');
const ordersRefresh = document.getElementById('orders-refresh');

let historyReady = false;
let knownMessages = [];
let orders = [];
let ordersRequest = 0;
let composerEnabled = false;

function autoGrowInput() {
  if (!chatInput.style || typeof chatInput.scrollHeight !== 'number') return;
  chatInput.style.height = 'auto';
  const nextHeight = Math.min(Math.max(chatInput.scrollHeight, 44), 160);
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
  if (typeof chatLog.scrollTo === 'function') {
    chatLog.scrollTo({ top: chatLog.scrollHeight, behavior });
  } else {
    chatLog.scrollTop = chatLog.scrollHeight;
  }
}

function renderSources(view) {
  const section = createEl(document, 'section', {
    className: 'message__sources',
    attrs: { 'aria-label': 'Sources for this answer' },
  });
  section.appendChild(createEl(document, 'h4', { className: 'message__subheading', text: 'Sources' }));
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

async function loadHistory() {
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
    const history = await api.getHistory(conversationId);
    renderHistoryList(history);
    historyReady = true;
    setChatStatus('');
  } catch (error) {
    replaceChildren(document, chatLog, []);
    chatLoadErrorMessage.textContent = errorText(error);
    chatRetry.textContent = 'Try again';
    chatLoadError.hidden = false;
    setChatStatus('');
  } finally {
    setComposerEnabled(historyReady);
  }
}

async function recoverAfterAmbiguousError(error, previousHistory, sentMessage) {
  setChatStatus('Checking whether your message was saved…', { active: true });
  let fresh;
  try {
    fresh = await api.getHistory(conversationId);
  } catch {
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
  if (!historyReady) return;
  const message = chatInput.value.trim();
  if (!message) {
    showChatError('Type a message before sending.');
    chatInput.focus();
    return;
  }

  const previousHistory = knownMessages.slice();
  hideChatError();
  const outcome = await sendGate.run(async () => {
    setComposerEnabled(false);
    setChatStatus('Sending your message…', { active: true });
    try {
      const response = await api.streamChat(conversationId, message, {
        onStatus: (statusMessage) => {
          setChatStatus(sanitizeStatusMessage(statusMessage), { active: true });
        },
      });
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
      if (response.actions.some((action) => action.result.ok)) {
        void loadOrders({ refreshing: true });
      }
      return { shouldFocusInput: false };
    } catch (error) {
      if (error instanceof ApiError && error.ambiguous) {
        return await recoverAfterAmbiguousError(error, previousHistory, message);
      }
      setChatStatus('Message not sent.');
      showChatError(errorText(error));
      return { shouldFocusInput: true };
    } finally {
      setComposerEnabled(historyReady);
    }
  });

  if (!outcome.ran) return;
  if (outcome.value?.shouldFocusInput) {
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

  return card;
}

function renderOrders() {
  if (orders.length === 0) {
    replaceChildren(document, ordersList, [
      createEl(document, 'p', { className: 'placeholder', text: 'No orders to show yet.' }),
    ]);
    return;
  }
  replaceChildren(document, ordersList, orders.map(renderOrder));
}

async function loadOrders({ refreshing = false } = {}) {
  const requestId = ++ordersRequest;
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
    if (requestId !== ordersRequest) return;
    orders = fresh;
    renderOrders();
    ordersStatus.textContent = refreshing && fresh.length ? 'Orders updated.' : '';
  } catch (error) {
    if (requestId !== ordersRequest) return;
    if (orders.length === 0) replaceChildren(document, ordersList, []);
    ordersErrorMessage.textContent = errorText(error);
    ordersError.hidden = false;
    ordersStatus.textContent = '';
  } finally {
    if (requestId === ordersRequest) {
      ordersRefresh.disabled = false;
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
    chatInput.value = button.textContent.trim();
    autoGrowInput();
    syncSendButton();
    hideChatError();
    chatForm.requestSubmit();
  });
}
chatRetry.addEventListener('click', () => {
  void loadHistory();
});
ordersRefresh.addEventListener('click', () => {
  void loadOrders({ refreshing: orders.length > 0 });
});
ordersRetry.addEventListener('click', () => {
  void loadOrders({ refreshing: orders.length > 0 });
});

void loadHistory();
void loadOrders();
