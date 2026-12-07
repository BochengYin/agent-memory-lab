# Scenario sources

These fixtures pin the starting trees and evaluator inputs used in the
[research runbook](../../docs/research/runbook.md). The synthetic Memory Probe
scenarios were authored for this lab. The six repository scenarios below use
tasks from the [SWE-ContextBench dataset](https://huggingface.co/datasets/jiayuanz3/SWEContextBench/tree/5bec275a2095768a53ac804ae4fdf90b1723b8af).
The dataset lists MIT terms. The repository snapshots retain the terms of
their upstream projects.

| Scenario | Starting snapshots | Upstream license in the bundle |
| --- | ---: | --- |
| Astropy | 10 | BSD 3-Clause |
| Matplotlib | 10 | Matplotlib's license agreement and accompanying notices |
| Pylint | 10 | GPL version 2 text and the logo attribution |
| pytest | 10 | MIT |
| scikit-learn | 10 | BSD 3-Clause |
| xarray | 2 | Apache 2.0 and accompanying notices |

Each scenario's `private/source_metadata.json` records its upstream task IDs
and revisions. The Git bundles hold reconstructed starting-tree snapshots,
including upstream license files. A scenario's test patches and selectors
are evaluator inputs. The accompanying reports publish aggregate results.
