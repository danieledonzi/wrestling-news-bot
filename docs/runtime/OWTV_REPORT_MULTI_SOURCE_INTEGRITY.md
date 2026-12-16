# Report Multi-Source Integrity ? owner decision 2026-12-16

Baseline main/VPS: 03ab0216e2cdec5561c6993d99b406b60c03ad60.
Explicit owner authorization: WrestlingInc third fallback after 08:30 Europe/Rome;
preserve existing Ringside/Wrestleview priority, complete reports, ordered media,
separate weekly/special identity, deterministic paid-call-free tests.
This supersedes only the previous two-source report election (SR-01/SR-04/SR-05,
AA-01/AA-07); Menzo, Gemini routing, news budgets, retries and EKB unchanged.
Old source locks retain authority. New third-source locks require date binding
and deadline evidence. News and report publication remain separate.

Evidence: NXT 2026-12-15 source had 25 live updates; previous selector chose
only the first live article. The report-only walker now traverses article
sections and live-entry wrappers in source order; 67 paragraphs, 7 headings
and 4 social embeds on the captured complete HTML. No inline editorial images
in that source; synthetic replay verifies inline image positioning.
Live section must be marked ended; preview/quick/spoiler filtering retained.
Existing renderer keeps translation indexes and media URLs ordered.
Cena Classic 2026-12-14 is an independently scheduled special despite Raw
branding; contextual weekly mentions must not steal special identity.
Manual publication post 17056 was misreconciled as weekly Raw; reconcile
from original title and explicit date. Actual Raw post 16973 is independently
established by Simone publication history. Do not republish either.

Operational closure: offline regression tests, diff review, PR/merge,
VPS fast-forward deployment and verification; correct only affected runtime
registry rows using verified existing publication evidence, backed up first.
Recover NXT once through the existing report publisher and verify WordPress ID,
URL, report identity and ordered embed manifest. Revert via a reviewed
revert of the reform if regressions arise; never erase publication evidence.
