import os
import sqlite3
import sys
from contextlib import closing

DB = os.getenv("BOT_DB", "adminbot.db")


def connect():
    if DB != ":memory:":
        fd = os.open(DB, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    return db


def migrate():
    with closing(connect()) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner INTEGER NOT NULL, channel INTEGER NOT NULL,
                    due INTEGER NOT NULL, payload TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'pending'
                );
                CREATE INDEX by_due ON jobs(status, due);
                PRAGMA user_version=1;
                COMMIT;
            """)
        elif version != 1:
            raise RuntimeError("Unsupported schema")


def check():
    with closing(connect()) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise RuntimeError("Run python jobs.py migrate first")
        db.execute("SELECT id, owner, channel, due, payload, revision, status FROM jobs LIMIT 0")


def query(sql, args=()):
    with closing(connect()) as db, db:
        return db.execute(sql, args).fetchall()


def save(owner, channel, due, payload, key=None):
    if key is None:
        return query("INSERT INTO jobs(owner,channel,due,payload) VALUES(?,?,?,?) RETURNING id",
                     (owner, channel, due, payload))
    return query("""UPDATE jobs SET due=?, payload=?, revision=revision+1
                    WHERE id=? AND revision=? AND owner=? AND channel=?
                    AND status='pending' RETURNING id""",
                 (due, payload, *key, owner, channel))


def pending(owner, channel):
    return query("""SELECT * FROM jobs WHERE owner=? AND channel=?
                    AND status IN ('pending','sending','unknown','failed') ORDER BY due""",
                 (owner, channel))


def select_job(owner, channel, key, cancel=False):
    action = "UPDATE jobs SET status='cancelled'" if cancel else "SELECT * FROM jobs"
    return query(action + """ WHERE id=? AND revision=? AND owner=? AND channel=?
                             AND status='pending'""" + (" RETURNING id" if cancel else ""),
                 (*key, owner, channel))


def claim(now, channel):
    # Persist the claim before any Telegram request, including across restarts.
    return query("""UPDATE jobs SET status='sending' WHERE id=(
                    SELECT id FROM jobs WHERE status='pending' AND due<=? AND channel=?
                    ORDER BY due,id LIMIT 1) AND status='pending' RETURNING *""", (now, channel))


def finish(job_id, status):
    query("UPDATE jobs SET status=? WHERE id=? AND status='sending'", (status, job_id))


if __name__ == "__main__":
    if sys.argv[1:] == ["migrate"]:
        migrate()
    elif len(sys.argv) == 3 and sys.argv[1] == "backup":
        check()
        with open(sys.argv[2], "xb") as output:
            os.fchmod(output.fileno(), 0o600)
        with closing(connect()) as db, closing(sqlite3.connect(sys.argv[2])) as target:
            db.backup(target)
    else:
        sys.exit("jobs.py migrate | backup DESTINATION")
