const ORDER_STATUSES = new Set([
  'placed',
  'preparing',
  'on_the_way',
  'delivered',
  'cancelled',
]);
const REFUND_STATUSES = new Set(['approved', 'pending', 'rejected']);
const TICKET_STATUSES = new Set(['open', 'closed']);

export class ApiError extends Error {
  constructor(message, { status = 0, cause } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.cause = cause;
  }
}

function malformed() {
  return new ApiError('The server sent an unexpected response.');
}

function isObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function requireObject(value) {
  if (!isObject(value)) throw malformed();
  return value;
}

function requireString(value) {
  if (typeof value !== 'string') throw malformed();
  return value;
}

function requireInteger(value, { min = 0 } = {}) {
  if (!Number.isInteger(value) || value < min) throw malformed();
  return value;
}

function requireNullableString(value) {
  if (value !== null && typeof value !== 'string') throw malformed();
  return value;
}

function requireOneOf(value, allowed) {
  if (typeof value !== 'string' || !allowed.has(value)) throw malformed();
  return value;
}

function requireArray(value) {
  if (!Array.isArray(value)) throw malformed();
  return value;
}

function parseOrderItem(value) {
  const item = requireObject(value);
  return {
    id: requireInteger(item.id),
    name: requireString(item.name),
    price: requireInteger(item.price),
    qty: requireInteger(item.qty, { min: 1 }),
  };
}

export function parseOrder(value) {
  const order = requireObject(value);
  return {
    id: requireInteger(order.id),
    customer_id: requireInteger(order.customer_id),
    restaurant: requireString(order.restaurant),
    status: requireOneOf(order.status, ORDER_STATUSES),
    delivery_fee: requireInteger(order.delivery_fee),
    total: requireInteger(order.total),
    placed_at: requireString(order.placed_at),
    eta: requireString(order.eta),
    delivered_at: requireNullableString(order.delivered_at),
    items: requireArray(order.items).map(parseOrderItem),
  };
}

export function parseOrderList(value) {
  return requireArray(value).map(parseOrder);
}

export function parseSource(value) {
  const source = requireObject(value);
  if (typeof source.score !== 'number' || !Number.isFinite(source.score)) throw malformed();
  return {
    source: requireString(source.source),
    section: requireString(source.section),
    content: requireString(source.content),
    score: source.score,
  };
}

export function parseAction(value) {
  const action = requireObject(value);
  const result = requireObject(action.result);
  return {
    tool: requireString(action.tool),
    result: {
      ok: requireBoolean(result.ok),
      message: requireString(result.message),
      data: requireObject(result.data),
    },
  };
}

function requireBoolean(value) {
  if (typeof value !== 'boolean') throw malformed();
  return value;
}

export function parseResult(value) {
  const result = requireObject(value);
  return {
    ok: requireBoolean(result.ok),
    message: requireString(result.message),
    data: requireObject(result.data),
  };
}

export function parseChatResponse(value) {
  const response = requireObject(value);
  return {
    reply: requireString(response.reply),
    sources: requireArray(response.sources).map(parseSource),
    actions: requireArray(response.actions).map(parseAction),
  };
}

export function parseMessage(value) {
  const message = requireObject(value);
  const meta = requireObject(message.meta_json);
  return {
    id: requireInteger(message.id),
    conversation_id: requireString(message.conversation_id),
    role: requireString(message.role),
    content: requireString(message.content),
    meta_json: {
      ...meta,
      sources: meta.sources === undefined ? [] : requireArray(meta.sources).map(parseSource),
      actions: meta.actions === undefined ? [] : requireArray(meta.actions).map(parseAction),
    },
    created_at: requireString(message.created_at),
  };
}

export function parseMessageList(value) {
  return requireArray(value).map(parseMessage);
}

export function parseRefund(value) {
  const refund = requireObject(value);
  return {
    id: requireInteger(refund.id),
    order_id: requireInteger(refund.order_id),
    amount: requireInteger(refund.amount),
    reason: requireString(refund.reason),
    status: requireOneOf(refund.status, REFUND_STATUSES),
    created_at: requireString(refund.created_at),
  };
}

export function parseRefundList(value) {
  return requireArray(value).map(parseRefund);
}

export function parseTicket(value) {
  const ticket = requireObject(value);
  const orderId = ticket.order_id;
  if (orderId !== null && orderId !== undefined && !Number.isInteger(orderId)) {
    throw malformed();
  }
  return {
    id: requireInteger(ticket.id),
    customer_id: requireInteger(ticket.customer_id),
    order_id: Number.isInteger(orderId) ? orderId : null,
    summary: requireString(ticket.summary),
    status: requireOneOf(ticket.status, TICKET_STATUSES),
    created_at: requireString(ticket.created_at),
  };
}

export function parseTicketList(value) {
  return requireArray(value).map(parseTicket);
}

async function requestJson(fetchImpl, url, { method = 'GET', body } = {}) {
  const headers = { Accept: 'application/json' };
  const options = { method, headers };
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetchImpl(url, options);
  } catch (cause) {
    throw new ApiError('Could not reach the server. Check your connection and try again.', {
      status: 0,
      cause,
    });
  }

  let text;
  try {
    text = await response.text();
  } catch (cause) {
    throw new ApiError('The server sent an unexpected response.', {
      status: response.status ?? 0,
      cause,
    });
  }

  if (!response.ok) {
    let detail = '';
    try {
      const parsed = JSON.parse(text);
      if (isObject(parsed) && typeof parsed.detail === 'string') detail = parsed.detail;
    } catch {
      // Non-JSON error bodies fall back to the HTTP status below.
    }
    throw new ApiError(detail || `Request failed (HTTP ${response.status}).`, {
      status: response.status,
    });
  }

  try {
    return JSON.parse(text);
  } catch (cause) {
    throw new ApiError('The server sent an unexpected response.', {
      status: response.status,
      cause,
    });
  }
}

export function createApi(fetchImpl, baseUrl = '') {
  const url = (path) => `${baseUrl}${path}`;

  return {
    async listOrders() {
      return parseOrderList(await requestJson(fetchImpl, url('/api/orders')));
    },

    async getHistory(conversationId) {
      const path = `/api/chat/${encodeURIComponent(conversationId)}`;
      return parseMessageList(await requestJson(fetchImpl, url(path)));
    },

    async sendChat(conversationId, message) {
      const data = await requestJson(fetchImpl, url('/api/chat'), {
        method: 'POST',
        body: { conversation_id: conversationId, message },
      });
      return parseChatResponse(data);
    },

    async listPendingRefunds() {
      const refunds = parseRefundList(await requestJson(fetchImpl, url('/api/admin/refunds')));
      return refunds.filter((refund) => refund.status === 'pending');
    },

    async decideRefund(refundId, decision) {
      if (decision !== 'approved' && decision !== 'rejected') {
        throw new Error('Decision must be approved or rejected.');
      }
      const path = `/api/admin/refunds/${encodeURIComponent(refundId)}`;
      const data = await requestJson(fetchImpl, url(path), {
        method: 'POST',
        body: { decision },
      });
      return parseResult(data);
    },

    async listOpenTickets() {
      const tickets = parseTicketList(await requestJson(fetchImpl, url('/api/admin/tickets')));
      return tickets.filter((ticket) => ticket.status === 'open');
    },
  };
}
