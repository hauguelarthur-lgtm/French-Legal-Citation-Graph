"""Read the LEGI full dump as a stream: extracting its 5.9 million entries would be too slow."""

import re
import subprocess
from collections.abc import Iterator
from datetime import date
from pathlib import Path

DUMP_RE = re.compile(r"Freemium_legi_global_(\d{4})(\d{2})(\d{2})-\d+\.tar\.gz$")


def find_dump(raw_dir: Path) -> tuple[Path, date]:
    """Return the most recent full dump under `raw_dir` and its date."""
    dumps = [
        (date(*map(int, m.groups())), p)
        for p in raw_dir.rglob("*.tar.gz")
        if (m := DUMP_RE.search(p.name))
    ]
    if not dumps:
        raise FileNotFoundError(f"No Freemium_legi_global_*.tar.gz under {raw_dir}")
    day, path = max(dumps)
    return path, day


def iter_members(dump: Path, prefix: str = "LEGIARTI") -> Iterator[tuple[str, bytes]]:
    """Yield (file name, content) for the files whose name starts with `prefix`.

    This reads tar headers directly: `tarfile` builds an object per member, which is far slower.
    Raises if the archive is truncated or corrupt.
    """
    proc = subprocess.Popen(["gzip", "-dc", str(dump)], stdout=subprocess.PIPE, bufsize=1 << 20)
    read = proc.stdout.read
    long_name = None
    finished = False
    try:
        while len(header := read(512)) == 512:
            if header[0] == 0:  # end-of-archive marker
                finished = True
                while read(1 << 20):  # let gzip check the rest of the file
                    pass
                break
            size = int(header[124:136].strip(b"\0 ") or b"0", 8)
            kind = header[156:157]
            body = read((size + 511) // 512 * 512) if size else b""
            if len(body) < size:
                break
            if kind == b"L":  # GNU: the name of the next member
                long_name = body[:size].rstrip(b"\0")
                continue
            if kind == b"x":  # PAX: same, as "<len> path=<name>\n"
                if m := re.search(rb"\d+ path=([^\n]+)\n", body[:size]):
                    long_name = m[1]
                continue
            name = long_name or header[:100].rstrip(b"\0")
            long_name = None
            base = name.rsplit(b"/", 1)[-1].decode()
            if kind in (b"0", b"\0") and base.startswith(prefix):
                yield base, body[:size]
        if not finished or proc.wait() != 0:
            raise RuntimeError(f"{dump.name} is truncated or corrupt")
    finally:
        proc.stdout.close()
        proc.kill()
        proc.wait()
