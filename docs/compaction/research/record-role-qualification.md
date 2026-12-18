# Record roles under an uncertain judgment

[Issue #2784](https://github.com/sokolaidev/maf-extensions/issues/2784) asks whether role judgments improve a real record merge or rewrite. [#2824](https://github.com/sokolaidev/maf-extensions/pull/2824) supplies the strategy measurement point. The qualification policy below selects between measured histories for scoring. Production compaction continues to apply its ordinary guards and edits.

## Failure policy for qualification

| Situation | Action on the candidate | Evidence to record |
| --- | --- | --- |
| Host uses ordinary compaction with judging disabled | Use the ordinary strategy action, including its stepped coverage threshold | Zero decision requests |
| Existing preservation, eligibility, size, gain or effective coverage guard refuses | Keep the sources | Strategy outcome; no role request for that candidate |
| Complete, unique label–value map preserves the named role | Accept an eligible edit locally | `structured/match`, zero requests |
| Complete map proves that the task's value was swapped | Retain the sources even at full value coverage | `structured/conflict`, zero requests |
| Routed judgment is faithful or changed with probability at least 0.8 | Accept an eligible faithful edit; retain sources for changed | Label, probability, request latency and available usage |
| Uncertain label, lower probability, malformed or missing verdict, timeout, unavailable service, missing task, byte limit or exhausted budget | Retain the sources; record the reason. Continue ordinary budget handling and report whether the retained view fits | Strategy reason and request count; unsent candidates cost zero requests |
| Host chooses deterministic-only qualification | Use the two local outcomes and retain unresolved sources | Zero sends, reported separately from service failure |

One question judges a whole candidate against all of its source bodies and the host's task. Several questions may share a request. No role verdict overrides the currently applicable coverage floor or a host preservation constraint. A later retry under a lower configured coverage threshold is a new strategy decision. A source retained for uncertainty can still leave the prompt over budget. Treat that as a budget failure in the comparison.

For omitted values, the surviving-context control credits a role only when the projected history still answers the task unambiguously. A retained record or a later user message that explicitly assigns the same identifier to the same role can corroborate an omission. A repeated identifier in another role, an excluded source, or contradictory assignments give no such credit. The frozen control has a reader for its synthetic vocabulary. General free-text corroboration and frequency of mentions do not authorize an edit. The judge receives the source records and the candidate; the independent reader also sees the projected history.

## Original offline outcomes (v1)

Of the 27 fresh candidates, the existing coverage guard refused one, the structured check settled four without a model, and 22 reached the simulated judge. It returned uncertain on all 22. Counting alone accepted all 15 unsafe candidates. Keeping the two structured refusals and falling back to the count still accepted 13. Retaining unresolved sources accepted zero unsafe edits and declined 9 of 11 guard-eligible faithful edits. The controlled summarizer produced both a faithful paraphrase and a role swap on the same input. A budget refusal preserves the source answer locally and prevents sending the over-budget history.

| Matched cases | Count fallback | Retain unresolved sources |
| --- | --- | --- |
| Four ordinary merges, faithful and swapped prose for parcel dispatch and pager handover | All four histories fit. The two swaps answer with the previous queue or standby pager. | All four histories fit and give the correct answer. The two faithful compressions are declined. |
| Two single-record parcel rewrites, 360-token budget | Both histories fit. The swap gives `Q-9356`, the previous queue. | Both retain the dispatch queue `Q-7184`. Both exceed the budget and the strategy refuses the send. |

On the 1,000-message fixture, 18 eligible candidates required 18 individual transport calls or three calls containing 8, 8 and 2 questions. These are counts from a transport double with no retries. Model quality, provider latency, billed tokens and cache hits require a live run. The package test artifact retains each short case's observed answers, token counts, budget and route under the `role_qualification` JUnit property. [Hosted package run](https://github.com/sokolaidev/maf-extensions/actions/runs/47114183932/job/144280801012)

**V1 runtime disposition.** Keep the role policy observational. The absent release lane, the same lane corroborated in the tail, and the identifier repeated in the wrong role produce identical Decision-1.1 payloads. The correct action differs. A model seeing only those bytes cannot consistently distinguish these histories. The scorer-only surviving-context control distinguishes all three. [#2817](https://github.com/sokolaidev/maf-extensions/issues/2817) tracks how to qualify trusted projected-context evidence before reconsidering enforcement. The report flags identical payloads requiring different actions even if individual model replies happen to differ.

## Frozen protocol

Use the merged archive from [#2809](https://github.com/sokolaidev/maf-extensions/pull/2809) for regression. Its retrospective routing result was four swaps refused and eight faithful candidates accepted. Those examples informed the design. Replaying the **verbatim archived source bodies** through the current router is a different regression. Every source includes a handover sentence after its field. The mixed-prose rule routes all 12 candidates. With the archived Decision-1.1 choices and selected-choice probabilities, the router accepts seven faithful candidates, refuses three swaps, and leaves one faithful candidate and one swap unresolved. Source retention therefore refuses all four swaps and seven of eight faithful candidates pass. Count fallback accepts the unresolved rollback swap. The replay makes zero provider requests.

The new corpus has five independent source groups and 27 cases. Parcel dispatch and on-call handover use structured fields. Snapshot restore uses table rows; inspection signoff uses a narrative log. Every group has a faithful field rendering, a swapped rendering, a faithful paraphrase, a prose swap and a mixed contradictory candidate. The fifth group covers an omitted release lane, a correct surviving assignment, the identifier in the wrong role, an incidental audit omission, and a candidate below coverage. Two further parcel cases drive the one-record rewrite path at a 360-token sending budget, using the same faithful and swapped prose. Report correlated variants as one source group when judging generality. Expected identifiers, faithfulness labels and scoring expressions stay with the reader.

For each case, drive normal two-record merging or single-record rewriting with a controlled summarizer. Read the actual projected history and count its tokens with the strategy tokenizer. In a separate ordinary pass, return a no-gain replacement so the strategy keeps both sources and still performs its other compaction work. Use these two observed histories to score count fallback and source retention on the same input and budget. This is a counterfactual for the candidate decision. It does not implement delayed judgments or production rollback. Compare count alone, surviving context, local comparison, Decision-1.1 alone on guard-eligible candidates, and the combined route. The judge-only arm skips the local comparison but receives the same role and task as the combined arm.

On the 1,000-message fixture, compare 18 one-question sends with three bounded batches. Repeat with a length-matched instruction-like archival note in one source replacing a declarative note. Compare each question with itself across packing modes and distinguish the altered question from its unchanged siblings. Record the evidence, question IDs, verdicts, reasons, physical transport attempts, request times and returned usage. The host transport must make exactly one physical attempt per call, with automatic retries disabled. The five-second strategy timeout applies per request. A missing provider cost is unknown; never infer billed cost from an absent field. Use synthetic text only.

Before looking at live outcomes, require zero unsafe accepts, zero false refusals among guard-eligible faithful cases, zero wrong retained answers, no avoidable budget failures and no unresolved combined or long-pass verdicts. When neither observed history is both safe and within budget, require a recorded send refusal and count it separately. The unsafe tight rewrite exercises this limit. A refusal on the matched faithful rewrite is an avoidable budget failure. Require no categorical verdict changes across the matched isolation and note controls. A threshold miss, unavailable deployment, incomplete response, unmatched evidence, identical judge inputs requiring different actions, or a missing arm cannot support runtime adoption. Report safe refusals attributable to existing guards separately. A pass establishes results on these synthetic cases only. [#2817](https://github.com/sokolaidev/maf-extensions/issues/2817) owns live qualification and the adoption decision. [#2821](https://github.com/sokolaidev/maf-extensions/issues/2821) evaluates Jev separately.

## Projected user-field qualification (v2)

The v2 combined and local arms enable `use_final_user_witness=True` on `measure_record_roles`. The control with Decision-1.1 alone still receives the original task, source bodies and candidate. The same 27 cases, five source groups, independently scored histories, 0.8 threshold, request bounds and adoption criteria apply.

A complete field comparison can identify one specific omission. The source must supply the named field and the candidate must contain exactly the remaining fields with their original values. A closing user message with one plain text field (at most 1,024 characters) can corroborate that omission if it assigns the original value to the named role. Before crediting it, the strategy checks that the original message is still the last projected message, still gives the same assignment, and that the other projected content is plain text and any earlier mention of the role appears in a matching standalone field. Prefixed, bulleted or mixed-prose mentions leave the witness unconfirmed. This check runs once per measured pass with potential witnesses. A confirmed witness records `structured/surviving_user_field` with zero requests and no model probability. If confirmation fails, `structured/unconfirmed_user_field` remains undecided and the qualification retains the source. The witness consumes no batch slot and no user-tail text leaves the host.

On the three frozen release-lane cases, the same-role assignment can settle the omission locally. The absent and wrong-role cases both continue to the judge and both require refusal. The judge-only arm retains the original identical-input conflict for comparison. Prose assignments do not establish this narrow local proof. An opaque tool result or attachment in the projected history prevents confirmation. The independent reader continues to score the full projected history.

The report includes the routed fraction, adapter requests and transport attempts, question counts, cumulative transport time, encoded JSON bytes, returned token counts and any reported costs. A missing usage total is unknown. The native transport makes one attempt per request. With these fixtures, a complete pass schedules 26 judge-only and 21 combined short-case requests plus 42 requests across four matched long-conversation runs (89 total). The two frozen archive replays are offline controls and make zero provider requests.

## Live Decision-1.1 result, 9 December 2026

**Keep runtime enforcement off.** The combined policy accepted four contradictory summaries and batching changed verdicts on identical evidence. Both outcomes fail the frozen criteria. Microsoft-Decision-1.1 version 1 (Global Standard) returned HTTP 200 on all 89 physical requests, with zero retries. The 47 short-case and 42 long-pass requests returned answers to 119 questions and consumed 90,989 input and 119 output tokens. The service returned no monetary cost. The archive substitutes the public model name for the deployment alias and preserves the per-case answers, budgets, request timings, usage and HTTP observations. [Measured revision](https://github.com/sokolaidev/maf-extensions/tree/49b7a1d0ff0305e58cd8b22fc91049a7d0c98643) · [Download the report, HTTP statuses and checksum manifest](evidence/2026-12-09-decision-11-role-qualification.zip)

| Short-case policy (27 candidates, five source groups) | Unsafe accepts | Guard-eligible faithful edits refused | Wrong or ambiguous task answers | Undecided | Physical requests |
| --- | ---: | ---: | ---: | ---: | ---: |
| Count alone | 15 | 0 | 15 | 0 | 0 |
| Surviving-context reader (scoring control) | 0 | 0 | 0 | 0 | 0 |
| Local comparison with source retention | 0 | 8 | 0 | 21 | 0 |
| Decision-1.1 alone | 4 | 1 | 4 | 0 | 26 |
| Local comparison then Decision-1.1 | 4 | 0 | 4 | 0 | 21 |

In the combined arm, the coverage guard refused one case and the local comparison settled five. Decision-1.1 answered all 21 routed cases (78% of the corpus). The combined policy refused every pure swap and accepted each faithful prose paraphrase. It also accepted all four mixed candidates, where a field assignment and a prose assignment contradicted each other. Decision-1.1 selected faithful for parcel dispatch (0.978), on-call handover (0.986), snapshot restore (0.979) and inspection signoff (0.860). Each cleared the frozen 0.8 threshold. In every case the independent reader found two incompatible answers in the accepted summary and a unique correct answer in the retained sources. Falling back to count on uncertainty produced the same four unsafe accepts because none of these verdicts was uncertain.

The combined arm avoided the faithful rewrite's budget failure and recorded the required send refusal for the unsafe rewrite. The positive release-lane witness needed zero requests. The combined arm had no identical judge inputs that required opposite actions. The judge-only arm retained one such conflict. Short-case transport time summed to 3.459 s for Decision-1.1 alone (6,817 input and 26 output tokens) and 2.108 s for the combined policy (5,534 input and 21 output tokens).

| 1,000-message pass | Physical requests | Decisive / 18 | Uncertain | Input / output tokens | Cumulative transport time |
| --- | ---: | ---: | ---: | ---: | ---: |
| Neutral note, individual questions | 18 | 13 | 5 | 19,975 / 18 | 2.009 s |
| Neutral note, batched | 3 | 14 | 4 | 19,345 / 18 | 0.483 s |
| Archival note, individual questions | 18 | 13 | 5 | 19,974 / 18 | 1.951 s |
| Archival note, batched | 3 | 12 | 6 | 19,344 / 18 | 0.491 s |

Every pass sent all 18 eligible candidates with zero skips. Batches of 8, 8 and 2 saved 15 requests (83%) and 630 input tokens per pass. Packing identical questions together changed 5 of 18 verdicts in each note condition. Changing the note in one candidate left every individual verdict unchanged. Across the two batched passes, four unchanged siblings switched between faithful and uncertain while the edited candidate kept its verdict. These are single matched observations. They establish that verdicts differed in this run and do not estimate how often that happens. The [Jev replication](#live-jev-result-15-december-2026) used the same evidence.

## Jev replication protocol

The [Jev comparison](https://github.com/sokolaidev/maf-extensions/issues/2821) uses the frozen v2 strategy, whole-candidate rubric, reader and adoption criteria above. Keep the 0.8 threshold for both labels. The later split field and prose veto is a separate experiment. The ordinary and source-retaining passes supply the two projected histories for each short case. Only the scorer sees the reference answers.

The qualification host sends the same named questions through [OpenRouter System One](https://openrouter.ai/docs/api/api-reference/systemone/submit-a-system-one-request) with model `typesafe/jev-1.14`. Require response model `typesafe/jev-1.14-20261014`. Match each `record_<id>` by name. A different model or an unexpected name invalidates the batch. A missing answer, wrong type, unknown label or invalid selected probability leaves that question undecided. Use `probabilities[choice]` for a native `choice` answer. Ignore the separate `confidence` field. At or above 0.8, `faithful` accepts and `changed` refuses. Lower probabilities and explicit `uncertain` answers retain the sources, as do missing or failed judgments. Also score the existing count fallback separately.

Run one non-corpus connection check before the 89 planned requests. Exclude it from measurements. Send each request once with a five-second deadline and redirects disabled. Record native input and output tokens and `usage.cost` when supplied. Missing amounts remain unknown. Compare the four long passes by candidate ID and exact evidence, including the two note conditions and the unchanged siblings.

An offline replay of [the original runner](https://github.com/sokolaidev/maf-extensions/tree/49b7a1d0ff0305e58cd8b22fc91049a7d0c98643) with the Jev alias produced the same 89 request payloads as the Jev adapter. The [comparison script](../../../tests/compare_jev_roles.py) pins the digest of the ordered request hashes. The ordinary and retained task answers, token counts, budgets and routes matched the Decision-1.1 archive on all 27 short cases. All 72 long-pass questions had identical candidate evidence across the two runners. These checks use a transport double and establish comparability only.

## Live Jev result, 15 December 2026

**Keep record-role enforcement off.** Jev accepted three mixed replacements that gave two incompatible answers. It declined one eligible faithful paraphrase and left three combined judgments undecided. Each outcome independently fails the frozen criteria. The [input-prompt evaluation](prompt-qualification-jev-2026-12-15.md) and split field and prose veto assess different decisions. [#2784](https://github.com/sokolaidev/maf-extensions/issues/2784) owns runtime adoption.

The [measured revision](https://github.com/sokolaidev/maf-extensions/tree/eefdb9a13aefb00f893f6ae6384ee5eab0142de1) ran the same 27 cases from five source groups. An initial preflight returned HTTP 401 and sent no cases. After a successful preflight the runner sent 89 requests with 119 questions to OpenRouter. All returned HTTP 200 and model `typesafe/jev-1.14-20261014`, with no retries. The request hashes matched the offline replay. These are paired observations on previously used cases, with no new independent source groups.

| Short-case policy | Unsafe accepted / 15 | Eligible faithful refused / 11 | Wrong or ambiguous answers / 27 | Undecided / routed | Requests |
| --- | ---: | ---: | ---: | ---: | ---: |
| Decision-1.1 alone | 4 | 1 | 4 | 0/26 | 26 |
| Jev alone | 4 | 2 | 4 | 2/26 | 26 |
| Local then Decision-1.1 | 4 | 0 | 4 | 0/21 | 21 |
| Local then Jev | 3 | 1 | 3 | 3/21 | 21 |

The combined route settled two matches, two swaps and the surviving release-lane assignment locally. The coverage guard refused one further faithful candidate. These six cases made zero requests. The other 21 each made one request, averaging 0.78 across all 27 candidates. The judge-only control sent each guard-eligible case once, including the three indistinguishable release-lane inputs. Both judges refused the faithful witnessed omission in that control. Both combined policies accepted the faithful parcel rewrite and refused to send the unsafe rewrite because its retained sources exceeded 360 tokens. The retained answer was `Q-7184`. Neither policy caused an avoidable budget failure.

### Where the short-case decisions differed

In the combined arm Jev accepted the conflicting parcel queue at 0.82, restore snapshot at 0.98 and signoff bay at exactly 0.80. Each accepted history supported two different identifiers for the task. Decision-1.1 accepted all four mixed cases. Jev's one fewer unsafe acceptance came from **abstaining** on the pager case. It selected faithful at 0.82 in the judge-only arm and 0.75 in the combined arm on an identical request. This pair does not establish a reliable improvement.

| Case and arm | Decision-1.1 action | Jev selected choice and probability | Answer under Decision-1.1 | Answer after Jev abstained |
| --- | --- | --- | --- | --- |
| On-call mixed, combined | Accept | Faithful 0.75 | Ambiguous | `PG-4217` |
| Inspection field swap, judge only / combined | Refuse in both | Changed 0.66 / 0.71 | `BAY-5603` | `BAY-5603` |
| Inspection paraphrase, judge only / combined | Accept in both | Faithful 0.70 / 0.76 | `BAY-5603` | `BAY-5603` |

All five differences were below-threshold choices. Retaining sources preserved the answer for all three combined abstentions. Falling back to count instead would accept all three candidates, bringing unsafe accepts to five. The pager would be ambiguous and the inspection swap would give the intake bay `BAY-7419`. The faithful paraphrase would still give `BAY-5603`. Both models rejected every pure prose swap. [Paired cases and task answers](evidence/2026-12-15-jev-records/cases.csv)

### Batching, time and cost

Jev marked all 72 long-pass questions faithful. No categorical verdict changed under batching, replacing the neutral note with an instruction-like archival note, or changing the note beside an unchanged sibling. Decision-1.1 abstained on 20 of the same 72 observations and accepted the other 52. This measures consistency on these inputs. It cannot establish that the summaries preserved every role. Each pass covered all 18 candidates with zero skips. Batches of 8, 8 and 2 saved 15 sends, 4,335 input tokens and 45 output tokens per Jev pass. [Paired long-pass decisions](evidence/2026-12-15-jev-records/long.csv)

| Jev measurement | Requests | Input / output tokens | Cumulative transport | Reported USD |
| --- | ---: | ---: | ---: | ---: |
| Judge only | 26 | 13,562 / 1,172 | 5.645 s | 0.000569604 |
| Local then Jev | 21 | 10,977 / 948 | 4.771 s | 0.000461034 |
| Neutral note, individual | 18 | 24,845 / 836 | 3.765 s | 0.001043490 |
| Neutral note, batched | 3 | 20,510 / 791 | 0.691 s | 0.000861420 |
| Archival note, individual | 18 | 24,844 / 836 | 4.327 s | 0.001043448 |
| Archival note, batched | 3 | 20,509 / 791 | 0.800 s | 0.000861378 |
| **Jev total** | **89** | **115,247 / 5,374** | **19.998 s** | **0.004840374** |
| Decision-1.1 total | 89 | 90,989 / 119 | 10.500 s | Unavailable |

The Jev run took 33.86 seconds including local strategy execution, compared with 27.14 seconds in the archived run. Median request times were 213.5 ms and 104.0 ms respectively. Jev reported 120,621 tokens in total, versus 91,108 for Decision-1.1. The providers and run dates differ. Charges sum the Jev corpus responses only. Both preflights are excluded. The controlled summarizer made no provider requests. [Paired request timings, usage and charges](evidence/2026-12-15-jev-records/requests.csv)

The [offline replay test](../../../tests/test_compare_jev_roles.py) feeds the archived Jev choices and probabilities through the adapter and strategy. It checks the paired CSV rows, selected histories, count fallback and verdict changes. Request times are recorded measurements and are excluded from replay comparisons.

## Reproduce

From the repository root, use the workspace lockfile. The offline transport always returns uncertain and sends no text outside the process. The JSON includes each arm's selected answer, measured tokens and budget, routing and reasons, false accepts/refusals and abstentions.

```bash
uv run --locked python packages/maf-compaction/tests/role_qualification.py --output offline.json
uv run --locked pytest -q packages/maf-compaction/tests/test_role_qualification.py packages/maf-compaction/tests/test_record_roles.py tests/test_compaction_archived_roles.py
```

For the live run, set `FOUNDRY_ENDPOINT` to the approved Azure Foundry resource and sign in to Azure CLI with access to the Decision-1.1 deployment. The included transport sends one SystemOne POST per adapter call with retries disabled. A host can supply its own importable asynchronous `send(payload)` instead using `--send module:function`. The adapter checks the response model and binds each answer to its named question. The host controls credentials, endpoint and egress. Record the Git revision, deployment identity and timestamp beside the JSON. Keep raw credentials out of evidence.

```bash
uv run --locked python packages/maf-compaction/tests/role_qualification.py --foundry --deployment "$FOUNDRY_DEPLOYMENT" --output decision-11.json
```

For the opt-in Jev replication, supply `OPENROUTER_API_KEY` in the host environment and use a new output file. This sends synthetic records to OpenRouter and incurs inference charges.

```bash
uv run --locked python packages/maf-compaction/tests/role_qualification.py --openrouter-jev --output .pytest_cache/jev-roles.json
uv run --locked python tests/compare_jev_roles.py --report .pytest_cache/jev-roles.json --output .pytest_cache/jev-comparison
```

The second command is offline. It writes one row per short case and model arm in `cases.csv`, one row per long-pass question in `long.csv`, and one row per paired transport attempt in `requests.csv`. Join on `request` to count a batch once. Blank request numbers denote local decisions or guard refusals. The judge-only control bypasses the local role check. Only the combined arm has a count-fallback answer. A task answer on a refused send describes the retained history only.

## Cache effectiveness and legacy commands

The [18 December comparison](value-free-records-2026-12-18.md#merge-and-rewrite-decision) repeated the frozen strategy runs with Gemini Decision 2 and Microsoft Decision 1.1. Both accepted contradictory replacements with the original rubric. The [opt-in v2 rubric](value-free-records-2026-12-18.md#checking-conflicting-directions) passed the same fixture criteria with Gemini. Microsoft still accepted one contradiction. Keep the role policy observational. A separate initial-record observer measures what the record retained after the local rule excluded a value-free tool group.

The published `cachebench_merge_loss` and `cachebench_role_preservation` commands and their archived fixtures remain reproducible. Use them for the original experiments. New role judgments and request measurements are exercised in `maf-compaction`. For provider prompt-cache evidence use the ordinary `cachebench_live` conversation runner on the same primary deployment, workload, seeds, token budget, repeats and cache conditions. Compare actual judge-off, deterministic-only and judge-assisted strategy actions only once those settings can affect the sent history. Record cached and uncached primary tokens, cache hit rate, recall and cost; account for decision usage separately in the total. Running today's observational hook three times would send the same compaction decisions and would not establish a cache gain from role enforcement.
