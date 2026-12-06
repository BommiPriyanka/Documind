"""Compare PostgreSQL storage keys with private files without modifying either."""
import time

from sqlalchemy import select

from .database import STORAGE, Session
from .models import versions


if __name__ == "__main__":
    # Exclude files from recent uploads, including transactions still committing.
    cutoff = time.time() - 3600
    with Session() as db:
        keys = set(db.scalars(select(versions.c.storage_key)))
    candidates = {
        path.name for path in STORAGE.glob("*.pdf")
        if path.is_file() and path.stat().st_mtime < cutoff
    }
    for key in sorted(candidates - keys):
        print(f"Unreferenced PDF: {key}")
    for temp in STORAGE.glob(".incoming-*"):
        if temp.is_file() and temp.stat().st_mtime < cutoff:
            print(f"Interrupted upload: {temp.name}")
    for key in sorted(keys):
        if not (STORAGE / key).is_file():
            print(f"Missing PDF: {key}")
