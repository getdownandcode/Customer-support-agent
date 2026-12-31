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

export function formatDateTime(value) {
  if (typeof value !== 'string' || !value) return 'Unknown time';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  try {
    return new Intl.DateTimeFormat(undefined, {
      dateStyle: 'medium',
      timeStyle: 'short',
    }).format(date);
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

export function sanitizeStatusMessage(message) {
  if (typeof message !== 'string') return 'Working on your request…';
  const cleaned = message.replace(/\s+/g, ' ').trim();
  if (!cleaned) return 'Working on your request…';
  if (INTERNAL_JARGON_PATTERN.test(cleaned)) return 'Working on your request…';
  return cleaned;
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
