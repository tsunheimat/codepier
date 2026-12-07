"""Durable bounded live output tails and encrypted-at-rest operation output.

Active streaming outputs write to ``operation_output_tails`` with encrypted
``sealed_output`` instead of repeatedly rewriting the wide ``operations`` row.
Terminal completion seals the final output onto ``operations.sealed_output``
and removes the live tail row in the same transaction. Legacy plaintext
``output`` values remain transparently readable without rewriting old rows.
"""
from __future__ import annotations

import time

OUTPUT_LIMIT = 131072
OUTPUT_STATES = frozenset({"queued", "running", "reconnecting", "cancelling", "unknown", "needs_review"})


def migrate(db):
    columns = {row[1] for row in db.execute("PRAGMA table_info(operations)")}
    if "sealed_output" not in columns:
        db.execute("ALTER TABLE operations ADD COLUMN sealed_output TEXT")
    if "terminal_output_chars" not in columns:
        db.execute("ALTER TABLE operations ADD COLUMN terminal_output_chars INTEGER")
    db.execute("""CREATE TABLE IF NOT EXISTS operation_output_tails (
        id TEXT PRIMARY KEY REFERENCES operations(id) ON DELETE CASCADE,
        output_seq INTEGER NOT NULL CHECK(output_seq >= 0),
        output TEXT NOT NULL DEFAULT '' CHECK(length(output) <= 131072),
        sealed_output TEXT,
        output_chars INTEGER NOT NULL DEFAULT 0)""")
    tail_cols = {row[1] for row in db.execute("PRAGMA table_info(operation_output_tails)")}
    if "sealed_output" not in tail_cols:
        db.execute("ALTER TABLE operation_output_tails ADD COLUMN sealed_output TEXT")
    if "output_chars" not in tail_cols:
        db.execute("ALTER TABLE operation_output_tails ADD COLUMN output_chars INTEGER NOT NULL DEFAULT 0")
    db.execute("""CREATE INDEX IF NOT EXISTS operations_project_recent
        ON operations(space_id,project_id,created DESC,state,owner_user_id,visibility,grant_id)""")
    db.execute("""CREATE INDEX IF NOT EXISTS operations_project_active
        ON operations(space_id,project_id,state,owner_user_id,visibility,grant_id)""")
    db.execute("""CREATE INDEX IF NOT EXISTS operations_device_active
        ON operations(device_id,state)""")


def output_window(text: str, limit: int, offset: int | None = None) -> tuple[str, int]:
    """Slice exact explicit [offset, offset+limit) ranges, or line-aligned tail."""
    if not limit or not text:
        return "", (offset if offset is not None else len(text))
    if offset is not None:
        start = max(0, min(offset, len(text)))
        return text[start : start + limit], start
    start = max(0, len(text) - limit)
    if start and text[start - 1] != "\n":
        boundary = text.find("\n", start) + 1
        if start < boundary < len(text):
            start = boundary
    return text[start:], start


class OperationOutput:
    def __init__(self, store):
        self.store = store

    def _decode(self, row_dict: dict) -> str:
        sealed = row_dict.get("sealed_output")
        if sealed:
            return self.store.decrypt(sealed)
        return row_dict.get("output") or ""

    def read_text(self, op_row: dict) -> str:
        if op_row.get("state") in OUTPUT_STATES:
            tail = self.store.one(
                "SELECT output_seq, output, sealed_output FROM operation_output_tails WHERE id=?",
                (op_row["id"],),
            )
            if tail and tail["output_seq"] == op_row.get("output_seq"):
                return self._decode(tail)
        return self._decode(op_row)

    def write_live(self, op_row: dict, *, text: str, snapshot: bool, seq: int | None = None) -> int | None:
        op_id = op_row["id"]
        with self.store.transaction():
            current = self.store.one("SELECT id, state, output, sealed_output, output_seq FROM operations WHERE id=?", (op_id,))
            if not current or current["state"] not in OUTPUT_STATES:
                return None
            if snapshot:
                if type(seq) is not int or seq <= current["output_seq"]:
                    return None
                merged = str(text or "")[-OUTPUT_LIMIT:]
                next_seq = seq
            else:
                prior = self.read_text(current)
                merged = (prior + str(text or "")[:8192])[-OUTPUT_LIMIT:]
                next_seq = current["output_seq"] + 1
            sealed = self.store.encrypt(merged) if merged else None
            self.store.db.execute(
                """INSERT INTO operation_output_tails(id, output_seq, output, sealed_output, output_chars)
                   VALUES(?, ?, '', ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     output_seq=excluded.output_seq,
                     output='',
                     sealed_output=excluded.sealed_output,
                     output_chars=excluded.output_chars""",
                (op_id, next_seq, sealed, len(merged)),
            )
            self.store.db.execute(
                "UPDATE operations SET output='', sealed_output=NULL, output_seq=?, updated=? WHERE id=?",
                (next_seq, time.time(), op_id),
            )
            return next_seq

    def prepare_terminal(self, op_row: dict, raw_output: str | None) -> tuple[str, str | None, int]:
        prior = self.read_text(op_row)
        final_text = str(raw_output if raw_output is not None else prior)[-OUTPUT_LIMIT:]
        sealed = self.store.encrypt(final_text) if final_text else None
        changed_flag = int(final_text != prior)
        return final_text, sealed, changed_flag

    def cleanup_tail(self, operation_id: str):
        self.store.db.execute("DELETE FROM operation_output_tails WHERE id=?", (operation_id,))
