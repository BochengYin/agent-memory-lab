# long-v1 evaluator images

`image-build.lock.json` binds every evaluator catalog route to its upstream
image, validated dependency base, admission layer inputs, and final Docker
content ID. The recipes never reference, rebuild, or retag the frozen core-v1
production image.

Verify the already-built local images without network access:

```bash
python tools/long_v1_evaluator_images/build.py verify
```

`build-validated` reconstructs the validated bases. The SWE image wrappers are
offline once the exact upstream images are local. SymPy installs its exact
pytest compatibility version, and Pandas builds the exact upstream revision;
those two paths fail unless `--allow-networked-build` is explicit. Pandas also
requires `--pandas-source` pointing at a clean checkout whose `HEAD` is exactly
`82fa27153e5b646ecdb78cfc6ecf3e1750443892`.

`build-admission` is network-disabled. It verifies the validated base content
ID before building and verifies the final content ID afterward. A digest drift
fails closed rather than changing the evaluator catalog.
