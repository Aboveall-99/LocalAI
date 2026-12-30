"""Incremental, local-only full-text indexing for selected folders."""

import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


TEXT_EXTENSIONS = {
    ".bat", ".cfg", ".csv", ".htm", ".html", ".ini", ".js", ".json",
    ".log", ".md", ".ps1", ".py", ".rst", ".toml", ".txt", ".xml",
    ".yaml", ".yml",
}
SKIP_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", "appdata", "node_modules",
    "system volume information", "$recycle.bin",
}
MAX_FILE_BYTES = 1_000_000


class FileIndex:
    def __init__(self, database):
        self.database = Path(database)

    @contextmanager
    def _connect(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS file_content
                USING fts5(path UNINDEXED, content)
            """)
        except sqlite3.OperationalError as error:
            connection.close()
            raise RuntimeError(
                "This Python SQLite build does not support FTS5."
            ) from error
        connection.execute("""
            CREATE TABLE IF NOT EXISTS file_metadata (
                path TEXT PRIMARY KEY,
                size INTEGER NOT NULL,
                modified_ns INTEGER NOT NULL
            )
        """)
        connection.commit()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def status(self):
        with self._connect() as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM file_metadata"
            ).fetchone()[0]
            size = connection.execute(
                "SELECT COALESCE(SUM(size), 0) FROM file_metadata"
            ).fetchone()[0]
        return {"indexed_files": count, "indexed_bytes": size,
                "database": str(self.database)}

    def clear(self):
        with self._connect() as connection:
            connection.execute("DELETE FROM file_content")
            connection.execute("DELETE FROM file_metadata")
        return {"success": True, "removed_files": True}

    def refresh(self, roots, max_file_bytes=MAX_FILE_BYTES,
                max_files=20000, time_limit=120):
        roots = [Path(root).resolve() for root in (roots or [])]
        if not roots:
            return {"error": "Choose at least one folder to index."}
        max_file_bytes = max(1, int(max_file_bytes))
        max_files = max(1, min(int(max_files), 100000))
        deadline = time.monotonic() + max(1, int(time_limit))
        seen, missing, indexed = set(), [], 0
        unchanged, skipped, errors = 0, 0, 0
        stopped = None

        with self._connect() as connection:
            for root in roots:
                if not root.is_dir():
                    missing.append(str(root))
                    continue
                for current, folders, files in os.walk(root, followlinks=False):
                    folders[:] = [
                        name for name in folders
                        if name.lower() not in SKIP_DIRS
                        and not (Path(current) / name).is_symlink()
                    ]
                    for name in files:
                        if time.monotonic() >= deadline:
                            stopped = "time limit"
                            break
                        path = Path(current) / name
                        if path.suffix.lower() not in TEXT_EXTENSIONS:
                            continue
                        try:
                            stats = path.stat()
                            resolved = str(path.resolve())
                            seen.add(resolved)
                            old = connection.execute(
                                "SELECT size, modified_ns FROM file_metadata WHERE path = ?",
                                (resolved,),
                            ).fetchone()
                            if (old and old["size"] == stats.st_size
                                    and old["modified_ns"] == stats.st_mtime_ns):
                                unchanged += 1
                                continue
                            if stats.st_size > max_file_bytes:
                                self._remove(connection, resolved)
                                skipped += 1
                                continue
                            text = self._read_text(path, max_file_bytes)
                            if text is None:
                                self._remove(connection, resolved)
                                skipped += 1
                                continue
                            self._replace(connection, resolved, text, stats)
                            indexed += 1
                            if indexed + unchanged + skipped >= max_files:
                                stopped = "file limit"
                                break
                        except (OSError, UnicodeError, sqlite3.Error):
                            errors += 1
                    if stopped:
                        break
                if stopped:
                    break

            stale = []
            if not stopped and not missing:
                for row in connection.execute("SELECT path FROM file_metadata"):
                    indexed_path = Path(row["path"])
                    for root in roots:
                        try:
                            indexed_path.relative_to(root)
                            if str(indexed_path) not in seen:
                                stale.append(str(indexed_path))
                            break
                        except ValueError:
                            continue
                for path in stale:
                    self._remove(connection, path)

        return {
            "success": True,
            "indexed_or_updated": indexed,
            "unchanged": unchanged,
            "skipped": skipped,
            "removed_stale": len(stale),
            "errors": errors,
            "missing_roots": missing,
            "stopped_early": stopped,
        }

    def search(self, query, limit=10):
        terms = re.findall(r"[\w'-]+", str(query), flags=re.UNICODE)
        if not terms:
            return {"error": "Give at least one searchable word."}
        match = " OR ".join(
            '"' + term.replace('"', '""') + '"' for term in terms
        )
        limit = max(1, min(int(limit), 50))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT path, snippet(file_content, 1, '', '', ' … ', 18) AS excerpt "
                "FROM file_content WHERE file_content MATCH ? "
                "ORDER BY bm25(file_content) LIMIT ?",
                (match, limit),
            ).fetchall()
        return {"count": len(rows), "results": [dict(row) for row in rows]}

    @staticmethod
    def _read_text(path, max_bytes):
        data = path.read_bytes()
        if len(data) > max_bytes or b"\x00" in data[:4096]:
            return None
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            return data.decode("utf-16", errors="replace")
        return data.decode("utf-8-sig", errors="replace")

    @staticmethod
    def _remove(connection, path):
        connection.execute("DELETE FROM file_content WHERE path = ?", (path,))
        connection.execute("DELETE FROM file_metadata WHERE path = ?", (path,))

    @staticmethod
    def _replace(connection, path, content, stats):
        FileIndex._remove(connection, path)
        connection.execute(
            "INSERT INTO file_content(path, content) VALUES (?, ?)",
            (path, content),
        )
        connection.execute(
            "INSERT INTO file_metadata(path, size, modified_ns) VALUES (?, ?, ?)",
            (path, stats.st_size, stats.st_mtime_ns),
        )
