const ORDER_STATUSES = new Set([
  'placed',
  'preparing',
  'on_the_way',
  'delivered',
  'cancelled',
]);
const REFUND_STATUSES = new Set(['approved', 'pending', 'rejected']);
const TICKET_STATUSES = new Set(['open', 'closed']);
const AUTH_ROLES = new Set(['customer', 'staff']);
const NOTIFICATION_KINDS = new Set(['refund_reviewed', 'ticket_reply', 'ticket_resolved']);
const REQUEST_KINDS = new Set(['refund', 'ticket']);
const VALID_LOGIN_URL = '/auth/login';

export class ApiError extends Error {
  constructor(message, { status = 0, retryAfter = null, ambiguous = false, cause } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.retryAfter = Number.isInteger(retryAfter) && retryAfter >= 0 ? retryAfter : null;
    this.ambiguous = Boolean(ambiguous);
    this.cause = cause;
  }
}

function malformed({ status = 0, ambiguous = false } = {}) {
  return new ApiError('The server sent an unexpected response.', { status, ambiguous });
}

// A successful HTTP status may mean a write was committed even if its body is unusable.
function parseCommitted(value, parse) {
  try { return parse(value); }
  catch (cause) { throw new ApiError('The server sent an unexpected response.', {
    status: 200, ambiguous: true, cause,
  }); }
}

function isObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function requireObject(value, options) {
  if (!isObject(value)) throw malformed(options);
  return value;
}

function requireString(value, options) {
  if (typeof value !== 'string') throw malformed(options);
  return value;
}

function requireInteger(value, { min = 0, ...options } = {}) {
  if (!Number.isInteger(value) || value < min) throw malformed(options);
  return value;
}

function requireNullableString(value, options) {
  if (value !== null && typeof value !== 'string') throw malformed(options);
  return value;
}

function requireOneOf(value, allowed, options) {
  if (typeof value !== 'string' || !allowed.has(value)) throw malformed(options);
  return value;
}

