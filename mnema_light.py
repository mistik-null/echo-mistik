# SPDX-License-Identifier: Apache-2.0
"""Echo's local, single-owner store for confirmed facts and reviewable suggestions."""
import hashlib
import json
import os
import re
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


class MemoryInput(ValueError):
    """The requested key, value or operation is invalid."""


class MemoryConflict(ValueError):
    """An explicit change would overwrite a different or newer decision."""


class MemoryMissing(LookupError):
    """The requested fact or suggestion is no longer available."""


def clean(text, maximum, field):
    if not isinstance(text, str):
        raise MemoryInput(f"Enter a {field}.")
    text = " ".join(unicodedata.normalize("NFKC", text).split())
    if not 0 < len(text) <= maximum:
        raise MemoryInput(f"The {field} must have 1–{maximum} characters.")
    return text


def proposal_id_for_content(topic, value):
    # Keep a decision about this candidate without retaining dismissed text.
    pair = [topic, " ".join(unicodedata.normalize("NFKC", value).casefold().split())]
    return hashlib.sha256(json.dumps(pair, ensure_ascii=False).encode("utf-8")).hexdigest()


def now_iso():
    return datetime.now(timezone.utc).isoformat()


STOP_WORDS = set("a an and are as at be can do does for from how i in is it me my of on or our please the this to we what which with you your".split())


def tokens(text):
    return set(re.findall(r"[^\W_]+", text.casefold())) - STOP_WORDS


SCHEMA = (
    """CREATE TABLE state (id INTEGER PRIMARY KEY CHECK(id=1), epoch INTEGER NOT NULL DEFAULT 0,
       sessions INTEGER NOT NULL DEFAULT 0, last_seen TEXT, suggest_after REAL NOT NULL DEFAULT 0,
       reflect_after REAL NOT NULL DEFAULT 0, purge_legacy INTEGER NOT NULL DEFAULT 0)""",
    "INSERT INTO state(id) VALUES(1)",
    """CREATE TABLE facts (key TEXT PRIMARY KEY, label TEXT NOT NULL, value TEXT,
       revision INTEGER NOT NULL, source TEXT NOT NULL, updated TEXT NOT NULL)""",
    """CREATE TABLE proposals (id INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT NOT NULL,
       label TEXT NOT NULL, value TEXT NOT NULL, source TEXT NOT NULL,
       UNIQUE(topic,value))""",
    """CREATE TABLE changes (revision INTEGER PRIMARY KEY, previous INTEGER, key TEXT NOT NULL,
       action TEXT NOT NULL, source TEXT NOT NULL, updated TEXT NOT NULL)""",
    "CREATE INDEX changes_by_key ON changes(key, revision)",
    """CREATE TABLE journal (id INTEGER PRIMARY KEY, text TEXT NOT NULL,
       source TEXT NOT NULL, timestamp TEXT NOT NULL)""",
)


