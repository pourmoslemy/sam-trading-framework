from __future__ import annotations

import glob
import os


def cleanup_stale_locks(data_dir: str = "data") -> list[str]:
    """Remove stale SQLite lock files."""
    patterns = [
        f"{data_dir}/*.db-shm",
        f"{data_dir}/*.db-wal",
        f"{data_dir}/*.db-journal",
        f"{data_dir}/state/*.db-shm",
        f"{data_dir}/state/*.db-wal",
        f"{data_dir}/state/*.db-journal",
    ]

    removed: list[str] = []
    for pattern in patterns:
        for lock_file in glob.glob(pattern):
            try:
                os.remove(lock_file)
                removed.append(lock_file)
            except OSError as exc:
                print(f"Warning: Could not remove {lock_file}: {exc}")
    return removed


if __name__ == "__main__":
    removed_files = cleanup_stale_locks()
    print(f"Cleaned {len(removed_files)} stale lock files")
