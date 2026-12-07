"""Durable bounded live output tails and character-range log pagination.

Active streaming outputs write plaintext chunks to ``operation_output_tails``
instead of repeatedly rewriting the wide ``operations`` row. Terminal completion
persists the final bounded output on ``operations.output`` and deletes the live
tail row in the same transaction.
"""
from __future__ import annotations

import time

OUTPUT_LIMIT = 131072
OUTPUT_STATES = frozenset({"queued", "running", "reconnecting", "cancelling", "unknown", "needs_review"})
LEGACY_SEALED_COLUMNS = (("operations", "sealed_output"), ("operation_output_tails", "sealed_output"))


def unseal_legacy_outputs(store) -> int:
    """Migrate any legacy v2.2 `sealed_output` ciphertext rows to plaintext `output`."""
    migrated = 0
    for table, column in LEGACY_SEALED_COLUMNS:
        cols = {row[1] for row in store.db.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            continue
        cursor = store.db.execute(
            f"SELECT id, output, {column} FROM {table} WHERE {column} IS NOT NULL AND {column} != ''"
        )
        while rows := cursor.fetchmany(128):
            for row in rows:
                plain = (row["output"] or store.decrypt(row[column]))[-OUTPUT_LIMIT:]
                if table == "operation_output_tails":
                    store.db.execute(
                        f"UPDATE {table} SET output=?, {column}=NULL, output_chars=? WHERE id=?",
                        (plain, len(plain), row["id"]),
                    )
                else:
                    store.db.execute(
                        f"UPDATE {table} SET output=?, {column}=NULL WHERE id=?",
                        (plain, row["id"]),
                    )
                migrated += 1
    return migrated


def migrate(db):
    columns = {row[1] for row in db.execute("PRAGMA table_info(operations)")}
    if "terminal_output_chars" not in columns:
        db.execute("ALTER TABLE operations ADD COLUMN terminal_output_chars INTEGER")
    db.execute("""CREATE TABLE IF NOT EXISTS operation_output_tails (
        id TEXT PRIMARY KEY REFERENCES operations(id) ON DELETE CASCADE,
        output_seq INTEGER NOT NULL CHECK(output_seq >= 0),
        output TEXT NOT NULL DEFAULT '' CHECK(length(output) <= 131072),
        output_chars INTEGER NOT NULL DEFAULT 0)""")
    tail_cols = {row[1] for row in db.execute("PRAGMA table_info(operation_output_tails)")}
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
        plain = row_dict.get("output")
        if plain:
            return plain
        sealed = row_dict.get("sealed_output")
        if sealed:
            return self.store.decrypt(sealed)
        return ""

    def read_text(self, op_row: dict) -> str:
        if op_row.get("state") in OUTPUT_STATES:
            tail = self.store.one(
                "SELECT * FROM operation_output_tails WHERE id=?",
                (op_row["id"],),
            )
            if tail and tail["output_seq"] == op_row.get("output_seq"):
                return self._decode(tail)
        return self._decode(op_row)

    def write_live(self, op_row: dict, *, text: str, snapshot: bool, seq: int | None = None) -> int | None:
        op_id = op_row["id"]
        with self.store.transaction():
            current = self.store.one("SELECT * FROM operations WHERE id=?", (op_id,))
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
            self.store.db.execute(
                """INSERT INTO operation_output_tails(id, output_seq, output, output_chars)
                   VALUES(?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     output_seq=excluded.output_seq,
                     output=excluded.output,
                     output_chars=excluded.output_chars""",
                (op_id, next_seq, merged, len(merged)),
            )
            self.store.db.execute(
                "UPDATE operations SET output='', output_seq=?, updated=? WHERE id=?",
                (next_seq, time.time(), op_id),
            )
            return next_seq

    def prepare_terminal(self, op_row: dict, raw_output: str | None) -> tuple[str, int]:
        prior = self.read_text(op_row)
        final_text = str(raw_output if raw_output is not None else prior)[-OUTPUT_LIMIT:]
        changed_flag = int(final_text != prior)
        return final_text, changed_flag

    def cleanup_tail(self, operation_id: str):
        self.store.db.execute("DELETE FROM operation_output_tails WHERE id=?", (operation_id,))