class MnemaLight:
    def __init__(self, directory):
        self.directory = Path(directory).expanduser().resolve()
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.directory / "echo_mnema_light.sqlite3"
        self.legacy_files = (self.directory / "echo_long_memory.json", self.directory / "echo_dreams.json")
        # Give a newly created database owner-only permissions on POSIX.
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        with self.transaction(write=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for query in SCHEMA:
                    db.execute(query)
                self._import_legacy(db)
            if version in (0, 1):
                db.execute("CREATE TABLE resolved_proposals (fingerprint TEXT PRIMARY KEY)")
                db.execute("PRAGMA user_version=2")
            elif version != 2:
                raise RuntimeError(f"Unsupported Mnema Light database version {version}.")
        self._finish_legacy_purge()

    @contextmanager
    def transaction(self, write=False):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _import_legacy(self, db):
        def read(path):
            if not path.exists():
                return {}
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("Expected an object")
                return data
            except (UnicodeError, ValueError, OSError) as exc:
                raise RuntimeError(f"Cannot import {path.name}. Check the original file and restart.") from exc

        old = read(self.legacy_files[0])
        dreams = read(self.legacy_files[1])
        facts = old.get("facts", [])
        journal = dreams.get("thoughts", [])
        if not isinstance(facts, list) or not isinstance(journal, list):
            raise RuntimeError("The old Echo facts or dream journal has an unsupported format.")
        pairs = [("", v) for v in facts if isinstance(v, str) and v.strip()]
        if isinstance(old.get("user_name"), str) and old["user_name"].strip():
            pairs.append(("name", old["user_name"]))
        for label, value in pairs:
            db.execute("INSERT OR IGNORE INTO proposals(topic,label,value,source) VALUES(?,?,?,'legacy')",
                       (label, label, value.strip()))
        for item in journal[-120:]:
            if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
                db.execute("INSERT INTO journal(text,source,timestamp) VALUES(?,?,?)",
                           (item["text"], "legacy", str(item.get("timestamp") or "")))
        count = old.get("sessions", 0)
        seen = old.get("last_seen")
        db.execute("UPDATE state SET sessions=?, last_seen=? WHERE id=1",
                   (max(0, count) if type(count) is int else 0, seen if isinstance(seen, str) else None))

    @staticmethod
    def _epoch(db):
        return db.execute("SELECT epoch FROM state WHERE id=1").fetchone()[0]

    def generation(self):
        with self.transaction() as db:
            return self._epoch(db)

    def visit(self, new_session=False):
        with self.transaction(write=True) as db:
            db.execute("UPDATE state SET sessions=sessions+?,last_seen=? WHERE id=1",
                       (int(new_session), now_iso()))

    def get_public_status(self):
        with self.transaction() as db:
            state = db.execute("SELECT sessions,last_seen,epoch FROM state WHERE id=1").fetchone()
            count = db.execute("SELECT count(*) FROM facts WHERE value IS NOT NULL").fetchone()[0]
            pending = db.execute("SELECT count(*) FROM proposals").fetchone()[0]
            name = db.execute("SELECT value FROM facts WHERE key='name'").fetchone()
            return dict(state, facts_count=count, pending_count=pending,
                        user_name=name[0] if name else None, summary_preview="")

    def entries(self):
        with self.transaction() as db:
            return [dict(r) for r in db.execute("SELECT * FROM facts WHERE value IS NOT NULL ORDER BY label COLLATE NOCASE")]

    def lookup(self, label):
        key = clean(label, 80, "key").casefold()
        with self.transaction() as db:
            row = db.execute("SELECT * FROM facts WHERE key=?", (key,)).fetchone()
            return dict(row) if row else None

    def history(self, label):
        key = clean(label, 80, "key").casefold()
        with self.transaction() as db:
            return [dict(r) for r in db.execute(
                "SELECT revision,previous,action,source,updated FROM changes WHERE key=? ORDER BY revision", (key,))]

    def recall(self, label):
        row = self.lookup(label)
        return row if row and row["value"] is not None else None

    def snapshot(self, question, limit=None, budget=None):
        """Read one consistent view: matching facts first, then the most recent.
        The limit is a number of facts. The budget is a number of characters in keys and values;
        a fact that does not fit is skipped, so that shorter ones after it can still be included.
        """
        words = tokens(question)
        with self.transaction() as db:
            epoch = self._epoch(db)
            ranked = []
            for row in db.execute("SELECT label,value,revision FROM facts WHERE value IS NOT NULL"):
                score = 4 * len(words & tokens(row["label"])) + len(words & tokens(row["value"]))
                ranked.append((score, row["revision"], row["label"], row["value"]))
        ranked.sort(reverse=True)
        facts = []
        for _, _, label, value in ranked[:limit]:
            if budget is not None:
                size = len(label) + len(value)
                if size > budget:
                    continue
                budget -= size
            facts.append({"key": label, "value": value})
        return epoch, facts

    def change(self, action, label, value=None, expected=None, proposal_id=None):
        label = clean(label, 80, "key")
        key = label.casefold()
        if action not in {"remember", "correct", "forget"}:
            raise MemoryInput("Choose remember, correct or forget.")
        if "=" in label:
            raise MemoryInput("Use a key without an equals sign.")
        if expected is not None and type(expected) is not int:
            raise MemoryInput("The revision must be an integer.")
        if action != "forget":
            value = clean(value, 500, "value")
        else:
            value = None
        with self.transaction(write=True) as db:
            row = db.execute("SELECT * FROM facts WHERE key=?", (key,)).fetchone()
            active = bool(row and row["value"] is not None)
            source = "user"
            if proposal_id is not None:
                if action != "remember":
                    raise MemoryInput("A suggestion can only create a confirmed fact.")
                item = db.execute("SELECT source,topic,value FROM proposals WHERE id=?", (proposal_id,)).fetchone()
                if not item:
                    raise MemoryMissing("This suggestion has already been handled.")
                if row and not active:
                    raise MemoryConflict("This key was forgotten. Use Remember explicitly to restore it.")
                source = "confirmed " + item["source"]
                self._resolve_proposal(db, proposal_id, item)
            if expected is not None and (not row or expected != row["revision"]):
                raise MemoryConflict("This fact changed. Reload it before applying your edit.")
            if action == "forget" and row and not active:
                return dict(row)
            if action != "remember" and not active:
                raise MemoryMissing(f"No confirmed memory for {label}.")
            if active and value == row["value"]:
                return dict(row)
            if action == "remember" and active:
                raise MemoryConflict("This key already has a different value. Use Correct.")
            db.execute("UPDATE state SET epoch=epoch+1 WHERE id=1")
            revision = self._epoch(db)
            stamp = now_iso()
            db.execute("""INSERT INTO facts(key,label,value,revision,source,updated) VALUES(?,?,?,?,?,?)
                        ON CONFLICT(key) DO UPDATE SET label=excluded.label,value=excluded.value,
                        revision=excluded.revision,source=excluded.source,updated=excluded.updated""",
                       (key, label, value, revision, source, stamp))
            db.execute("INSERT INTO changes(revision,previous,key,action,source,updated) VALUES(?,?,?,?,?,?)",
                       (revision, row["revision"] if row else None, key, action, source, stamp))
            db.execute("DELETE FROM proposals WHERE topic=?", (key,))
            return dict(key=key, label=label, value=value, revision=revision, source=source, updated=stamp)

    def proposals(self):
        with self.transaction() as db:
            return [dict(r) for r in db.execute("SELECT id,label,value,source FROM proposals ORDER BY id")]

    @staticmethod
    def _resolve_proposal(db, proposal_id, item):
        fingerprint = proposal_id_for_content(item["topic"], item["value"])
        db.execute("INSERT OR IGNORE INTO resolved_proposals VALUES(?)", (fingerprint,))
        db.execute("DELETE FROM proposals WHERE id=?", (proposal_id,))

    def dismiss(self, proposal_id):
        with self.transaction(write=True) as db:
            item = db.execute("SELECT topic,value FROM proposals WHERE id=?", (proposal_id,)).fetchone()
            if item:
                self._resolve_proposal(db, proposal_id, item)

    def stage(self, candidates, epoch):
        if not isinstance(candidates, list):
            return
        with self.transaction(write=True) as db:
            if self._epoch(db) != epoch:
                return
            for item in candidates[:8]:
                if not isinstance(item, dict):
                    continue
                try:
                    label = clean(item.get("key"), 80, "key")
                    value = clean(item.get("value"), 500, "value")
                except MemoryInput:
                    continue
                key = label.casefold()
                if "=" in key or db.execute("SELECT 1 FROM facts WHERE key=?", (key,)).fetchone():
                    continue
                fingerprint = proposal_id_for_content(key, value)
                if db.execute("SELECT 1 FROM resolved_proposals WHERE fingerprint=?", (fingerprint,)).fetchone():
                    continue
                db.execute("""INSERT OR IGNORE INTO proposals(topic,label,value,source)
                              SELECT ?,?,?,'conversation' WHERE (SELECT count(*) FROM proposals)<100""",
                           (key, label, value))

    def reserve_job(self, job, epoch, delay):
        column = {"suggest": "suggest_after", "reflect": "reflect_after"}[job]
        now = time.time()
        with self.transaction(write=True) as db:
            return bool(db.execute(f"UPDATE state SET {column}=? WHERE id=1 AND epoch=? AND {column}<=?",
                                   (now + delay, epoch, now)).rowcount)

    def add_dream(self, value, source, epoch):
        if not isinstance(value, str) or not value.strip():
            return False
        value = " ".join(value.split())[:280]
        with self.transaction(write=True) as db:
            if self._epoch(db) != epoch:
                return False
            recent = db.execute("SELECT text FROM journal ORDER BY id DESC LIMIT 25")
            if any(row[0].casefold() == value.casefold() for row in recent):
                return False
            db.execute("INSERT INTO journal(text,source,timestamp) VALUES(?,?,?)", (value, source, now_iso()))
            db.execute("DELETE FROM journal WHERE id NOT IN (SELECT id FROM journal ORDER BY id DESC LIMIT 120)")
            return True

    def dream_status(self):
        with self.transaction() as db:
            count = db.execute("SELECT count(*) FROM journal").fetchone()[0]
            recent = list(db.execute("SELECT text,source,timestamp FROM journal ORDER BY id DESC LIMIT 3"))
            return {"dream_count": count, "recent_dreams": [dict(row) for row in reversed(recent)]}

    def clear(self):
        with self.transaction(write=True) as db:
            db.execute("DELETE FROM proposals")
            db.execute("DELETE FROM facts")
            db.execute("DELETE FROM changes")
            db.execute("DELETE FROM resolved_proposals")
            db.execute("DELETE FROM journal")
            db.execute("""UPDATE state SET epoch=epoch+1,sessions=0,last_seen=NULL,
                          suggest_after=0,reflect_after=0,purge_legacy=1 WHERE id=1""")
        self._finish_legacy_purge()

    def _finish_legacy_purge(self):
        # A crash while removing imported v0.2 files can be retried on the next launch.
        with self.transaction(write=True) as db:
            if db.execute("SELECT purge_legacy FROM state WHERE id=1").fetchone()[0]:
                for path in self.legacy_files:
                    path.unlink(missing_ok=True)
                db.execute("UPDATE state SET purge_legacy=0 WHERE id=1")
