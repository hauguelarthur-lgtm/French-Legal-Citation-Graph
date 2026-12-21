"""Extract the configured codes from the LEGI full dump."""

import re
import shutil
import subprocess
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


def extract_codes(dump: Path, code_ids: list[str], out_dir: Path) -> dict[str, Path]:
    """Extract each code to `out_dir/<code_id>`, reading the archive at most once.

    Codes already extracted are skipped. Extraction goes to a temporary folder that is renamed
    at the end, so an interrupted run is never mistaken for a complete one.
    """
    targets = {c: out_dir / c for c in code_ids}
    todo = [c for c, p in targets.items() if not p.exists()]
    if not todo:
        return targets

    tmp = out_dir / ".partial"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    # GNU tar is much faster than tarfile on an archive with this many members.
    subprocess.run(
        ["tar", "-xzf", dump, "-C", tmp, "--no-same-owner", "--wildcards"]
        + [f"*/{c}/*" for c in todo],
        check=True,
    )
    for c in todo:
        found = [p for p in tmp.rglob(c) if p.is_dir()]
        if len(found) != 1:
            raise RuntimeError(f"Expected one folder for {c} in {dump.name}, found {len(found)}")
        found[0].rename(targets[c])
    shutil.rmtree(tmp)
    return targets
