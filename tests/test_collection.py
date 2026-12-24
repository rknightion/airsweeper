import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from airsweeper.web.collection import DB, connect, edit, example, transfer


def test_merge_and_backup(tmp_path: Path):
    root = tmp_path / "library"
    with closing(connect(root)) as db, db:
        for slug in ("a", "b", "c"):
            db.execute("INSERT INTO entries(slug,name) VALUES(?,?)", (slug, slug))
        example(db, "a", "one", 1, {}, {"audio": (".wav", b"test")})
        edit(db, "pin", "a", "one")
        edit(db, "rename", "a", "Name")
        edit(db, "note", "a", "Keep")
        edit(db, "merge", "a", "b")
        edit(db, "merge", "b", "c")
        for score in range(2, 7):
            example(db, "c", str(score), score, {}, {})
    backup = tmp_path / "backup"
    transfer(root, backup, restore=False)
    dest = tmp_path / "restore"
    transfer(backup, dest, restore=True)
    with closing(sqlite3.connect(dest / DB)) as restored:
        assert restored.execute("SELECT corrected,note FROM entries WHERE slug='c'").fetchone() == (
            "Name",
            "Keep",
        )
        assert restored.execute("SELECT target FROM entries WHERE slug='a'").fetchone() == ("c",)
        assert restored.execute("SELECT quality FROM examples ORDER BY quality").fetchall() == [
            (1,),
            (4,),
            (5,),
            (6,),
        ]
        assert restored.execute("SELECT data FROM media").fetchone() == (b"test",)
    (backup / DB).write_bytes(b"broken")
    with pytest.raises(ValueError, match="checksum"):
        transfer(backup, tmp_path / "bad", restore=True)
