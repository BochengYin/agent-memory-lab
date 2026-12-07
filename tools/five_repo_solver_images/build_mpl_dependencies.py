"""Build Matplotlib's own pinned public native dependencies once, offline."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

ARCHIVES = {
    "freetype-2.6.1.tar.gz": "0a3c7dfbda6da1e8fce29232e8e96d987ababbbf71ebc8c75659e4132c367014",
    "qhull-2020-src-8.0.2.tgz": "b5c2d7eb833278881b952c8a52d20179eab87766b00b865000469a45c1838b7e",
}
output = Path("/dependency-output")
with tempfile.TemporaryDirectory(prefix="new-five-mpl-deps-") as temporary:
    source = Path(temporary)
    for filename, expected in ARCHIVES.items():
        archive_path = Path("/dependency-inputs") / filename
        assert hashlib.sha256(archive_path.read_bytes()).hexdigest() == expected
        with tarfile.open(archive_path) as archive:
            assert all(not item.name.startswith("/") and ".." not in Path(item.name).parts for item in archive.getmembers())
            archive.extractall(source, filter="data")
    freetype = source / "freetype-2.6.1"
    environment = {**os.environ, "CFLAGS": "-fPIC -O2", "LDFLAGS": "", "MAKEFLAGS": "-j2"}
    subprocess.run(["./configure", "--with-zlib=no", "--with-bzip2=no", "--with-png=no", "--with-harfbuzz=no", "--enable-static", "--disable-shared"], cwd=freetype, env=environment, check=True, timeout=120)
    subprocess.run(["make", "-j2"], cwd=freetype, env=environment, check=True, timeout=240)
    destination = output / "freetype-2.6.1"
    shutil.copytree(freetype / "include", destination / "include")
    (destination / "objs/.libs").mkdir(parents=True)
    shutil.copyfile(freetype / "objs/.libs/libfreetype.a", destination / "objs/.libs/libfreetype.a")
    shutil.copytree(source / "qhull-2020.2", output / "qhull-2020.2")
    files = {path.relative_to(output).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in sorted(output.rglob("*")) if path.is_file()}
    (output / "dependency-manifest.json").write_text(json.dumps({
        "schema": "rsi-memory-v1.matplotlib-pinned-build-dependencies/v1", "archives": ARCHIVES,
        "freetype_version": "2.6.1", "freetype_linkage": "local-static", "qhull_version": "2020.2",
        "files": files, "candidate_source_used": False, "network": "none"}, sort_keys=True, indent=2) + "\n")
    print(json.dumps({"freetype_version": "2.6.1", "qhull_version": "2020.2", "public_dependency_files": len(files)}))
