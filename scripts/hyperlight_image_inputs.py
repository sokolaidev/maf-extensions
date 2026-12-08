"""Workspace wheels and runtime requirements installed by the Hyperlight probe image."""

from __future__ import annotations

import subprocess
from pathlib import Path

WHEELS = ("maf-sandbox", "maf-sandbox-hyperlight", "maf-sandbox-codeact")


def export_requirements(root: Path, destination: Path, *, frozen: bool = False) -> None:
    """Export the two runtime roots and their locked dependencies without workspace wheels."""
    subprocess.run(
        [
            "uv",
            "export",
            *(["--frozen", "--offline"] if frozen else ["--locked"]),
            "--no-dev",
            "--package",
            "maf-sandbox-hyperlight",
            "--package",
            "maf-sandbox-codeact",
            "--no-emit-workspace",
            "--no-header",
            "--output-file",
            str(destination),
        ],
        cwd=root,
        check=True,
        stdout=subprocess.DEVNULL,
    )
