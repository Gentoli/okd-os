"""Check actual DNF4 transaction origins, including same-NEVRA substitutions."""
from pathlib import Path
import sqlite3
import sys


def verify(expected_path, history_dir):
    required = {}
    for line in Path(expected_path).read_text().splitlines():
        name, epoch, version, release, arch, _, _ = line.split()
        required[name] = (int(epoch), version, release, arch)
    if not required:
        raise ValueError("Empty inventory")

    # libdnf/transaction/Types.hpp: DONE and the forward actions install,
    # downgrade, upgrade and reinstall. Ignore the outgoing side of replacements.
    uri = (Path(history_dir) / "history.sqlite").resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True)
    try:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Corrupt DNF history")
        origins = {}
        for row in db.execute("""
            SELECT p.name, p.epoch, p.version, p.release, p.arch, r.repoid, t.id
              FROM trans_item AS i
              JOIN trans AS t ON t.id = i.trans_id
              JOIN rpm AS p ON p.item_id = i.item_id
              LEFT JOIN repo AS r ON r.id = i.repo_id
             WHERE t.state = 1 AND i.action IN (1, 2, 6, 9)
             ORDER BY t.id, i.id
        """):
            name, epoch, version, release, arch, repo, transaction = row
            if name in required:
                origins[name] = ((int(epoch or 0), version, release, arch), repo, transaction)
    finally:
        db.close()

    for name, identity in required.items():
        if name not in origins or origins[name][:2] != (identity, "okd-rpm-build"):
            raise ValueError(f"{name}: expected local {identity}, got {origins.get(name)}")
        print(name, *origins[name])


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: provenance.py EXPECTED HISTORY_DIR")
    verify(Path(sys.argv[1]), Path(sys.argv[2]))
