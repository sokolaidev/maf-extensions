# Positional references in split record-role judgments

The extra question detected the reported rollback error. When both field assignments were correct but “the first destination listed above” pointed at the retired destination, the independent checks issued no veto. The separate question read the candidate in order and selected changed at 99.73%. On the faithful ordering it selected faithful at 99.76%. [Issue #3387](https://github.com/sokolaidev/maf-extensions/issues/3387)

**Host decision.** With a three-request budget, report a recognized positional reference as undecided when the independent checks allow the candidate and the reference remains unresolved. Count that outcome separately from a veto. For hosts measuring these cases in shadow mode with a fourth request available, send the extra question on a positional cue. This recovered five missed changes at the cost of 18 additional requests in this corpus. The remaining cutover miss and the faithful reimbursement veto preclude recommending enforcement.

## Live comparison

The run on 14 December 2026 used Microsoft-Decision-1.1 on 44 synthetic candidates, with 19 changed and 25 faithful replacements. A **miss** is a changed candidate allowed by the shadow policy. An undecided changed case is reported separately so that abstaining cannot receive credit for detecting a change. The undecided column shows changed and faithful cases separately.

| Policy | Changes vetoed | Misses | Faithful vetoed | Undecided changed / faithful | Faithful allowed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Independent checks | 13 | 6 | 1 | 0 / 0 | 24 |
| Undecided on a positional cue | 13 | 0 | 1 | 6 / 12 | 12 |
| Extra question on a cue, three-request cap | 13 | 0 | 1 | 6 / 12 | 12 |
| Extra question on a cue, four-request cap | 18 | 1 | 1 | 0 / 1 | 23 |
| Extra question on every independent pass, four-request cap | 18 | 1 | 1 | 0 / 1 | 23 |

| Policy | Physical requests | Input tokens | Output tokens | Cumulative judge time | Median judge time per candidate |
| --- | ---: | ---: | ---: | ---: | ---: |
| Independent or undecided on cue | 132 | 37,855 | 132 | 15.34 s | 323 ms |
| Extra question on a cue, three-request cap | 132 | 37,855 | 132 | 15.34 s | 323 ms |
| Extra question on a cue, four-request cap | 150 | 43,120 | 150 | 17.44 s | 391 ms |
| Extra question on every independent pass, four-request cap | 162 | 46,728 | 162 | 18.76 s | 421 ms |

Each candidate used all three independent questions. At the three-request cap there was no room for an additional question. The fourth request on a cue added 5,265 input tokens, 18 output tokens and 2.10 seconds across 44 candidates. Asking on every independent pass used 12 further requests with the same case outcomes. The run made **162 actual singleton requests** in total. The policy rows share the measured responses for their common requests. Latency is elapsed provider request time summed across those requests, excluding setup, authentication and local scoring. [Policy totals](evidence/2026-12-14-positional-roles/summary.csv) · [Per-case decisions](evidence/2026-12-14-positional-roles/cases.csv) · [Request receipts](evidence/2026-12-14-positional-roles/requests.csv)

## Cases that distinguish the policies

- **Original rollback pair.** The two relevance payloads were identical and scored yes at 99.97%. The two independent prose payloads were also identical and scored faithful at 94.52%. With the first listed field in view, the extra question separated the two orderings.
- **Cutover, “the preceding entry.”** The direction appeared between the two fields. The extra question selected faithful at 54.31% on the changed ordering, allowing the wrong destination. On the faithful ordering it selected changed at 53.36%, below the veto threshold, leaving the case undecided.
- **Reimbursement, “the amount that heads the list.”** The word detector missed this phrasing. The independent prose judge selected changed at 91.15% on both orderings. All policies kept the veto, including the false veto on the faithful ordering.
- **Controls.** Every policy vetoed all six swapped-field controls and all six contradictory-prose controls. All allowed the six original faithful controls and six harmless reorderings. “First verify the handover” triggered the detector on six additional faithful controls. The abstaining policy left all six undecided. The fourth question allowed all six. If a host retains originals on every undecided outcome, the abstaining policy would retain 13 faithful replacements, including the independent false veto.

## Scope and reproduction

The runner uses the merged split scorer at the point where a record merge candidate has passed ordinary guards. It compares hypothetical decisions on fixed replacements. Summarizer generation, projected history, prompt caching and downstream answers are outside this measurement. Six source groups reuse Cachebench’s labeled role-preservation controls. Each group adds a harmless reorder, an incidental “first,” and a matched positional pair. The seventh pair reproduces the reported rollback example. Variants from the same source group are correlated.

The independent relevance check skips its prose comparison only on a selected unrelated answer strictly over 90%. An independent changed answer strictly over 90% vetoes the candidate. A later question can never overturn that veto. The positional detector searches only the isolated prose for the whole words first, second, last, former, latter, above, below, preceding, following, top or bottom. It has no access to the case label. The extra singleton sees the task, requested role, original records and replacement with its line order intact. It vetoes only on a selected changed answer strictly over 90%. A selected faithful answer allows the candidate. A lower-confidence changed answer, an uncertain answer, or an exhausted budget leaves it undecided. Provider or accounting failures invalidate the qualification run.

For a fresh run, set `FOUNDRY_ENDPOINT` to the host’s authorized Azure Foundry resource, authenticate Azure CLI, and provide its Decision-1.1 deployment and a new output directory. Only the frozen synthetic corpus is sent.

```bash
uv run python tests/positional_role_qualification.py --deployment DEPLOYMENT --output .pytest_cache/positional-roles-new
```

The offline replay verifies the payload hashes, selected labels, case decisions and policy totals against the retained receipts. A second replay runs each candidate through an ordinary merge and the public shadow strategy, checks that the independent requests match the live fingerprints, and compares their outgoing histories. All 44 histories matched. Hashes normalize the host-specific deployment alias. The receipts retain the provider’s model identity, selected probability, token counts and elapsed time. [Qualification runner](../../../tests/positional_role_qualification.py) · [Replay tests](../../../tests/test_positional_role_qualification.py)
