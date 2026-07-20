from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from zipfile import ZipFile

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PINNED_PACKAGE_RELATIVE_PATH = Path(
    "agent_memory_lab/implementations/memory_mechanisms/" "pinned_assets/ai_wiki_b6607b0"
)
SELF_IMPROVEMENT_PINNED_PACKAGE_RELATIVE_PATH = Path(
    "agent_memory_lab/implementations/memory_mechanisms/"
    "pinned_assets/pskoett_self_improvement_20e64cec"
)
CODEX_WORKSPACE_WRITE_SECCOMP_PROFILE_RELATIVE_PATH = Path(
    "agent_memory_lab/execution/seccomp_profiles/" "codex_workspace_write_minimal_v1.json"
)


def test_pinned_mechanism_assets_are_present_in_built_wheel(tmp_path: Path) -> None:
    source_tree = tmp_path / "source"
    shutil.copytree(PROJECT_ROOT / "src", source_tree / "src")
    shutil.copy2(PROJECT_ROOT / "pyproject.toml", source_tree / "pyproject.toml")
    shutil.copy2(PROJECT_ROOT / "README.md", source_tree / "README.md")

    uv = shutil.which("uv")
    assert uv is not None, "the project packaging contract requires uv"
    completed = subprocess.run(
        [
            uv,
            "build",
            "--wheel",
            "--offline",
            "--out-dir",
            "dist",
        ],
        cwd=source_tree,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr

    wheel_path = next((source_tree / "dist").glob("*.whl"))
    with ZipFile(wheel_path) as wheel:
        wheel_files = set(wheel.namelist())

    package_prefix = PINNED_PACKAGE_RELATIVE_PATH.as_posix()
    pinned_source = PROJECT_ROOT / "src" / PINNED_PACKAGE_RELATIVE_PATH
    required_relative_paths = {
        "manifest.json",
        "LICENSE",
        *{
            path.relative_to(pinned_source).as_posix()
            for path in (pinned_source / ".agents" / "skills").rglob("*")
            if path.is_file()
        },
    }
    missing = {
        f"{package_prefix}/{relative_path}"
        for relative_path in required_relative_paths
        if f"{package_prefix}/{relative_path}" not in wheel_files
    }
    self_improvement_prefix = SELF_IMPROVEMENT_PINNED_PACKAGE_RELATIVE_PATH.as_posix()
    self_improvement_source = PROJECT_ROOT / "src" / SELF_IMPROVEMENT_PINNED_PACKAGE_RELATIVE_PATH
    self_improvement_required_relative_paths = {
        "adapter-transform.json",
        "manifest.json",
        "LICENSE",
        *{
            path.relative_to(self_improvement_source).as_posix()
            for path in (self_improvement_source / "upstream").rglob("*")
            if path.is_file()
        },
    }
    missing.update(
        f"{self_improvement_prefix}/{relative_path}"
        for relative_path in self_improvement_required_relative_paths
        if f"{self_improvement_prefix}/{relative_path}" not in wheel_files
    )
    if CODEX_WORKSPACE_WRITE_SECCOMP_PROFILE_RELATIVE_PATH.as_posix() not in wheel_files:
        missing.add(CODEX_WORKSPACE_WRITE_SECCOMP_PROFILE_RELATIVE_PATH.as_posix())
    assert missing == set()