function requireArray(value, options) {
  if (!Array.isArray(value)) throw malformed(options);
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

export function parseSource(value, options) {
  const source = requireObject(value, options);
  if (typeof source.score !== 'number' || !Number.isFinite(source.score)) throw malformed(options);
  return {
    source: requireString(source.source, options),
    section: requireString(source.section, options),
    content: requireString(source.content, options),
    score: source.score,
  };
}

export function parseAction(value, options) {
  const action = requireObject(value, options);
  return { tool: requireString(action.tool, options), result: parseResult(action.result, options) };
}

function requireBoolean(value, options) {
  if (typeof value !== 'boolean') throw malformed(options);
  return value;
}

export function parseResult(value, options) {
  const result = requireObject(value, options);
  return {
    ok: requireBoolean(result.ok, options),
    message: requireString(result.message, options),
    data: requireObject(result.data, options),
  };
}

const REFUND_REASONS = new Set(['missing', 'wrong', 'damaged', 'cold', 'late', 'not_arrived']);

export function parseRefundPreview(value) {
  const data = requireObject(value);
  const outcome = requireOneOf(data.outcome, new Set(['eligible', 'handoff', 'ineligible']));
  const amount = data.amount === null ? null : requireInteger(data.amount, { min: 1 });
  const status = data.refund_status === null ? null :
    requireOneOf(data.refund_status, new Set(['approved', 'pending']));
  let proposal = null;
  if (data.proposal !== null) {
    const raw = requireObject(data.proposal);
    const token = requireString(raw.token);
    const expires = requireString(raw.expires_at);
    if (!/^[A-Za-z0-9_-]{43}$/.test(token) || !Number.isFinite(Date.parse(expires))) {
      throw malformed();
    }
    proposal = { token, expires_at: expires };
  }
  if ((outcome === 'ineligible') !== (proposal === null) ||
      (outcome === 'eligible' ? amount === null || status === null : amount !== null || status !== null)) {
    throw malformed();
  }
  return {
    order_id: requireInteger(data.order_id, { min: 1 }),
    reason: requireOneOf(data.reason, REFUND_REASONS),
    item_ids: requireArray(data.item_ids).map((id) => requireInteger(id, { min: 1 })),
    outcome, amount, refund_status: status, proposal,
    message: requireString(data.message),
  };
}

export function parseRefundConfirm(value) {
  const data = requireObject(value);
  if (data.proposal_status !== 'consumed') throw malformed();
  const result = parseResult(data.result);
  requireInteger(result.data.order_id, { min: 1 });
  if (result.ok) {
    requireInteger(result.data.refund_id, { min: 1 });
    requireInteger(result.data.amount, { min: 1 });
    requireOneOf(result.data.refund_status, new Set(['approved', 'pending']));
  } else {
    if (result.data.handoff !== true) throw malformed();
    requireInteger(result.data.ticket_id, { min: 1 });
  }
  return { proposal_status: 'consumed', replayed: requireBoolean(data.replayed), result };
}

export function parseChatResponse(value, options) {
  const response = requireObject(value, options);
  return {
    reply: requireString(response.reply, options),
    ...(response.pending_action_id === undefined ? {} : { pending_action_id:
      response.pending_action_id === null ? null : requireInteger(response.pending_action_id, { min: 1, ...options }) }),
    sources: requireArray(response.sources, options).map((item) => parseSource(item, options)),
    actions: requireArray(response.actions, options).map((item) => parseAction(item, options)),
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

function parseTicketReply(value) {
  const reply = requireObject(value);
  return {
    id: requireInteger(reply.id, { min: 1 }),
    author_type: requireOneOf(reply.author_type, new Set(['staff', 'customer'])),
    body: requireString(reply.body),
    created_at: requireString(reply.created_at),
  };
}

function parseTicketMessage(value) {
  const reply = parseTicketReply(value);
  const message = value;
  return {
    ...reply,
    ticket_id: requireInteger(message.ticket_id, { min: 1 }),
    author_staff_id: message.author_staff_id === null ?
      null : requireInteger(message.author_staff_id, { min: 1 }),
    authored_by_me: message.authored_by_me === true,
    visibility: requireOneOf(message.visibility, new Set(['public', 'private'])),
  };
}

export function parseInboxTicket(value) {
  const ticket = requireObject(value);
  return {
    id: requireInteger(ticket.id, { min: 1 }),
    customer_id: requireInteger(ticket.customer_id, { min: 1 }),
    customer_name: requireString(ticket.customer_name),
    order_id: ticket.order_id === null ? null : requireInteger(ticket.order_id, { min: 1 }),
    summary: requireString(ticket.summary),
    status: requireOneOf(ticket.status, TICKET_STATUSES),
    created_at: requireString(ticket.created_at),
    origin_conversation_id: requireNullableString(ticket.origin_conversation_id),
    legacy_context: requireBoolean(ticket.legacy_context),
    assigned_identity_id: ticket.assigned_identity_id === null ?
      null : requireInteger(ticket.assigned_identity_id, { min: 1 }),
    assigned_at: requireNullableString(ticket.assigned_at),
    assigned_to_me: requireBoolean(ticket.assigned_to_me),
  };
}

export function parseInboxTicketDetail(value) {
  const ticket = parseInboxTicket(value);
  const row = value;
  return {
    ...ticket,
    order: row.order === null ? null : parseOrder(row.order),
    conversation_messages: requireArray(row.conversation_messages).map((item) => {
      const message = requireObject(item);
      return {
        id: requireInteger(message.id, { min: 1 }),
        role: requireString(message.role),
        content: requireString(message.content),
        created_at: requireString(message.created_at),
      };
    }),
    thread: requireArray(row.thread).map(parseTicketMessage),
  };
}

function parseAuthCustomer(value) {
  if (value === null) return null;
  const customer = requireObject(value);
  return {
    id: requireInteger(customer.id),
    name: requireString(customer.name),
  };
}

function parseCsrfToken(value) {
  if (value === null) return null;
  const token = requireString(value);
  if (!token.trim() || /[\r\n]/.test(token)) throw malformed();
  return token;
}

export function parseAuthMe(value) {
  const data = requireObject(value);
  const authenticated = requireBoolean(data.authenticated);
  const localDemo = requireBoolean(data.local_demo);
  const role = data.role === null ? null : requireOneOf(data.role, AUTH_ROLES);
  const customer = parseAuthCustomer(data.customer);
  const csrfToken = parseCsrfToken(data.csrf_token);
  const loginUrl = requireString(data.login_url);
  if (loginUrl !== VALID_LOGIN_URL) throw malformed();
  const authConfigured = requireBoolean(data.auth_configured);

  if (!authenticated) {
    if (localDemo || role !== null || customer !== null || csrfToken !== null) {
      throw malformed();
    }
  } else {
    if (role === null) throw malformed();
    if (role === 'customer' && customer === null) throw malformed();
    if (localDemo && csrfToken !== null) throw malformed();
    if (!localDemo && csrfToken === null) throw malformed();
  }

  return {
    authenticated,
    local_demo: localDemo,
    role,
    customer,
    csrf_token: csrfToken,
    login_url: loginUrl,
    auth_configured: authConfigured,
  };
}

export function parseLogoutResponse(value) {
  const data = requireObject(value);
  return { ok: requireBoolean(data.ok) };
}

function parseRetryAfterHeader(headers) {
  if (!headers || typeof headers.get !== 'function') return null;
  const raw = headers.get('retry-after');
  if (!raw) return null;
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const parsed = Number.parseInt(trimmed, 10);
  return Number.isInteger(parsed) && parsed >= 0 ? parsed : null;
}

function parseHttpErrorBody(text, status, headers) {
  let detail = '';
  let retryAfter = parseRetryAfterHeader(headers);
  try {
    const parsed = JSON.parse(text);
    if (isObject(parsed)) {
      if (typeof parsed.detail === 'string') detail = parsed.detail;
      if (Number.isInteger(parsed.retry_after) && parsed.retry_after >= 0) {
        retryAfter = parsed.retry_after;
      }
    }
  } catch {
    // Non-JSON error bodies fall back to the HTTP status below.
  }
  return new ApiError(detail || `Request failed (HTTP ${status}).`, {
    status,
    retryAfter,
    ambiguous: false,
  });
}

function isEventStreamContentType(response) {
  const raw = response?.headers?.get?.('content-type') || '';
  const mediaType = raw.split(';', 1)[0].trim().toLowerCase();
  return mediaType === 'text/event-stream';
}

function parseJsonStrict(raw, options) {
  try {
    return JSON.parse(raw);
  } catch (cause) {
    throw new ApiError('The server sent an unexpected response.', {
      status: options?.status ?? 0,
      ambiguous: options?.ambiguous ?? true,
      cause,
    });
  }
}

export function createSseParser(onEvent) {
  let buffer = '';
  let eventType = '';
  let dataLines = [];
  let hasField = false;
  let pendingCarriageReturn = false;
  let sawFirstChunk = false;

  const dispatch = () => {
    if (!hasField && dataLines.length === 0) return;
    const type = eventType || 'message';
    const data = dataLines.join('\n');
    eventType = '';
    dataLines = [];
    hasField = false;
    onEvent({ event: type, data });
  };

  const processLine = (line) => {
    if (line === '') {
      dispatch();
      return;
    }
    if (line.startsWith(':')) {
      // Comment / keep-alive heartbeat.
      return;
    }
    const colonIndex = line.indexOf(':');
    const field = colonIndex === -1 ? line : line.slice(0, colonIndex);
    let value = colonIndex === -1 ? '' : line.slice(colonIndex + 1);
    if (value.startsWith(' ')) value = value.slice(1);

    if (field === 'event') {
      eventType = value;
      hasField = true;
    } else if (field === 'data') {
      dataLines.push(value);
      hasField = true;
    }
    // Unknown fields (id, retry, etc.) are intentionally ignored.
  };

  return {
    push(chunk) {
      if (!chunk) return;
      let text = chunk;
      if (!sawFirstChunk) {
        sawFirstChunk = true;
        if (text.startsWith('\uFEFF')) text = text.slice(1);
      }
      if (pendingCarriageReturn) {
        pendingCarriageReturn = false;
        text = text.startsWith('\n') ? `\n${text.slice(1)}` : `\n${text}`;
      }
      if (!text) return;

      if (text.endsWith('\r')) {
        pendingCarriageReturn = true;
        text = text.slice(0, -1);
      }

      buffer += text.replace(/\r\n/g, '\n').replace(/\r/g, '\n');

      let newlineIndex;
      while ((newlineIndex = buffer.indexOf('\n')) !== -1) {
        const line = buffer.slice(0, newlineIndex);
        buffer = buffer.slice(newlineIndex + 1);
        processLine(line);
      }
    },
    finish() {
      if (pendingCarriageReturn) {
        pendingCarriageReturn = false;
        processLine(buffer);
        buffer = '';
      }
      const hasTrailingIncomplete =
        buffer.length > 0 || hasField || dataLines.length > 0;
      return { hasTrailingIncomplete };
    },
  };
}

async function cancelReaderSafely(reader) {
  try {
    await reader.cancel();
  } catch {
    // Preserve the primary error when cancelling an already-failed stream.
  }
}

export async function consumeChatSseResponse(response, { onStatus } = {}) {
  const statusCode = response.status ?? 200;
  if (!isEventStreamContentType(response) || !response.body || typeof response.body.getReader !== 'function') {
    throw malformed({ status: statusCode, ambiguous: true });
  }

  let terminalResult = null;
  let terminalError = null;
  let protocolError = null;
  let reachedEof = false;

  const handleEvent = ({ event, data }) => {
    if (protocolError) return;
    if (event === 'status') {
      if (terminalResult || terminalError) {
        protocolError = malformed({ status: statusCode, ambiguous: true });
        return;
      }
      const payload = parseJsonStrict(data, { status: statusCode, ambiguous: true });
      const obj = requireObject(payload, { status: statusCode, ambiguous: true });
      const message = requireString(obj.message, { status: statusCode, ambiguous: true });
      if (typeof onStatus === 'function') onStatus(message);
      return;
    }

    if (event === 'result') {
      if (terminalResult || terminalError) {
        protocolError = malformed({ status: statusCode, ambiguous: true });
        return;
      }
      const payload = parseJsonStrict(data, { status: statusCode, ambiguous: true });
      terminalResult = parseChatResponse(payload, { status: statusCode, ambiguous: true });
      return;
    }

    if (event === 'error') {
      if (terminalResult || terminalError) {
        protocolError = malformed({ status: statusCode, ambiguous: true });
        return;
      }
      const payload = parseJsonStrict(data, { status: statusCode, ambiguous: true });
      const obj = requireObject(payload, { status: statusCode, ambiguous: true });
      const detail = requireString(obj.detail, { status: statusCode, ambiguous: true });
      const errorStatus = requireInteger(obj.status, { min: 0, status: statusCode, ambiguous: true });
      let retryAfter = null;
      if (obj.retry_after !== undefined && obj.retry_after !== null) {
        retryAfter = requireInteger(obj.retry_after, { min: 0, status: statusCode, ambiguous: true });
      }
      terminalError = new ApiError(detail || 'Support chat failed. Please try again.', {
        status: errorStatus,
        retryAfter,
        ambiguous: false,
      });
    }
  };

  const parser = createSseParser((evt) => {
    try {
      handleEvent(evt);
    } catch (error) {
      protocolError = error;
    }
  });

  const decoder = new TextDecoder('utf-8');
  const reader = response.body.getReader();

  try {
    while (true) {
      let chunk;
      try {
        chunk = await reader.read();
      } catch (cause) {
        // If a valid committed result already arrived before socket teardown, honor it.
        if (terminalResult && !protocolError) return terminalResult;
        if (terminalError && !protocolError) throw terminalError;
        throw new ApiError('The connection ended before the reply finished.', {
          status: 0,
          ambiguous: true,
          cause,
        });
      }

      if (chunk.done) {
        reachedEof = true;
        break;
      }

      let decoded;
      try {
        decoded = decoder.decode(chunk.value, { stream: true });
      } catch (cause) {
        if (terminalResult && !protocolError) return terminalResult;
        throw new ApiError('The server sent an unexpected response.', {
          status: statusCode,
          ambiguous: true,
          cause,
        });
      }

      parser.push(decoded);
      if (protocolError) throw protocolError;
    }

    const tail = decoder.decode();
    if (tail) parser.push(tail);
    if (protocolError) throw protocolError;

    const { hasTrailingIncomplete } = parser.finish();
    if (protocolError) throw protocolError;

    if (terminalResult) return terminalResult;
    if (terminalError) throw terminalError;

    if (hasTrailingIncomplete) {
      throw new ApiError('The connection ended before the reply finished.', {
        status: 0,
        ambiguous: true,
      });
    }
    throw new ApiError('The connection ended before the reply finished.', {
      status: 0,
      ambiguous: true,
    });
  } finally {
    if (!reachedEof) await cancelReaderSafely(reader);
    try {
      reader.releaseLock();
    } catch {
      // Lock may already be released after cancellation.
    }
  }
}

function isUnsafeMethod(method) {
  const upper = String(method || 'GET').toUpperCase();
  return upper !== 'GET' && upper !== 'HEAD' && upper !== 'OPTIONS';
}

function applyCsrfHeader(headers, method, csrfToken) {
  if (isUnsafeMethod(method) && typeof csrfToken === 'string' && csrfToken.length > 0) {
    headers['X-CSRF-Token'] = csrfToken;
  }
}

async function requestJson(
  fetchImpl,
  url,
  { method = 'GET', body, cache, csrfToken = null, onUnauthorized, bindSession = false } = {}
) {
  const headers = { Accept: 'application/json' };
  applyCsrfHeader(headers, bindSession ? 'POST' : method, csrfToken);
  const options = { method, headers };
  if (cache) options.cache = cache;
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
      ambiguous: method === 'POST',
      cause,
    });
  }

  let text;
  try {
    text = await response.text();
  } catch (cause) {
    throw new ApiError('The server sent an unexpected response.', {
      status: response.status ?? 0,
      ambiguous: method === 'POST',
      cause,
    });
  }

  if (!response.ok) {
    const error = parseHttpErrorBody(text, response.status, response.headers);
    if (error.status === 401 && typeof onUnauthorized === 'function') {
      error.sessionExpired = onUnauthorized() === true;
    }
    throw error;
  }

  try {
    return JSON.parse(text);
  } catch (cause) {
    throw new ApiError('The server sent an unexpected response.', {
      status: response.status,
      ambiguous: method === 'POST',
      cause,
    });
  }
}

