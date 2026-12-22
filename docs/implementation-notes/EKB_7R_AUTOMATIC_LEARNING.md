# EKB-7R automatic advisory learning
Scope: convert historical correction groups and newly ingested, sufficiently
evidenced corrections into versioned lesson hypotheses. No publication logic,
runtime prompt injection, model routing, ECM, source records or release pins are
changed. The EKB-6 lifecycle remains the authority for reviewed promotion.
The existing 3,527-observation advisory ledger is reused and must be preserved.
The worker uses a short nonblocking EKB store lock only to obtain a verified
projection, then a separate worker lock. It writes the inventory and the durable
reserved-attempt state atomically under its private learning root. The UTC monthly
budget is $4, with December 2026 bootstrap reserve $1.937837 conservatively charged;
reserved amounts remain consumed, including unknown outcomes. No SDK retries or
fallback. Input cap 10,000 bytes, output cap 600, disabled thinking; price from
canonical pricing config and conservative extra allowance. Provider usage goes
through canonical Gemini ledger. No live calls unless --paid AND explicit env
opt-in; model output is advisory only. Unknown costs/invalid responses are not
treated as free or successful. State must not be deleted/reset to free budget.
New evidence IDs change the revision, identical evidence resumes without calls.
A single sufficiently evidenced new correction can be reviewed; missing source
or other feedback remain explicit backlog for subsequent source/pair adapter
expansion rather than being misclassified. Candidate groups are hypotheses, not
gold. Model proposals are persisted in learning_state.json, and the inventory
reports status/counts. With explicit --publish-proposals the existing lifecycle
receives proposed-only records with stable lesson IDs, revision and evidence IDs.
No assessment, promotion, approval or runtime activation is automated.
Raw sources are never in runtime guidance.

Deployment: run targeted and full baseline-comparable tests on isolated worktree
before merge; verify actual commit on VPS. Confirm historical ledger is private
and complete, use existing environment key, no secret output. Run
`python -m scripts.ekb_learning --store ... --historical-ledger ... --learning-root ...`
without --paid for dry run. Verify state and idempotence; install units only after
review and approval; systemctl daemon-reload and enable --now timer. A paid smoke
is separately controlled by the approved budget. Rollback: disable --now the
learning timer only; never remove worker state or the historical ledger; existing
newsroom and EKB-5/6 remain unchanged.
