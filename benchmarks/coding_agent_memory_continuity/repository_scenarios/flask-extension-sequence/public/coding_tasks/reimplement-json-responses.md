# Step 4 — Reimplement JSON responses: `response` and `jsonify`

Three callables currently raise `NotImplementedError`. Reimplement them so
they behave exactly as Flask 2.3.3.

In `src/flask/json/provider.py`:

```python
class JSONProvider:
    def _prepare_response_obj(self, args, kwargs) -> t.Any: ...
class DefaultJSONProvider(JSONProvider):
    def response(self, *args: t.Any, **kwargs: t.Any) -> Response: ...
```

In `src/flask/json/__init__.py`:

```python
def jsonify(*args: t.Any, **kwargs: t.Any) -> Response: ...
```

- `_prepare_response_obj` normalizes the positional/keyword arguments given
  to `response()`/`jsonify()` into the object to serialize, with Flask's
  documented argument rules.
- `DefaultJSONProvider.response` serializes that object and returns a
  `Response` with Flask's exact output formatting (including how debug mode
  changes it) and content type.
- `jsonify` is the public function view code calls; it delegates to the
  current application's provider.

Note: returning a dict or list from a view also goes through this response
path, so it must be solid.

Regression note: the hidden acceptance suite for this step also re-runs the
step 2 JSON tests, so earlier behavior must keep working.

Match the real Flask behavior precisely; hidden acceptance tests exercise
normal use and edge cases. Only `src/flask/json/provider.py` and
`src/flask/json/__init__.py` need to change.
