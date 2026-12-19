"""Check source distributions for non-POSIX tar headers before upload."""

from __future__ import annotations

import argparse
import gzip
import tarfile
from pathlib import Path

_BLOCK = 512
_POSIX_MAGIC_VERSION = b"ustar\x0000"


def check_headers(path: Path) -> None:
    """Check physical headers, including extension records hidden by TarFile iteration."""
    with gzip.open(path, "rb") as archive:
        offset = 0
        while True:
            block = archive.read(_BLOCK)
            if offset and block == bytes(_BLOCK):
                return
            member = tarfile.TarInfo.frombuf(block, "utf-8", "strict")
            if block[257:265] != _POSIX_MAGIC_VERSION or member.type not in (
                tarfile.REGTYPE,
                tarfile.DIRTYPE,
                tarfile.XHDTYPE,
                tarfile.XGLTYPE,
            ):
                raise ValueError(
                    f"non-PAX tar header at byte {offset} ({member.name!r}). "
                    "Check the uv_build requirement in pyproject.toml."
                )
            if member.size < 0:
                raise ValueError(f"negative member size at byte {offset}")
            offset += _BLOCK + ((member.size + _BLOCK - 1) // _BLOCK) * _BLOCK
            archive.seek(offset)


def main() -> None:
    """Fail the build on the first incompatible source distribution."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdists", type=Path, nargs="+")
    for path in parser.parse_args().sdists:
        try:
            check_headers(path)
        except (tarfile.HeaderError, ValueError, OSError, EOFError) as error:
            parser.error(f"{path}: {error}")


if __name__ == "__main__":
    main()