export function parseRequestSummary(value) {
  const row = requireObject(value);
  const kind = requireOneOf(row.kind, new Set(['refund', 'ticket']));
  return {
    kind,
    id: requireInteger(row.id, { min: 1 }),
    order_id: row.order_id === null ? null : requireInteger(row.order_id, { min: 1 }),
    amount: row.amount === null ? null : requireInteger(row.amount),
    reason: requireString(row.reason),
    status: requireOneOf(row.status, kind === 'refund' ? REFUND_STATUSES : TICKET_STATUSES),
    created_at: requireString(row.created_at),
  };
}

export function parseRequestPage(value) {
  const page = requireObject(value);
  return { items: requireArray(page.items).map(parseRequestSummary),
    next_cursor: requireNullableString(page.next_cursor) };
}

export function parseRequestDetail(value) {
  const row = requireObject(value);
  return { ...parseRequestSummary(row), legacy_history: requireBoolean(row.legacy_history),
    events: requireArray(row.events).map((value) => {
      const event = requireObject(value);
      return { id: requireInteger(event.id, { min: 1 }),
        kind: requireOneOf(event.kind, new Set(['created', 'reviewed', 'closed', 'reopened'])),
        status: requireOneOf(event.status, row.kind === 'refund' ? REFUND_STATUSES : TICKET_STATUSES),
        customer_message: requireString(event.customer_message),
        created_at: requireString(event.created_at) };
    }),
    replies: row.replies === undefined ? [] :
      requireArray(row.replies).map(parseTicketReply) };
}

