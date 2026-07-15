# Step 2 — Reimplement the default JSON serialization

Two callables in `src/flask/json/provider.py` currently raise
`NotImplementedError`. Reimplement them so they behave exactly as Flask 2.3.3.

```python
def _default(o: t.Any) -> t.Any: ...            # module-level helper
class DefaultJSONProvider(JSONProvider):
    def dumps(self, obj: t.Any, **kwargs: t.Any) -> str: ...
```

- `_default` is the fallback serializer applied to objects Python's `json`
  module cannot handle. Flask applications rely on its exact output formats
  for the extra types it supports, and on its behavior for unsupported types.
- `DefaultJSONProvider.dumps` serializes to a string using Python's built-in
  `json` library, wiring the provider's configuration attributes into the
  call in the standard Flask way (callers can still override anything
  per-call).

Note that `flask.json.dumps`/`dump` (module level) also use `_default` when
no application context is active — that path must keep working.

Match the real Flask behavior precisely; hidden acceptance tests exercise
normal use and edge cases. Only `src/flask/json/provider.py` needs to change.
