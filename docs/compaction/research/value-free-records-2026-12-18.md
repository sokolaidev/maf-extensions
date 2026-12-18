# Do decision models improve value-free records?

**Observation alone preserved exactly the same facts as the local rule.** Gemini Decision 2 detected all 24 planted losses. Microsoft Decision 1.1 detected 19. A separate experiment that tried another writer response after a warning recovered many of those facts, but some replacements introduced new errors. Keep the observer opt-in and keep record-role enforcement off.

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

## Merge and rewrite decision

[Issue #2784](https://github.com/sokolaidev/maf-extensions/issues/2784) asks whether candidate judgments justify changing the strategy's actions. **Keep the existing deterministic guards and do not activate a judge gate.** Both models failed the [frozen role criteria](record-role-qualification.md#frozen-protocol). The observer's initial-record result gives no authority over a later merge or rewrite.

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

## Transport and reproduction

OpenRouter System One served `google/gemini-decision-2-20261215` and `microsoft/microsoft-decision-1.1-20261117`. All 133 compared request bodies per model matched after removing the model alias. Each model also had one successful non-corpus preflight. There were no automatic retries. Usage and cost below are provider-reported for successful requests only. Median elapsed time includes the timed-out attempt. Writer costs are separate and unpriced here.

| Stage | Model | Responses / attempts | Median | Input / output tokens | Reported cost |
| --- | --- | ---: | ---: | ---: | ---: |
| Initial record | Gemini | 44/44 | 223 ms | 21,866 / 0 | $0.002187 |
| Initial record | Microsoft | 43/44 | 312 ms | 20,153 / 43 | $0.000846 |
| Role suite including long passes | Gemini | 89/89 | 223 ms | 90,633 / 0 | $0.009063 |
| Role suite including long passes | Microsoft | 89/89 | 309 ms | 90,989 / 119 | $0.003822 |

With a host-provided `OPENROUTER_API_KEY`, run the two commands from the repository root. They send synthetic data to live providers and print summaries. Offline tests use fake transports. To evaluate the separate retry idea, pass a host-owned writer to `regeneration_controls(writer)`, then use `retry_views(rows, controls)` with the initial rows from `evaluate`. Read the projected responses independently. New generation and timing can change the outcome.

```sh
uv run python packages/maf-compaction/tests/value_free_qualification.py --model gemini
uv run python packages/maf-compaction/tests/value_free_qualification.py --model microsoft
```
