# Orchestration and review plan

## Future work

Use [the feature backlog](backlog/README.md) for new work; the phase instructions
below record the original build. Each feature requires a focused PR, review of all
commits/diffs, passing checks, then merge to `main`. Production Vercel deployment
must follow that reviewed merge. Never deploy an unmerged feature to Production.
Configure and verify the Git deployment gate through ticket QB-000.

The main Codex orchestrator owns Phase 0, integration and final PR review. It stops
after each phase to show test results. No worker starts before Phase 0 is reviewed
and committed. Phase 1 uses one isolated delegated worktree per task; workers never
merge their own PRs or change shared interfaces without reporting the need.

The runtime targets an 8 GB Mac sharing memory with T3 Code. Use hosted APIs for all
chat and embeddings. No worker may add local model downloads, PyTorch or model servers.
Avoid running unnecessary browsers, model processes or duplicate full stacks.
Start with at most two active workers at once if memory is tight, while retaining
one dedicated worktree/subagent per task. Reuse the single database for isolated tests.

## Worker allocation (Phase 1 history)

For Phase 2, the user retired DeepSeek/OpenCode from new work. Development workers
use `antigravity/gemini-helium`; the user later also authorized GPT-6.1 Sol workers,
used for SSE tests and independent reviews. Codex remains the orchestrator.
The table below records the original Phase 1 allocation. These development models
are separate from the app's hosted chat configuration.

| Task | Provider / requested model | Owned files |
|---|---|---|
| A: business services | antigravity / gemini-helium | app/services/, tests/test_services.py |
| B: RAG | opencode / opencode/deepseek-v4.1-flash-free | app/rag/, tests/test_rag.py |
| C: agent | antigravity / gemini-helium | app/agent/, tests/test_agent.py |
| D: web | opencode / opencode/deepseek-v4.1-flash-free | web/ |

Use exact catalog model IDs returned by T3 Code. If OpenCode exhausts its limit,
cancel that task and resume the same owned scope with the requested Gemini model.
If Codex exhausts its limit, stop and preserve the work for a later session. Report
unavailable providers/models instead of silently substituting an unrequested model.

## Commit and PR discipline

- Review every staged diff before committing. Run checks relevant to that commit.
- Initial supplied brief and Phase 0 foundation may be committed directly to main.
- All subsequent feature work goes through focused PRs. Workers prepare and push;
  the orchestrator reads every commit/diff, runs tests and merges only after review.
- Preserve meaningful commits with merge commits; do not squash away the requested
  history. Target at least 10 substantive commits across the finished project.
- Planned commit groups: supplied brief; runtime/config; schema/seed; contracts/CI;
  services + rules tests; ingestion + retrieval tests; tool adapter + confirmation loop;
  chat UI + admin/mock checks; API integration; evals; final setup/results documentation.
  Split each worker's scope into two focused commits where the code supports it.
- Record validation and remaining limitations in PR descriptions. Never commit secrets,
  `.env`, model caches, local environments or generated eval transcripts with private data.

## Phase checkpoints

0. Foundation tests, lint, Compose configuration and actual Compose startup/health/seed
   verification. Application functions remain explicit stubs at this point.
1. Review the four worker PRs and tests before merging. Run the combined test suite.
2. Connect API and UI; test ownership and confirmation end to end; implement 50 eval
   cases with reset-before-case isolation; report real-LLM and deterministic results
   separately; document setup, architecture, metrics and anything skipped.
