import tempfile
import unittest
from pathlib import Path

from file_index import FileIndex
import local_state


class FileIndexTests(unittest.TestCase):
    def test_refresh_search_update_and_stale_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "documents"
            root.mkdir()
            file = root / "notes.txt"
            file.write_text("Parrylex indexes local notes.", encoding="utf-8")
            index = FileIndex(Path(temporary) / "index.sqlite3")

            first = index.refresh([root])
            results = index.search("local notes")
            second = index.refresh([root])

            self.assertEqual(first["indexed_or_updated"], 1)
            self.assertEqual(results["count"], 1)
            self.assertEqual(second["unchanged"], 1)

            file.write_text("Revised searchable text.", encoding="utf-8")
            changed = index.refresh([root])
            self.assertEqual(changed["indexed_or_updated"], 1)
            self.assertEqual(index.search("Revised")["count"], 1)
            self.assertEqual(index.search("Parrylex")["count"], 0)

            file.unlink()
            removed = index.refresh([root])
            self.assertEqual(removed["removed_stale"], 1)
            self.assertEqual(index.status()["indexed_files"], 0)

    def test_incomplete_refresh_does_not_delete_stale_index_entries(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "documents"
            root.mkdir()
            (root / "notes.txt").write_text("retain this", encoding="utf-8")
            index = FileIndex(Path(temporary) / "index.sqlite3")
            index.refresh([root])

            result = index.refresh([root], max_files=1, time_limit=1)

            self.assertEqual(result["removed_stale"], 0)
            self.assertEqual(index.search("retain")["count"], 1)


class LocalStateTests(unittest.TestCase):
    def test_goal_progress_and_undo_history_persist(self):
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "state.sqlite3"
            goal_id = local_state.create_goal(
                "Create a test file", ["Create folder", "Create file"],
                db_path=database,
            )
            local_state.begin_goal_step(goal_id, 0, db_path=database)
            local_state.complete_goal_step(goal_id, 0, db_path=database)
            local_state.set_goal_status(goal_id, "paused", db_path=database)

            goal = local_state.get_latest_resumable_goal(db_path=database)
            self.assertEqual(goal["id"], goal_id)
            self.assertEqual(goal["next_step"], 1)
            self.assertIsNone(goal["active_step"])
            self.assertEqual(goal["status"], "paused")

            undo_id = local_state.record_file_undo(
                "Created notes.txt",
                [{"op": "remove", "path": "notes.txt"}],
                db_path=database,
            )
            self.assertEqual(
                local_state.get_latest_file_undo(db_path=database)["id"],
                undo_id,
            )
            local_state.mark_file_undo_done(undo_id, db_path=database)
            self.assertIsNone(local_state.get_latest_file_undo(db_path=database))


if __name__ == "__main__":
    unittest.main()
