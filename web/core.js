const CONVERSATION_KEY = 'quickbite.conversation_id';
const CONVERSATION_PATTERN = /^[a-zA-Z0-9_-]{1,64}$/;

function fallbackId() {
  const cryptoApi = globalThis.crypto;
  if (cryptoApi && typeof cryptoApi.getRandomValues === 'function') {
    const values = new Uint32Array(2);
    cryptoApi.getRandomValues(values);
    return `qb-${values[0].toString(16)}-${values[1].toString(16)}`;
  }
  return `qb-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

export function isValidConversationId(value) {
  return typeof value === 'string' && CONVERSATION_PATTERN.test(value);
}

export function getOrCreateConversationId(storage, generate = fallbackId) {
  let existing = null;
  try {
    existing = storage.getItem(CONVERSATION_KEY);
  } catch {
    existing = null;
  }
  if (isValidConversationId(existing)) return existing;

  let candidate = '';
  for (let attempt = 0; attempt < 5; attempt += 1) {
    const next = generate();
    if (isValidConversationId(next)) {
      candidate = next;
      break;
    }
  }
  if (!candidate) candidate = `qb-${Date.now().toString(36)}`;

  try {
    storage.setItem(CONVERSATION_KEY, candidate);
  } catch {
    // Storage can be unavailable in private modes; the in-page ID still works.
  }
  return candidate;
}

export function createSingleFlight() {
  let inFlight = false;
  return {
    get busy() {
      return inFlight;
    },
    async run(task) {
      if (inFlight) return { ran: false };
      inFlight = true;
      try {
        return { ran: true, value: await task() };
      } catch (error) {
        return { ran: true, error };
      } finally {
        inFlight = false;
      }
    },
  };
}

export function reconcileRecoveredHistory(history, previousHistory, sentMessage) {
  if (!Array.isArray(history) || history.length < previousHistory.length) {
    return { status: 'uncertain', newMessages: [] };
  }
  const previousMatches = previousHistory.every((known, index) => {
    const current = history[index];
    return current?.role === known.role && current.content === known.content &&
      (known.id === undefined || current.id === known.id);
  });
  if (!previousMatches) return { status: 'uncertain', newMessages: [] };
  if (history.length === previousHistory.length) {
    return { status: 'unchanged', newMessages: [] };
  }
  const newMessages = history.slice(previousHistory.length);
  const [user, assistant] = newMessages;
  const matchesRequest =
    user?.role === 'user' &&
    typeof sentMessage === 'string' &&
    user.content === sentMessage;
  if (!matchesRequest || newMessages.length > 2) {
    return { status: 'uncertain', newMessages };
  }
  if (newMessages.length === 1) return { status: 'partial', newMessages };
  if (assistant?.role === 'assistant') {
    return { status: 'committed', newMessages };
  }
  return { status: 'uncertain', newMessages };
}

const REFRESH_FAILED_MESSAGE = 'The lists could not be refreshed. Use Refresh lists to try again.';

async function refreshSucceeded(refresh) {
  try {
    return (await refresh()) === true;
  } catch {
    return false;
  }
}

export async function submitRefundDecision({ api, refundId, decision, refresh }) {
  let result;
  try {
    result = await api.decideRefund(refundId, decision);
  } catch (error) {
    const refreshed = await refreshSucceeded(refresh);
    const detail = error instanceof Error ? error.message : 'Unknown error';
    const stale = Boolean(error && (error.status === 404 || error.status === 409));
    const notes = [];
    if (stale) {
      notes.push(
        refreshed
          ? 'The refund may have already been reviewed, and the lists were refreshed.'
          : 'The refund may have already been reviewed.'
      );
    }
    if (!refreshed) notes.push(REFRESH_FAILED_MESSAGE);
    return {
      ok: false,
      stale,
      refreshed,
      refreshFailed: !refreshed,
      message: `Could not update refund #${refundId}: ${detail}${notes.length ? ` ${notes.join(' ')}` : ''}`,
    };
  }

  const refreshed = await refreshSucceeded(refresh);
  const refreshFailed = !refreshed;
  const refreshMessage = refreshFailed ? REFRESH_FAILED_MESSAGE : '';
  if (!result.ok) {
    const base = result.message || `Refund #${refundId} was not updated.`;
    return {
      ok: false,
      stale: false,
      refreshed,
      refreshFailed,
      refreshMessage,
      message: refreshFailed ? `${base} ${REFRESH_FAILED_MESSAGE}` : base,
    };
  }
  return {
    ok: true,
    stale: false,
    refreshed,
    refreshFailed,
    refreshMessage,
    message: result.message || `Refund #${refundId} updated.`,
  };
}
