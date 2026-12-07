# Memory-rule search results through Dec 7, 2026

The experiments below compared ways to select and apply experience cards during coding tasks. Each task had fixed target and regression checks. A delivery record shows what reached the implementation and review sessions. Whether either session used the card in its reasoning remained unknown.

## Nov 20 · Selector confirmation

An offline search tried changes to card selection and ranking. The adopted combination prioritized cards that matched the affected part of the code and required two concept matches. On four authored, Astropy-style tasks with a fixed history library, both policies passed all four targets and all four sets of regression checks. The original rule selected six cards in total. The candidate selected one. The CLI reported 1,087,548 input and output tokens across the original policy's implementation and review sessions and 940,101 across the candidate's, a 13.6% decrease.

The two changes were tested together. One execution per arm per task gives a pilot estimate of token savings for these tasks. [Selector search design](2026-11-20-multidimensional-memory-rule-rsi.zh.md) · [Rule search guide](../memory-rule-search.zh.md)

## Nov 24 to 26 · Online accumulation and transfer checks

| Study | Coverage | Target outcome | Memory observation |
| --- | --- | --- | --- |
| Online sequence across nine repositories | 81 positions closed in one memory-enabled sequence per repository | 58 passes, 20 failures, three unknown | 52 cards written. Both roles received earlier cards on 13 later positions. |
| Frozen-card matched comparison | 13 target pairs with evaluation and delivery evidence | One gain, zero reversals, 12 ties | Memory condition received the original cards. Empty condition had no card. |
| Selector diagnostic across nine repositories | Nine new runs compared with earlier runs of the same tasks | Across the six changed inputs, six target ties | Three inputs were unchanged. Runs took place at different times. |
| Adapted Continual Learning Bench run | 16 matched target pairs on two repositories | Two memory-condition wins, zero reversals, 14 ties | Both wins occurred with empty delivery. One pair had delivery to both roles in the memory condition, and it tied. |

The benchmark survey proposed several public sources. The adapted Continual Learning Bench run used two repositories and its own matched protocol. The Nov 26 review of 174 later tasks across Continual Learning Bench, VibeMemBench and EvoAgentBench checked whether existing cards could inform concrete decisions. It identified gaps in writing and selecting cards. The review drew on public task material and existing cards, with prospective checks where a task was still unrun. It generated no new solver outcomes. [Benchmark survey and proposed protocol](2026-11-24-continual-coding-memory-benchmarks.zh.md)

## Nov 27 to Dec 7 · Repeated rule search on one xarray task

Each round crossed two rule configurations with two history inputs. The current and candidate rules each received the same original card in one cell and an empty library in the other. The candidate could advance within the development campaign when all four formal target verdicts were known, the candidate with memory passed while the current rule with memory failed, and the change did not reverse an empty-library success. Regression outcomes were tracked alongside the target verdicts.

| Evidence checkpoint | Observed result |
| --- | --- |
| Initial ten-round study | All 40 cells failed the target and passed the fixed regression checks. Zero candidates adopted. |
| Follow-on campaign at Dec 4 | 82 closed rounds and 328 started cells. All 322 scored cells failed the target and passed the fixed regression checks. Six cells remained unknown. Zero candidates adopted. |
| Follow-on campaign at the Dec 7 stop | 92 scientifically complete rounds, zero candidates adopted, and 22 cells unstarted. The final started round closed a no-memory control with a failed target and passing regression checks. The candidate with memory remained unscored. |

The follow-on campaign tested public checks and handoff between implementation and review. Some public checks changed from failure to success during repair. The repeated trials stayed on the same development task, and the original target evaluator governed adoption. The campaign stopped without a rule adoption or an independent estimate of transfer to new tasks. The Dec 4 checkpoint covers the follow-on campaign and excludes the original ten rounds. [Rule search guide](../memory-rule-search.zh.md) · [Research runbook](runbook.md)
