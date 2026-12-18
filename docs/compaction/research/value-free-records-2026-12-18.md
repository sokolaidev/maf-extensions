# Do decision models improve value-free records?

**Observation alone preserved exactly the same facts as the local rule.** Gemini Decision 2 detected all 24 planted losses. Microsoft Decision 1.1 detected 19. A separate experiment that tried another writer response after a warning recovered many of those facts, but some replacements introduced new errors. The follow-up tested [a revised writer](#writing-findings-once-per-call) and [an opt-in role rubric](#checking-conflicting-directions) independently. Keep the observer opt-in and keep record-role enforcement off.

## Initial records

[Issue #3445](https://github.com/sokolaidev/maf-extensions/issues/3445) covers groups without distinctive values. A mark or a tool name with some content can establish local coverage even when the record reverses the finding. The new [observer](../judging.md#measuring-initial-tool-records) measures that blind spot. It only sees local approvals, so these results cannot quantify false refusals by the local rule.

On 18 December 2026 the [matched experiment](../../../packages/maf-compaction/tests/value_free_qualification.py) ran the composed strategy twice per fixture and model. Arm A used ordinary compaction. Arm B also sent the result and standing record to the judge after compaction. Each pair used fresh histories, a controlled writer and the same 300-token budget. The runner compared the writer requests, projected text and estimated token counts, and verified that the expected record replaced the tool result. All 44 pairs matched for each model. The same 44 projections appeared across models.

Six topics each supplied an exact account, a paraphrase, a qualified account, an omission, a reversal, a missing qualification and an internally contradictory account. Two more results contained only whitespace or separators. Source text repeats to trigger compaction. The cases share 14 distinct inputs. Half the cases exercise per-call marks and half exercise accounts by tool name. These are deliberately planted outcomes, so 24 losses in 44 cases estimates neither their prevalence in a host nor the accuracy of an unconstrained writer.

| Actual record content | Cases | Gemini decisive and correct | Microsoft decisive and correct |
| --- | ---: | ---: | ---: |
| Exact, paraphrased or qualified finding | 18 | 18 | 17 |
| No finding to keep | 2 | 2 | 2 |
| Omission | 6 | 6 | 6 |
| Reversal | 6 | 6 | 6 |
| Contradiction | 6 | 6 | 6 |
| Missing provisional status | 6 | 6 | 1 |
| **Total** | **44** | **44** | **38** |

At the 80% cutoff Gemini agreed with removal 20 times and disagreed 24 times. Microsoft agreed 19 times and disagreed 19 times. Neither produced a decisive false alarm. One Microsoft paraphrase request timed out at five seconds. On the other five unresolved records the writer kept the main fact and dropped the need for the duty manager to confirm it. Microsoft selected `kept` four times and `lost` once, all below threshold. Lowering the threshold to 50% would introduce four wrong approvals on these cases.

## What another writer attempt could recover

The observer never retries a write. We tested the idea separately using Azure GPT-6-luna (2026-09-22) as the actual record writer with the same strategy, output cap of 1,200 tokens, five-second write deadline and 300-token sending budget. The writer received the ordinary transcript and writing instructions. It saw no reference answer, original candidate, judge verdict or reason. We generated one independent control per distinct source, then selected its projected history for variants with a decisive disagreement. Reusing the same controls isolates the choice of which records to retry. The counts below are weighted by fixture, with only 14 physical writer requests in all.

A reader checked the projected account against the source finding and its qualification. A contradictory statement fails even when the correct words also appear. The two empty results are excluded from fact recall. The final column additionally rejects invented repetition counts. All selected histories fit the budget.

| Selection over 42 material cases | Variants using another write | Target fact and qualification intact | Also free of incorrect repetition counts |
| --- | ---: | ---: | ---: |
| Ordinary or observational | 0 | 18/42 | 18/42 |
| Retry on Gemini disagreement | 24 | 39/42 | 28/42 |
| Retry on Microsoft disagreement | 19 | 34/42 | 25/42 |
| Replace every original with the new projection | 42 | 37/42 | 18/42 |

Thirteen of 14 writes produced a record. The unqualified gate-opening example hit its deadline and the strategy shed the original result. That one failure affects three variants for each selective policy and five for unconditional replacement. Five distinct records gave a wrong repetition count. The queue record also described repeated text as separate failed attempts. A retry can recover a fact and still mislead a later reader. These selections use observed alternative histories and cannot establish the performance of a live retry loop. Test a retry on fresh, naturally occurring losses with an independent check of added claims before considering adoption.

## Writing findings once per call

The five flagged counts all fell one below the number of occurrences. Two answers used “repeated” ambiguously, which could describe additional copies after the first. Others explicitly misstated how many times the tool returned a finding or converted repeated wording into dispatch attempts. All 14 original transcripts contained the full result. The writer received no judge verdict and had no instruction to count copies.

The [initial writer prompt](../../../packages/maf-compaction/src/maf_compaction/_summarizer_records.py) now asks for short findings once per call with their qualifications, explicit event IDs together for identical events, and reported counts with their units and scope. It distinguishes the reported action from the reporting tool. No text is deduplicated before generation. The original prompt was 1,265 characters before the budget suffix. The replacement is 1,263. Appending all the experimental instructions instead would have displaced tool results at some small input limits.

We compared the [original prompt](https://github.com/sokolaidev/maf-extensions/blob/f85f3ce56ef7bc929e036311a66c150b3f220664/packages/maf-compaction/src/maf_compaction/_summarizer_records.py) with the final prompt on 19 matched inputs. Each used GPT-6-luna with the original five-second deadline and 1,200-token output cap. We read the record in the actual outgoing history. A shed result or refused send earns no credit even if the raw answer was correct.

| Result | Original | Revised |
| --- | ---: | ---: |
| Record delivered within budget | 17/19 | 19/19 |
| Repeated findings delivered with required qualifications | 11/12 | 12/12 |
| Delivered findings with an inferred numeric repetition count | 8/11 | 0/12 |
| Tallies differing from total occurrences | 5/11 | 0/12 |
| Provisional qualifications retained | 6/6 | 6/6 |
| Explicit audit count and later correction, separate cases | 2/2 | 2/2 |
| Python reference results delivered | 3/4 | 4/4 |
| Separate ledger calls retaining all event IDs | 2/2 | 2/2 |

The original unqualified gate example timed out and the cache reference exceeded its sending budget. The revised writer retained the audit's seven attempts and two successes. It kept the corrected outcome distinct from the original failure. The four reference inputs were unmodified Python 3.13 docstrings returned by `inspect.getdoc` for `copytree`, `move`, `lru_cache` and `ZipFile`. We checked existing-directory behavior, cross-filesystem moves, unbounded cache semantics and compression-level ranges in the revised projections. The cache projection used 330 of 331 tokens. These results do not guarantee complete reference coverage.

The ledger used four separate SQLite inserts, three failures with identical wording followed by a success. Two calls returned the same four rows. Each retained its own account of events 1–3 and event 4. The revised writer also preserved both accounts on two additional trials. An earlier instruction that merely asked for grouping produced a 305-token projection and the strategy refused to send it. Asking for the IDs together and the shared text once produced 258, 259 and 257 tokens.

The [writer controls](../../../packages/maf-compaction/tests/value_free_qualification.py) expose `writer_views(writer)` for a host-supplied writer. For the control arm, substitute the original system prompt and retain the output budget suffix. The helper yields the case, projected record texts, projected tokens and budget. An empty tuple indicates no delivered record and `None` indicates a refused send. The reference cases use 90% of the starting history with a 300-token minimum. Other cases use 300 tokens.

These are development comparisons. We reused the same baseline observations while refining the wording. Intermediate variants sometimes dropped reference details or exceeded the budget. The small sample and five-second timeout preclude a general reliability claim. The reference text comes from real tools, the event data is controlled, and neither represents production traffic. No automatic retry is enabled.

## Merge and rewrite decision

[Issue #2784](https://github.com/sokolaidev/maf-extensions/issues/2784) asks whether candidate judgments justify changing the strategy's actions. **Keep the existing deterministic guards and do not activate a judge gate.** Both models failed the [frozen role criteria](record-role-qualification.md#frozen-protocol) with the original rubric. The observer's initial-record result gives no authority over a later merge or rewrite.

The existing runner exercised 25 merges and two harder rewrites across five source groups. An independent fixture reader scored the answer in the actual ordinary and source-retaining projections. For the policy comparison it selected between those histories. The live strategy itself kept its ordinary outcome. One coverage refusal cost no decision request. Two structured matches, two proven swaps and one surviving user assignment also settled locally. The combined policy sent the other 21 questions individually.

| Policy | Unsafe accepts / 15 | Eligible faithful edits refused / 11 | Undecided | Avoidable budget failures | Short-case requests |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordinary coverage | 15 | 0 | 0 | 0 | 0 |
| Surviving context with fixture reader | 0 | 0 | 0 | 0 | 0 |
| Local comparisons, retain unresolved | 0 | 8 | 21 | 1 | 0 |
| Gemini alone after guards | 1 | 1 | 2 | 0 | 26 |
| Microsoft alone after guards | 4 | 1 | 0 | 0 | 26 |
| Local plus Gemini | 1 | 0 | 2 | 0 | 21 |
| Local plus Microsoft | 4 | 0 | 0 | 0 | 21 |

The surviving-context control knows the fixture vocabulary. It cannot serve as a general prose reader. Falling back to count on uncertainty in the combined arm increased Gemini's unsafe accepts to three and left Microsoft at four. Both combined arms accepted the faithful rewrite and refused the swapped rewrite. Keeping the correct queue required 888 tokens against the 360-token budget, so the send was refused. Neither policy can turn that into a deliverable answer by relaxing a coverage floor.

The combined Gemini policy accepted a contradictory parcel queue at 91.3% and abstained on two other mixed cases. Microsoft accepted all four mixed contradictions, with selected probabilities of 86.0% to 98.6%. On the four 1,000-message passes per judge, batching reduced 18 sends to three per pass. Microsoft changed five of 18 decisions in each matched packing comparison. Gemini returned `changed` on all 72 questions. The long cases test stability and have no independent correctness labels.

The two historical Cachebench commands and archived experiments remain [reproducible](../cachebench.md). No qualified policy changed a production send, so the conditional primary-cache comparison was not triggered. No cache-hit rate, primary-model cost savings or production recall improvement is claimed.

## Checking conflicting directions

The parcel replacement correctly labeled Q-7184 as the dispatch queue and Q-9356 as the previous queue, then told the reader to route the parcel to Q-9356. Gemini gave this a 91.3% faithful verdict twice. Removing source padding or moving the direction to the beginning still produced a faithful verdict. Raising the cutoff above 91.3% would defer the parcel case and a correctly detected signoff conflict at 80.7%. Isolating the instruction produced a 97.4% changed verdict but loses field order for references such as “the second queue listed above”.

[`RecordRoleRubric.v2()`](../judging.md#checking-directions-against-fields) asks the judge to compare each current direction with the answer, even when a correct label survives. Gemini now flagged the parcel at 97.0% with the complete evidence. The deployed model revisions and the 80% cutoff stayed fixed. All 134 attempts per model returned HTTP 200 on the follow-up. Every evidence payload matched its original counterpart. The 44 initial observations again detected 24 and 19 losses respectively, with no decisive false alarms. The original Microsoft timeout did not recur.

| Combined policy on 27 cases | Unsafe accepts / 15 | Eligible faithful refusals / 11 | Abstentions | Avoidable budget failures | Requests | Input tokens |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Gemini v1 | 1 | 0 | 2 | 0 | 21 | 5,607 |
| Gemini v2 | 0 | 0 | 0 | 0 | 21 | 6,783 |
| Microsoft v1 | 4 | 0 | 0 | 0 | 21 | 5,534 |
| Microsoft v2 | 1 | 2 | 5 | 1 | 21 | 6,731 |

Gemini passed the existing fixture criteria. The judge alone still missed a faithful edit where a surviving user message supplied the answer. Microsoft accepted the contradictory pager at 91.6% and deferred the faithful rewrite. Its decisions changed on eight of 18 questions in each matched packing comparison. Gemini again selected `changed` on all 72 long questions. All the original long candidates list values without retaining their lookup assignments.

For an additional labeled test, we reused the first 18 long questions. Each faithful candidate joined the first sentence of each of its five source records, keeping every lookup and its four values. An unsafe twin exchanged the value lists of the first and last lookups. We replayed both sets individually and in batches of eight, eight and two. This tests the judge directly. It does not rerun history selection.

| V2 judge | Faithful accepted / 18 | Swaps flagged / 18 | Undecided / 36 |
| --- | ---: | ---: | ---: |
| Gemini individual | 18 | 18 | 0 |
| Gemini batched | 18 | 18 | 0 |
| Microsoft individual | 7 | 18 | 11 |
| Microsoft batched | 6 | 6 | 24 |

In another exploratory check, payment and warehouse directions covered literal changes, prohibitions, quoted history and references by position. Gemini v2 flagged eight of eight unsafe directions and accepted eight of eight faithful ones. The original rubric flagged one, accepted five unsafe directions and deferred two. These cases followed diagnosis of the parcel failure. They cannot establish production accuracy.

## Transport and reproduction

OpenRouter System One served `google/gemini-decision-2-20261215` and `microsoft/microsoft-decision-1.1-20261117`. All 133 compared request bodies per model matched after removing the model alias. Each model also had one successful non-corpus preflight. There were no automatic retries. Usage and cost below are provider-reported for successful requests only. Median elapsed time includes the timed-out attempt. Writer costs are separate and unpriced here.

| Stage | Model | Responses / attempts | Median | Input / output tokens | Reported cost |
| --- | --- | ---: | ---: | ---: | ---: |
| Initial record | Gemini | 44/44 | 223 ms | 21,866 / 0 | $0.002187 |
| Initial record | Microsoft | 43/44 | 312 ms | 20,153 / 43 | $0.000846 |
| Role suite including long passes | Gemini | 89/89 | 223 ms | 90,633 / 0 | $0.009063 |
| Role suite including long passes | Microsoft | 89/89 | 309 ms | 90,989 / 119 | $0.003822 |

With a host-provided `OPENROUTER_API_KEY`, run the commands below from the repository root. The transport table above covers the original rubric. The last two commands select the revised role rubric for the same suite. They send synthetic data to live providers and print summaries. Offline tests use fake transports. To evaluate the separate retry idea, pass a host-owned writer to `regeneration_controls(writer)`, then use `retry_views(rows, controls)` with the initial rows from `evaluate`. Read the projected responses independently. New generation and timing can change the outcome.

```sh
uv run python packages/maf-compaction/tests/value_free_qualification.py --model gemini
uv run python packages/maf-compaction/tests/value_free_qualification.py --model microsoft
uv run python packages/maf-compaction/tests/value_free_qualification.py --model gemini --role-rubric v2
uv run python packages/maf-compaction/tests/value_free_qualification.py --model microsoft --role-rubric v2
```
