# EKB-6 — Incremental editorial knowledge

The roadmap is unchanged. EKB-6 adds supervised ingestion/lifecycle around the EKB-5 release; it does not change model routing, news authority, duplicate judgment, source material, report identity or publication gates. No model calls, new timer, network dependency or automatic rule activation is introduced.

## Sources and grain

The adapter reads only `*.audit.json`, `*.duplicate-audit.json` and `*.title.review.json` under `OWTV_EKB_REVIEW_ROOT`. It never follows filenames embedded in an audit to read other files. Operational JSONL ledgers, caches, WordPress and original audits are not written or re-imported as a second authoritative event history. Audit schemas outside this adapter remain explicitly unsupported; a new adapter requires review.

Corrections use post ID + field + exact before/after as their research identity. Explicit pair feedback preserves ordered endpoints, version metadata where supplied and the claimed decision. A screening with prior IDs is one screening, not a population of certified negatives. Nested pair dictionaries/legacy tuples, root old/new owner edits and before/after_expected title edits are supported. Intended replacements are labelled as intended, not proof of application. Withdrawal claims are a separate grain and do not imply duplicate truth. Missing identity/version evidence is not fabricated. All observations enter as `unreviewed` and have no runtime authority. Taxonomy hints only suggest existing lesson candidates; neither application claims nor an original model decision validates knowledge.

Source path, SHA-256, JSON pointer, claims and minimal normalized correction evidence are preserved. Repeated observations retain provenance without becoming extra lessons. New versions of a source append evidence; deletions do not erase history. Large excerpts are explicitly marked truncated. The adapter does not duplicate full source bodies, operational fact cards or the Quote Resolver memory.

## Store and incremental semantics

`OWTV_EKB_STORE` is an EKB-owned directory, separate from the review source and operational newsroom memories. `journal.jsonl` is append-only, sequence/hash chained and fsynced. `projection.json` is a rebuildable checkpoint, not a competing authority. Existing checkpoints anchor the verified prefix; a complete append ahead of the checkpoint is replayed after interruption. A partial/corrupt journal is not silently truncated. Unreadable derived JSON can be rebuilt from the journal; an anchor mismatch requires explicit investigation.

Each cycle hashes the small supported audit census to detect rewrites even when timestamps are reused, but parses/appends only new or changed hashes/adapter versions. Adapter-contract changes require a version bump so previously quarantined unchanged files can be reconsidered; old evidence remains immutable. Default and maximum batch: 128 changed files. Limits: 8 MiB per source, 10,000 matched files, 1,000 observations per source, 256 MiB journal. Limits/errors are explicit and fail open for the newsroom. Full bootstrap uses repeated bounded CLI passes, never a bot run. The existing runner calls `ingest_safe()` in final cleanup; original return/exception semantics are preserved. There is no separate scheduled task.

The lock is nonblocking and protects ingest/admin operations. Append precedes checkpoint; journal replay prevents duplicate ingest after a checkpoint failure. The runtime reads only a small control manifest, not the journal/corpus at every prompt. Store permissions and the existing authorized operator are the trust boundary: checksums establish integrity, not a cryptographic signature proving an owner's identity.

## Supervised lifecycle

Use `python scripts/editorial_knowledge.py --store STORE COMMAND` in an authorized environment. The CLI has no model or WordPress path.

- `ingest --source REVIEW_ROOT [--max-files 128]`: source census and unvalidated observations.
- `verify` / `inspect`: verified journal summary / proposed knowledge records.
- `propose --input RECORD.json`: stable EKB lesson/revision, principle, scope, risk, existing evidence IDs and explicit historical or synthetic counterexamples. Unknown authority/activation fields are rejected. Revision numbers advance; a revision cannot overwrite an existing proposal or registered release unit.
- `review --proposal ID@REV --record-hash HASH --input ASSESSMENT.json`: independent Work/owner assessment, reviewer/method/reason/policy reference, exact evidence list, counterexamples checked and decision `validated_offline`, `rejected` or `pending_owner`. A historical agent/model verdict is not accepted as that authority.
- `promote --proposal ID@REV --record-hash HASH --review-hash HASH --authority-ref REF`: exact-version approval creates a **staged release input**, not runtime guidance. The journal is authoritative; `recover` can reconstruct this view after interruption. Promoted revisions are frozen. Actual use still requires the existing reviewed release/pin/deploy process.
- `register-release --input config/ekb/release_v1.json --expected-hash HASH --authority-ref REF`: register an already reviewed release's identity for controlled revocation. Registration alone cannot replace the EKB-5 pinned file or approve its runtime hash.
- `revoke` / `restore --release-hash HASH --target EKB-B-0003@1` (or `*`) `--authority-ref REF --reason TEXT`: explicit suppression/restoration of the exact EKB release/unit. Restore requires a fresh authority reference, distinct from the original release and revocation references. These commands do not change ECM.
- `recover`: rebuild derived views from a fully verified journal. It does not repair corrupted immutable evidence or undo a recorded revocation.

Proposal example: `{ "lesson_id":"EKB-B-0099", "revision":1, "principle":"Context before substitution", "scope":"local translation", "risk":"blind substitutions", "evidence_refs":["EKB-O-..."], "counterexamples":[{"kind":"synthetic","text":"football match","expected":"partita di calcio"}] }`.

Assessment example: `{ "authority":"work_offline_review", "decision":"validated_offline", "reviewer":"review reference", "method":"original source and normative-contract comparison", "reason":"bounded opportunity supported", "policy_reference":"BT-02", "evidence_refs":["EKB-O-..."], "counterexamples_checked":true }`.

These are operator attestations, not an automatic semantic judge or a demand that the owner review every row. Work can prepare the evidence and assessments; genuinely new editorial authority still requires the appropriate owner decision.

## Runtime revocation and activation

EKB-5 exact hash approval remains required. EKB-6 adds four variables:

```text
OWTV_EKB_INGEST_ENABLED=true
OWTV_EKB_REVIEW_ROOT=/home/opc/owtv-publication-review
OWTV_EKB_STORE=/home/opc/owtv-editorial-knowledge
OWTV_EKB_CONTROL_ENABLED=true
```

Register the existing EKB-5 release, bootstrap, verify/recover views and test before enabling controls. Source ingest does not write control decisions. Explicit control operations create `controls.pending` before the journal append, update the projection/manifest atomically, then remove the sentinel. During an incomplete operation, missing/corrupt control manifest, or unknown registered release, EKB enrichment is unavailable and ECM remains in force. `recover` replays the persisted decision; it does not infer a grant. In-flight prompts retain their snapshot as in EKB-4.

The dispatch diagnostic includes `governance_sha256` and matched `revoked_ids`. Revocations do not become false `no_match` results. A new approved release still needs a new compatible code pin; no background learner can install it.

## Rollback and scope

Disable `OWTV_EKB_INGEST_ENABLED` to stop ingest. **Keep control enforcement enabled** so this does not restore revoked guidance. For an unavailable control plane, disable EKB-5 enrichment explicitly if authorized; ECM and existing operational fail-closed gates remain. Never delete the journal or restore caches to roll back EKB. Back up/investigate immutable journal corruption instead of truncating it automatically.

Tests use isolated directories, denied transports and fake administrative approvals. Verify deployment commit, runtime Python, code compilation, bounded real-audit bootstrap and its second no-op pass, existing release registration, actual installed reader, timer/working-tree safety, and lifecycle faults before closure. Do not start the bot or make a paid provider call for acceptance. EKB-7 provider benchmarks are separate and unauthorized by this phase.
