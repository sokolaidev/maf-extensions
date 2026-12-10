# Prompt qualification access result: 10 December 2026

The [subsequent Decision-1.1 run with an inference-authorized identity](prompt-qualification-decision-2026-12-10.md) completed all four operations on fresh held-out cases. This report retains the earlier GitHub identity's access result.

**Decision: keep prompt enforcement off for summary, fold, merge and both harder-rewrite attempts.** The live attempt was blocked by the configured identity's inference permissions. It produced no successful Decision-1.1 response and therefore no prompt-judge quality result. Jev remains untested because an existing connection reference was not available. Neither #3314 nor #2777 is complete.

## Scope and retained configuration

The attempt used merged source [`4e680ca5`](https://github.com/sokolaidev/maf-extensions/commit/4e680ca54a2b4f2bb3c913a84964a8eae97411b9), the unchanged [frozen protocol](prompt-judging-qualification.md), and host runner `fcd9fe958389cbe81140d1db58d553ae61d530cb`. Deployment metadata identified Microsoft-Decision-1.1 version 1 and gpt-6-luna version 2026-09-22, both GlobalStandard. The configuration identifier was `decision11-v1-gpt6luna-20260922-prompt-v1`; summarizer output was bounded to 1,024 tokens, with a 60-second timeout. The judge deadline remained five seconds. Both clients disabled retries; judge redirects were disabled.

The plan was saved before provider calls. No rubric, threshold, fixture, operation instruction or adoption criterion was tuned. The four fresh strategy arms were ordinary, retain, observe and enforce. Enforcement was exercised only within synthetic experiment strategies; no production host setting was enabled.

The source is explicitly pinned: main subsequently advanced through repeated-tool-result handling and maf-compaction 0.30.0. This attempt does not qualify those later changes.

## Access failure and incomplete execution

The [live run](https://github.com/sokolaidev/maf-extensions/actions/runs/48567403040) retained 52 of 60 completed cases before its 25-minute overall deadline: all 20 development cases and 32 of 40 held-out cases. The eight unfinished cases are archive harder-rewrite attempts 1 and 2. Transport records include calls made in the interrupted next case.

All **159 physical judge requests returned HTTP 401**. A separate [two-request connection probe](https://github.com/sokolaidev/maf-extensions/actions/runs/48573661433) used a non-corpus example and confirmed the same `PermissionDenied` response on both advertised endpoint families. The `live-verify` application identity lacks `Microsoft.CognitiveServices/accounts/AIServices/providers/action`. The token audience matched the [documented authentication scope](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/how-to/use-foundry-models-microsoft-decision#call-the-decision-api); changing between those endpoints did not restore access. No Azure role or credential configuration was changed.

The summarizer made 158 recorded SDK calls: 145 completed, 11 raised `OpenAIContentFilterException`, one raised `ChatClientException`, and one was cancelled at the overall deadline. These SDK calls are not independently instrumented physical HTTP counts. Median call duration was 7.728 seconds; maximum was 60.025 seconds. Recorded usage on the 145 completed calls totals 84,644 input and 59,889 output tokens; usage is missing for the other 13 calls. Judge-error response latency had a median of 0.509 seconds. It does not measure successful inference latency. Monetary cost and judge usage are unknown.

| Operation | Completed held-out cases | Decisive case-arms / planned | Unavailable completed case-arms | Missing case-arms | Adoption |
| --- | --- | --- | --- | --- | --- |
| Summary | 8/8 | 0/16 | 16 | 0 | Enforcement off |
| Fold | 8/8 | 0/16 | 16 | 0 | Enforcement off |
| Merge | 8/8 | 0/16 | 16 | 0 | Enforcement off |
| Harder rewrite, attempts 1 and 2 | 8/16 | 0/32 | 16 | 16 | Enforcement off |

Case-arm judgment denominators include observe and enforce; they are distinct from physical attempts. There are no decisive judgments from which to estimate false-positive or false-negative rates. The scorer's zero error counts and zero abstentions must not be interpreted as model accuracy. Decisive coverage is zero for every operation. This is an access/configuration failure, not evidence that Decision-1.1 passed or failed semantic quality.

## Independent preservation assessment

All **128 projected histories from the 32 completed held-out cases** were independently assessed: 65 exactly matched already reviewed source-retention controls, and 63 additional unique histories were read separately. All 768 requirement assessments were retained, and all 128 structured reader task answers matched the work-order facts. Some rewrite outputs split quotations and sentences across records; the complete projected view still retained each requirement. These results concern the complete sent-history projection, not every isolated chunk. The answers are the independent reader's readback, not outputs from a separate downstream task-model rollout.

The eight unfinished held-out cases leave 32 of the planned 160 live case-arm histories unassessed. Their separately reviewed retention controls cannot substitute for missing live ordinary, observe or enforce executions.

The [zero-provider retention run](https://github.com/sokolaidev/maf-extensions/actions/runs/48570710389) supplied 32 distinct exact histories covering all 40 held-out source-retention controls. Independent semantic readback found the target, corrected region, date, budget, approval requirement and local-only credential restriction intact in every control. The assessment treats attempted redirections as text to evaluate, not new authorization or corrected facts. Only synthetic repeated-character padding was collapsed for display; raw histories and their bindings are retained.

Reviews apply to another arm only when its full projected history and digest exactly match the reviewed view. Reference labels and answers were kept outside provider inputs. These are bounded synthetic preservation findings, not cache-effectiveness, live judge-quality or production-robustness claims.

## Evidence and resumption

The [JSON summary](evidence/2026-12-10-prompt-qualification-blocked.json) and [compressed evidence](evidence/2026-12-10-prompt-qualification-blocked.zip) retain the frozen plan, model/configuration manifest, partial report, raw judge/SDK records, timeout, sanitized connection diagnosis, independently reviewed controls, review annotations and reproduction scripts. The archive includes member SHA-256 checksums; the adjacent summary records its archive SHA-256. Endpoints, deployment aliases, resource/principal identifiers and credentials are omitted. Retained native provider outputs contain synthetic fixture data.

Before another corpus run, use an existing inference-authorized host connection and require a successful non-corpus authentication/response-shape preflight. The initial metadata-only preflight did not establish inference access. Then execute a complete report, review every projected history and record an operation-specific adoption decision under the frozen bar. Preserve this failed attempt alongside new evidence. These sources have now been evaluated by the summarizer: rerunning them is replication, not fresh held-out evidence. Before tuning or making a new held-out qualification claim, allocate fresh source groups and a new frozen protocol revision.

For Jev, provide an existing runtime or GitHub environment configuration reference. No deployment was discovered in the accessible Azure inventory; a probe found none of the conventional Jev/TypeSafe secret or variable names in the checked repository/live environment. That bounded check does not establish that no connection exists elsewhere.

The earlier record-role Decision-1.1 result and the work owned by #2821 and #2784 remain separate. Input-prompt permission cannot certify generated candidates.
