const ORDER_STATUS_LABELS = {
  placed: 'Placed',
  preparing: 'Preparing',
  on_the_way: 'On the way',
  delivered: 'Delivered',
  cancelled: 'Cancelled',
};

const REFUND_REASON_LABELS = {
  missing: 'Missing item',
  wrong: 'Wrong item',
  damaged: 'Damaged item',
  cold: 'Food arrived cold',
  late: 'Late delivery',
  not_arrived: 'Order never arrived',
};

const REFUND_STATUS_LABELS = {
  approved: 'Approved',
  pending: 'Pending',
  rejected: 'Rejected',
};

const ACTION_TITLES = {
  cancel_order: 'Cancel order',
  request_refund: 'Refund request',
  create_ticket: 'Support ticket',
};

export function formatRs(amount) {
  if (!Number.isInteger(amount)) return `Rs ${String(amount)}`;
  return `Rs ${amount}`;
}

// Reuse the locale formatter across order, request and reply timestamps on this page.
let localDateTime;
export function formatDateTime(value) {
  if (typeof value !== 'string' || !value) return 'Unknown time';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  try {
    localDateTime ??= new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
    return localDateTime.format(date);
  } catch {
    return value;
  }
}

export function orderStatusLabel(status) {
  return ORDER_STATUS_LABELS[status] || String(status);
}

export function refundReasonLabel(reason) {
  return REFUND_REASON_LABELS[reason] || String(reason);
}

export function refundStatusLabel(status) {
  return REFUND_STATUS_LABELS[status] || String(status);
}

export function actionTitle(tool) {
  return ACTION_TITLES[tool] || String(tool);
}

export function actionView(action) {
  const result = action.result;
  const data = result.data && typeof result.data === 'object' ? result.data : {};
  let outcome = 'Not completed';
  let tone = 'failure';
  if (result.ok) {
    if (data.refund_status === 'pending') {
      outcome = 'Pending review';
      tone = 'pending';
    } else {
      outcome = 'Done';
      tone = 'success';
    }
  } else if (data.handoff === true) {
    outcome = 'Sent to a human';
    tone = 'handoff';
  }

  const facts = [];
  if (Number.isInteger(data.refund_id)) facts.push(`Refund #${data.refund_id}`);
  if (Number.isInteger(data.amount)) facts.push(`Amount ${formatRs(data.amount)}`);
  if (typeof data.refund_status === 'string') {
    facts.push(`Refund status: ${refundStatusLabel(data.refund_status)}`);
  }
  if (Number.isInteger(data.ticket_id)) facts.push(`Ticket #${data.ticket_id}`);

  return {
    title: actionTitle(action.tool),
    outcome,
    tone,
    message: typeof result.message === 'string' ? result.message : '',
    facts,
    requests: [
      ...(Number.isInteger(data.refund_id) && data.refund_id > 0 ? [{ kind: 'refund', id: data.refund_id }] : []),
      ...(Number.isInteger(data.ticket_id) && data.ticket_id > 0 ? [{ kind: 'ticket', id: data.ticket_id }] : []),
    ],
  };
}

export function sourceView(source) {
  return {
    filename: typeof source.source === 'string' ? source.source : '',
    heading: typeof source.section === 'string' ? source.section : '',
    content: typeof source.content === 'string' ? source.content : '',
  };
}

const INTERNAL_JARGON_PATTERN =
  /\b(search_docs|list_orders|get_order|cancel_order|request_refund|create_ticket|run_agent|tool_call|tool_calls|function_call|pgvector|gemini|gpt-\d|claude|llm)\b/i;

const AUTH_CONFIG_JARGON_PATTERN =
  /(\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b|\b(oidc|jwks|authlib|client_secret|client_id|session_secret|issuer_url|env\s+var|environment\s+variable|traceback|stack\s*trace)\b)/i;

export function sanitizeStatusMessage(message) {
  if (typeof message !== 'string') return 'Working on your request…';
  const cleaned = message.replace(/\s+/g, ' ').trim();
  if (!cleaned) return 'Working on your request…';
  if (INTERNAL_JARGON_PATTERN.test(cleaned)) return 'Working on your request…';
  return cleaned;
}

export function sanitizeAuthMessage(message, fallback = 'Please try again.') {
  if (typeof message !== 'string') return fallback;
  const cleaned = message.replace(/\s+/g, ' ').trim();
  if (!cleaned) return fallback;
  if (AUTH_CONFIG_JARGON_PATTERN.test(cleaned)) return fallback;
  return cleaned;
}

export function accountDisplayName(auth) {
  if (!auth || !auth.authenticated) return '';
  const name = typeof auth.customer?.name === 'string' ? auth.customer.name.trim() : '';
  if (name) return name;
  return auth.role === 'staff' ? 'Staff account' : 'Signed-in account';
}

export function authErrorCopy(error, { context = 'session' } = {}) {
  const status = error && typeof error.status === 'number' ? error.status : 0;
  const raw = error instanceof Error ? error.message : '';
  if (status === 401) {
    return 'Your session has expired. Sign in again to continue.';
  }
  if (status === 503) {
    return sanitizeAuthMessage(
      raw,
      'Sign-in is temporarily unavailable right now. Please try again later.'
    );
  }
  if (status === 403) {
    if (/csrf/i.test(raw)) {
      return 'Your session security check failed. Refresh the session or sign in again before trying again.';
    }
    return sanitizeAuthMessage(raw, 'You do not have permission to perform this action.');
  }
  if (status === 0) {
    return 'Could not reach the server. Check your connection and try again.';
  }
  if (context === 'logout') {
    return sanitizeAuthMessage(raw, 'Could not sign out. Please try again.');
  }
  return sanitizeAuthMessage(
    raw,
    'Could not check your sign-in status. Please try again.'
  );
}

export function messageView(message) {
  const role =
    message.role === 'assistant' ? 'assistant' : message.role === 'user' ? 'user' : 'other';
  const meta =
    message.meta_json && typeof message.meta_json === 'object' ? message.meta_json : {};
  const rawSources = Array.isArray(meta.sources) ? meta.sources : [];
  const rawActions = Array.isArray(meta.actions) ? meta.actions : [];

  return {
    role,
    label: role === 'assistant' ? 'QuickBite Assistant' : role === 'user' ? 'You' : message.role,
    content: typeof message.content === 'string' ? message.content : String(message.content ?? ''),
    sources: rawSources.map(sourceView),
    actions: rawActions.map(actionView),
  };
}
