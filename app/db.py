"""SQLite 连接管理与表结构。

设计要点：
- 每个请求一个连接（flask.g），isolation_level=None 进入自动提交模式，
  所有写操作由代码显式 BEGIN IMMEDIATE / COMMIT / ROLLBACK 控制，便于保证
  “退回整笔、不落任何数据”。
- 版本号（versions.id）全局单调递增；写事务都很短，靠 SQLite 串行化。
- 每个卷型一把内存锁（单进程部署），换表重算只阻塞本卷型，其他卷型的
  报送/发布不受影响。
"""
import os
import sqlite3
import threading

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS mapping_versions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_type    TEXT NOT NULL,
    uploaded_at   TEXT NOT NULL,
    filename      TEXT,
    active        INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS mapping_rows (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    mapping_version_id INTEGER NOT NULL REFERENCES mapping_versions(id),
    paper_qno          TEXT NOT NULL,
    paper_option       TEXT NOT NULL,
    bank_qno           TEXT NOT NULL,
    bank_option        TEXT NOT NULL,
    UNIQUE (mapping_version_id, paper_qno, paper_option)
);
CREATE TABLE IF NOT EXISTS reports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    site         TEXT NOT NULL,
    paper_type   TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    filename     TEXT
);
CREATE TABLE IF NOT EXISTS report_rows (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id    INTEGER NOT NULL REFERENCES reports(id),
    paper_qno    TEXT NOT NULL,
    paper_option TEXT NOT NULL,
    count        INTEGER NOT NULL
);
-- 同一考点同一卷型只有一行：指向最后生效的那次报送（重报即整表替换）。
CREATE TABLE IF NOT EXISTS effective_reports (
    site       TEXT NOT NULL,
    paper_type TEXT NOT NULL,
    report_id  INTEGER NOT NULL REFERENCES reports(id),
    PRIMARY KEY (site, paper_type)
);
-- 每个卷型最近一次重算出的“按题库题号/选项”的贡献与警告，发布版本时直接汇总。
CREATE TABLE IF NOT EXISTS paper_state (
    paper_type        TEXT PRIMARY KEY,
    mapping_version_id INTEGER,
    contribution_json TEXT NOT NULL DEFAULT '[]',
    warnings_json     TEXT NOT NULL DEFAULT '[]',
    computed_at       TEXT
);
-- 每次成功提交/换表发布一行：当时的汇总 CSV 快照，下载时直接取用、不重算。
CREATE TABLE IF NOT EXISTS versions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at     TEXT NOT NULL,
    trigger_type   TEXT NOT NULL,           -- 'submission' | 'mapping' | 'joint_submission'
    trigger_detail TEXT NOT NULL,           -- JSON
    csv_text       TEXT NOT NULL,
    meta_json      TEXT NOT NULL,
    warnings_json  TEXT NOT NULL DEFAULT '[]'
);
-- 教研员按考点+卷型录入的选做题名册（整表更换，历史留档）。
-- elective_json：至多 10 道选做题的卷面题号（与报送 CSV 的 paper_qno 同口径），有序。
CREATE TABLE IF NOT EXISTS rosters (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    site           TEXT NOT NULL,
    paper_type     TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    source         TEXT NOT NULL DEFAULT 'form',  -- 'json' | 'form_json' | 'csv' | 'joint'
    filename       TEXT,
    elective_json  TEXT NOT NULL DEFAULT '[]',
    payload_json   TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS roster_categories (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    roster_id    INTEGER NOT NULL REFERENCES rosters(id),
    category     TEXT NOT NULL,             -- 报名类别
    attendance   INTEGER NOT NULL,          -- 该类别实到人数
    questions_json TEXT NOT NULL DEFAULT '[]'  -- 该类别可答题号（选做题卷面题号子集）
);
-- 同一考点同一卷型只有一行：指向最后生效的名册（更换即整表替换）。
CREATE TABLE IF NOT EXISTS effective_rosters (
    site       TEXT NOT NULL,
    paper_type TEXT NOT NULL,
    roster_id  INTEGER NOT NULL REFERENCES rosters(id),
    PRIMARY KEY (site, paper_type)
);
-- 名册-报送核对留档（仅记录通过的核对；失败核对整体回滚、不落业务数据）。
CREATE TABLE IF NOT EXISTS roster_checks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    site        TEXT NOT NULL,
    paper_type  TEXT NOT NULL,
    roster_id   INTEGER REFERENCES rosters(id),
    report_id   INTEGER REFERENCES reports(id),
    mode        TEXT NOT NULL,              -- 'roster_only' | 'report_only' | 'joint'
    ok          INTEGER NOT NULL,
    result_json TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
"""


class PaperLockRegistry:
    """按卷型划分的互斥锁注册表（单进程内有效）。"""

    def __init__(self):
        self._guard = threading.Lock()
        self._locks = {}

    def get(self, paper_type):
        with self._guard:
            lock = self._locks.get(paper_type)
            if lock is None:
                lock = threading.Lock()
                self._locks[paper_type] = lock
            return lock


def get_db():
    if "db" not in g:
        path = current_app.config["DATABASE"]
        directory = os.path.dirname(os.path.abspath(path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA journal_mode = WAL")
        g.db = conn
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_schema():
    conn = get_db()
    conn.executescript(SCHEMA)


def init_app(app):
    app.teardown_appcontext(close_db)
    app.extensions["paper_locks"] = PaperLockRegistry()
