# Build plan

## Phase 0: foundation (main agent, not parallel)
Docker Compose, config, models, schemas, function stubs for every interface, and seed.py.

Seed times are relative to now, so the demo never expires. seed.py also resets data.

| Order | Customer | State |
|---|---|---|
| 1001 | 1 | on_the_way, 40 min past ETA |
| 1002 | 1 | preparing |
| 1003 | 1 | placed (newest) |
| 1004 | 1 | delivered 1 hour ago, items of Rs 180 and Rs 450 |
| 1005 | 1 | delivered 3 days ago |
| 2001 | 2 | delivered, for access tests |

## Phase 1: parallel
| Task | Owns | Done when |
|---|---|---|
| A. Business services | app/services/, tests/test_services.py | Every rule in PRD.md has a test |
| B. RAG | app/rag/, tests/test_rag.py | Each policy topic retrieves the right section |
| C. Agent | app/agent/, tests/test_agent.py | Works against stubs with a fake LLM |
| D. Web UI | web/ | Works against mocked API responses |

## Phase 2: join (main agent)
1. Write app/api/ and connect everything.
2. Run the sample questions end to end.
3. Build the evals in EVALS.md and fix failures.
4. Finish README with setup, a diagram and eval results.
