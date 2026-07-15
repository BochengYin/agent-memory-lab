# Step 1 — Reimplement `Config.from_object` and `Config.from_pyfile`

Two methods in `src/flask/config.py` currently raise `NotImplementedError`.
Reimplement them so they behave exactly as Flask 2.3.3 — application code and
other parts of this codebase (for example `from_envvar`) rely on their exact
behavior, including edge cases and error messages.

```python
def from_object(self, obj: object | str) -> None: ...
def from_pyfile(self, filename: str | os.PathLike, silent: bool = False) -> bool: ...
```

- `from_object` updates the config from an object's attributes. `obj` may be
  an object, a class, or an import string resolved with
  `werkzeug.utils.import_string`.
- `from_pyfile` executes a Python file (path relative to the config's
  `root_path`) and updates the config from it. `silent` controls whether a
  missing file is an error, and the return value reports whether the file was
  loaded.

Match the real Flask behavior precisely; hidden acceptance tests exercise
normal use and edge cases. Only `src/flask/config.py` needs to change.
