"""Build a redistributable helper and pristine rootfs from the pinned file profile."""

from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

from scripts.experiments.mxc_files_patch.qualification_runner import build_file_helper
from scripts.experiments.mxc_v1_patch.qualification_runner import helper, run


def main() -> None:
    """Archive only the executable with its embedded kernel and the verified upstream initrd."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--kernel-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    root.mkdir(exist_ok=False)
    build_file_helper(root, args.kernel_dir, {})
    run(
        root,
        "prepare-agent",
        sys.executable,
        "-m",
        "scripts.experiments.mxc_v1_patch.prepare_agent",
        "--destination",
        str(root / "agent"),
    )
    with zipfile.ZipFile(args.output, "x", zipfile.ZIP_DEFLATED, compresslevel=3) as bundle:
        bundle.write(helper(root), "helper")
        bundle.write(root / "agent/initrd.cpio", "initrd.cpio")


if __name__ == "__main__":
    main()
