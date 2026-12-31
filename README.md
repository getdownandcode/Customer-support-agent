# QuickBite Support Agent

AI customer support for a made-up food delivery app. It answers policy questions with sources, checks and cancels orders, handles refunds and passes risky cases to a human.

## How to build it
1. Open this folder in T3 Code.
2. Give the agent this prompt:

> Read AGENTS.md and everything in docs/. Follow docs/TASKS.md. Do Phase 0 yourself and commit. Then run Phase 1 with one subagent per task. Then do Phase 2 yourself. Stop after each phase and show me test results.

If your agent can't run subagents, run each Phase 1 task in its own thread on its own git worktree.

## You need
Docker, and an API key for an LLM that supports tool calling.
