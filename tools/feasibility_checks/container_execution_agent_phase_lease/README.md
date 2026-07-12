# Agent-phase lease and close barrier

Uses only synthetic local processes. It exercises normal return, Agent timeout,
parser error, and transport exception through the same successful close barrier,
then exercises a barrier timeout that forces destruction and forbids evaluation.
It also proves the close deadline starts after the Agent phase ends.

```bash
python3 check.py
```