export function createApi(fetchImpl, baseUrl = '') {
  const url = (path) => `${baseUrl}${path}`;
  let csrfToken = null;
  let authGeneration = 0;
  const clearAuth = () => {
    authGeneration += 1;
    csrfToken = null;
  };
  const json = (path, options = {}) => {
    const generation = authGeneration;
    return requestJson(fetchImpl, url(path), {
      ...options, csrfToken,
      onUnauthorized: () => {
        if (generation !== authGeneration) return false;
        clearAuth();
        return true;
      },
    });
  };

  function staffTicketPath(id, suffix = '') {
    if (!Number.isSafeInteger(id) || id < 1) throw malformed();
    return `/api/admin/support/tickets/${id}${suffix}`;
  }
  async function ticketCommand(id, suffix, body) {
    const data = await json(staffTicketPath(id, suffix), { method: 'POST', cache: 'no-store', body });
    return parseResult(data);
  }

  // An intermediary can time out after the ticket write committed. Unlike validation
  // or authorization failures, an upstream error is not evidence of a rollback.
  async function postTicketMessage(path, body, parse) {
    try {
      return parseCommitted(await json(path, { method: 'POST', cache: 'no-store', body: { body } }), parse);
    } catch (e) {
      if (e instanceof ApiError && [502, 503, 504].includes(e.status)) e.ambiguous = true;
      throw e;
    }
  }

  return {
    clearAuth,

    async getMe() {
      const generation = ++authGeneration;
      try {
        const auth = parseAuthMe(await json('/api/auth/me', { cache: 'no-store' }));
        if (generation === authGeneration) csrfToken = auth.csrf_token;
        return auth;
      } catch (error) {
        if (generation === authGeneration) clearAuth();
        throw error;
      }
    },

    async logout() {
      const generation = authGeneration;
      const result = parseLogoutResponse(await json('/api/auth/logout', { method: 'POST' }));
      if (result.ok && generation === authGeneration) clearAuth();
      return result;
    },

    async getShowcase() {
      const row = requireObject(await json('/api/orders/showcase', { cache: 'no-store', bindSession: true }));
      return { eligible: requireBoolean(row.eligible) };
    },

    async loadShowcase() {
      const row = requireObject(await json('/api/orders/showcase', { method: 'POST', cache: 'no-store' }));
      if (row.ok !== true) throw malformed({ ambiguous: true });
      return { ok: true };
    },

    async listOrders() {
      return parseOrderList(await json('/api/orders', { cache: 'no-store', bindSession: true }));
    },

    async listNotifications({ cursor = null } = {}) {
      const query = new URLSearchParams({ limit: '20' });
      if (cursor) query.set('cursor', cursor);
      const page = requireObject(await json(`/api/notifications?${query}`, { cache: 'no-store', bindSession: true }));
      return { items: requireArray(page.items).map((entry) => {
        const row = requireObject(entry);
        return { id: requireInteger(row.id, { min: 1 }),
          kind: requireOneOf(row.kind, NOTIFICATION_KINDS),
          request_kind: requireOneOf(row.request_kind, REQUEST_KINDS),
          request_id: requireInteger(row.request_id, { min: 1 }), message: requireString(row.message),
          created_at: requireString(row.created_at), read_at: requireNullableString(row.read_at) };
      }), next_cursor: requireNullableString(page.next_cursor), unread_count: requireInteger(page.unread_count) };
    },

    async markNotificationRead(id) {
      if (!Number.isSafeInteger(id) || id < 1) throw malformed();
      const row = requireObject(await json(`/api/notifications/${id}/read`, { method: 'POST', cache: 'no-store' }));
      if (row.id !== id) throw malformed({ ambiguous: true });
      return { id, read_at: requireString(row.read_at), unread_count: requireInteger(row.unread_count) };
    },

    async listRequests({ cursor = null, kind = null, status = null } = {}) {
      const query = new URLSearchParams();
      if (cursor) query.set('cursor', cursor);
      if (kind) query.set('kind', kind);
      if (status) query.set('status', status);
      const suffix = query.size ? `?${query}` : '';
      return parseRequestPage(await json(`/api/requests${suffix}`, { cache: 'no-store', bindSession: true }));
    },

    async getRequest(kind, id) {
      if (!['refund', 'ticket'].includes(kind) || !Number.isSafeInteger(id) || id < 1) throw malformed();
      return parseRequestDetail(await json(`/api/requests/${kind}/${id}`, { cache: 'no-store', bindSession: true }));
    },

    async replyToTicket(ticketId, body) {
      if (!Number.isSafeInteger(ticketId) || ticketId < 1) throw malformed();
      return postTicketMessage(`/api/requests/ticket/${ticketId}/replies`, body, parseTicketReply);
    },

    async previewRefund({ order_id, reason, item_ids }) {
      return parseRefundPreview(await json('/api/refunds/preview', {
        method: 'POST', cache: 'no-store', body: { order_id, reason, item_ids },
      }));
    },

    async confirmRefund(proposalToken) {
      const data = await json('/api/refunds/confirm', {
        method: 'POST', cache: 'no-store', body: { proposal_token: proposalToken },
      });
      return parseCommitted(data, parseRefundConfirm);
    },

    async getHistory(conversationId) {
      const path = `/api/chat/${encodeURIComponent(conversationId)}`;
      return parseMessageList(await json(path, { cache: 'no-store', bindSession: true }));
    },

    async sendChat(conversationId, message, { pendingActionId } = {}) {
      const data = await json('/api/chat', {
        method: 'POST',
        body: { conversation_id: conversationId, message, ...(pendingActionId == null ? {} : { pending_action_id: pendingActionId }) },
      });
      return parseChatResponse(data);
    },

    async streamChat(conversationId, message, { onStatus, signal, pendingActionId } = {}) {
      const generation = authGeneration;
      const headers = {
        Accept: 'text/event-stream',
        'Content-Type': 'application/json',
      };
      applyCsrfHeader(headers, 'POST', csrfToken);
      const options = {
        method: 'POST',
        headers,
        body: JSON.stringify({ conversation_id: conversationId, message, ...(pendingActionId == null ? {} : { pending_action_id: pendingActionId }) }),
      };
      if (signal) options.signal = signal;

      let response;
      try {
        response = await fetchImpl(url('/api/chat/stream'), options);
      } catch (cause) {
        throw new ApiError('Could not reach the server. Check your connection and try again.', {
          status: 0,
          ambiguous: true,
          cause,
        });
      }

      if (!response.ok) {
        let text = '';
        try {
          text = await response.text();
        } catch {
          text = '';
        }
        const error = parseHttpErrorBody(text, response.status, response.headers);
        // A gateway response can replace the stream after the server committed.
        // Reconcile history rather than enabling a duplicate write.
        if ([502, 503, 504].includes(error.status)) error.ambiguous = true;
        if (error.status === 401 && generation === authGeneration) clearAuth();
        throw error;
      }

      try {
        return await consumeChatSseResponse(response, { onStatus });
      } catch (error) {
        if (error instanceof ApiError && error.status === 401 && generation === authGeneration) clearAuth();
        throw error;
      }
    },

    async listPendingRefunds() {
      const refunds = parseRefundList(await json('/api/admin/refunds'));
      return refunds.filter((refund) => refund.status === 'pending');
    },

    async decideRefund(refundId, decision) {
      if (decision !== 'approved' && decision !== 'rejected') {
        throw new Error('Decision must be approved or rejected.');
      }
      const path = `/api/admin/refunds/${encodeURIComponent(refundId)}`;
      const data = await json(path, {
        method: 'POST',
        body: { decision },
      });
      return parseResult(data);
    },

    async listOpenTickets() {
      const tickets = parseTicketList(await json('/api/admin/tickets'));
      return tickets.filter((ticket) => ticket.status === 'open');
    },

    async listInboxTickets({ status = 'open', assignment = 'all', orderId = null, customerId = null, beforeId = null } = {}) {
      const query = new URLSearchParams({ status, assignment });
      if (beforeId !== null) query.set('before_id', String(beforeId));
      if (orderId !== null) query.set('order_id', String(orderId));
      if (customerId !== null) query.set('customer_id', String(customerId));
      const data = await json(`/api/admin/support/tickets?${query}`, { cache: 'no-store' });
      return requireArray(data).map(parseInboxTicket);
    },

    async getInboxTicket(ticketId) {
      return parseInboxTicketDetail(await json(staffTicketPath(ticketId), { cache: 'no-store' }));
    },

    claimTicket(ticketId) { return ticketCommand(ticketId, '/claim'); },
    resolveTicket(ticketId) { return ticketCommand(ticketId, '/resolve'); },
    reopenTicket(ticketId) { return ticketCommand(ticketId, '/reopen'); },
    async assignTicket(ticketId, identityId) {
      if (!Number.isSafeInteger(identityId) || identityId < 1) throw malformed();
      return ticketCommand(ticketId, '/assign', { identity_id: identityId });
    },

    async replyTicket(ticketId, body) {
      return postTicketMessage(staffTicketPath(ticketId, '/replies'), body, parseResult);
    },
    async noteTicket(ticketId, body) {
      return postTicketMessage(staffTicketPath(ticketId, '/notes'), body, parseResult);
    },

    async summarizeTicket(ticketId) {
      const data = requireObject(await json(staffTicketPath(ticketId, '/summary'), { method: 'POST', cache: 'no-store' }));
      return {
        summary: requireString(data.summary),
        generated: requireBoolean(data.generated),
        label: requireString(data.label),
      };
    },
  };
}
