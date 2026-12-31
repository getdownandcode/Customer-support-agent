# Architecture

Browser -> FastAPI -> agent loop -> tools -> services -> Postgres

## Layout
    app/main.py, config.py, db.py, models.py, schemas.py
    app/services/    orders.py, refunds.py, tickets.py
    app/rag/         ingest.py, search.py
    app/agent/       loop.py, tools.py, llm.py, prompt.py
    app/api/         chat.py, orders.py, admin.py
    web/             index.html, admin.html, app.js, styles.css
    scripts/seed.py
    evals/           cases.jsonl, run.py
    tests/

## Tables
- customers(id, name)
- orders(id, customer_id, restaurant, status, delivery_fee, total, placed_at, eta, delivered_at)
  - status: placed, preparing, on_the_way, delivered, cancelled
- order_items(id, order_id, name, price, qty)
- refunds(id, order_id, amount, reason, status, created_at)
  - status: approved, pending, rejected
- tickets(id, customer_id, order_id, summary, status, created_at)
- messages(id, conversation_id, customer_id, role, content, meta_json, created_at)
- doc_chunks(id, source, section, content, embedding_model, embedding vector(384))

## Interfaces
    search_docs(query, k=4) -> list[{source, section, content, score}]
    list_orders(customer_id) -> list[Order]
    get_order(customer_id, order_id) -> Order
    cancel_order(customer_id, order_id) -> Result
    request_refund(customer_id, order_id, reason, item_ids=[]) -> Result
    create_ticket(customer_id, summary, order_id=None) -> Ticket
    run_agent(customer_id, conversation_id, message) -> {reply, sources, actions}

`reason`: missing, wrong, damaged, cold, late, not_arrived.
`Result`: {ok, message, data}.

## API
- POST /api/chat {conversation_id, message} -> {reply, sources, actions}
- GET /api/chat/{conversation_id}
- GET /api/orders
- GET /api/admin/refunds, POST /api/admin/refunds/{id} {decision}
- GET /api/admin/tickets

## Agent
- Tools are the functions above except run_agent. `customer_id` is added by the server, never by the model.
- Max 5 tool calls per turn, then raise a ticket.
- Cancel and refund need a confirmation from the user in an earlier turn. Enforce this in code by storing the pending action.
- Tool errors go back to the model as a Result, not as a crash.

## RAG
Split policies by `##` heading. Use a hosted embedding API with 384-dimensional
vectors; default to Gemini `gemini-embedding-001`. Return the top 4 chunks. This
replaces the original local BGE model per the user's 8 GB Mac constraint. No local
model dependencies or downloads. See `CONTRACTS.md` for the embedding HTTP contract.
