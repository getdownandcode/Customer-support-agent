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

export async function submitRefundDecision({ api, refundId, decision, refresh }) {
  let result;
  try {
    result = await api.decideRefund(refundId, decision);
  } catch (error) {
    let refreshed = true;
    try {
      await refresh();
    } catch {
      refreshed = false;
    }
    const detail = error instanceof Error ? error.message : 'Unknown error';
    const stale = error && (error.status === 404 || error.status === 409);
    const suffix = stale ? ' The refund may have already been reviewed, so the list was refreshed.' : '';
    return {
      ok: false,
      stale,
      refreshed,
      message: `Could not update refund #${refundId}: ${detail}${suffix}`,
    };
  }

  let refreshed = true;
  try {
    await refresh();
  } catch {
    refreshed = false;
  }

  if (!result.ok) {
    return {
      ok: false,
      stale: false,
      refreshed,
      message: result.message || `Refund #${refundId} was not updated.`,
    };
  }
  return {
    ok: true,
    stale: false,
    refreshed,
    message: result.message || `Refund #${refundId} updated.`,
  };
}
