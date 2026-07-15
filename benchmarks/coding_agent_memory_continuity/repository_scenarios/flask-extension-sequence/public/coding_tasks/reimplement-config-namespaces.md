# Step 3 — Reimplement `Config.get_namespace` and `Config.from_prefixed_env`

Two methods in `src/flask/config.py` currently raise `NotImplementedError`.
Reimplement them so they behave exactly as Flask 2.3.3.

```python
def from_prefixed_env(self, prefix: str = "FLASK", *, loads: t.Callable[[str], t.Any] = json.loads) -> bool: ...
def get_namespace(self, namespace: str, lowercase: bool = True, trim_namespace: bool = True) -> dict[str, t.Any]: ...
```

- `from_prefixed_env` loads config values from environment variables that
  start with the prefix (e.g. `FLASK_`), converting values in the standard
  Flask way, including its handling of nested keys.
- `get_namespace` returns a dict of the config options that share a
  namespace prefix, with the documented key-transformation options.

Regression note: the hidden acceptance suite for this step also re-runs the
step 1 config tests, so earlier behavior must keep working.

Match the real Flask behavior precisely; hidden acceptance tests exercise
normal use and edge cases. Only `src/flask/config.py` needs to change.
