"""Regression tests for t3-inbox-status: bounded reads, exact counts, unread/attention flags.

Run: python3 -m unittest discover tests
"""
import importlib.machinery
import importlib.util
import json
import os
import sqlite3
import stat
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
loader = importlib.machinery.SourceFileLoader("t3_inbox_status", str(ROOT / "t3-inbox-status"))
spec = importlib.util.spec_from_loader("t3_inbox_status", loader)
status = importlib.util.module_from_spec(spec)
loader.exec_module(status)

T0 = "2026-01-01T00:00:00.000Z"
T1 = "2026-01-01T00:01:00.000Z"
T2 = "2026-01-01T00:02:00.000Z"
T3 = "2026-01-01T00:03:00.000Z"

SCHEMA = """
  create table orchestration_v2_projection_threads (thread_id text primary key, title text, updated_at text,
    archived_at text, deleted_at text, payload_json text);
  create table orchestration_v2_projection_runs (run_id text primary key, thread_id text, ordinal integer,
    status text, completed_at text, payload_json text);
  create table orchestration_v2_projection_messages (message_id text primary key, thread_id text, run_id text,
    role text, payload_json text);
  create table orchestration_v2_projection_turn_items (turn_item_id text primary key, thread_id text,
    run_id text, type text, status text, payload_json text);
  create table orchestration_v2_projection_runtime_requests (runtime_request_id text primary key,
    thread_id text, kind text, status text, payload_json text);
"""


def make_db(tmp):
    """Create an empty T3-shaped database in tmp and return its connection."""
    userdata = Path(tmp) / "userdata"
    userdata.mkdir(parents=True, exist_ok=True)
    (userdata / "environment-id").write_text("env-test\n")
    con = sqlite3.connect(userdata / "statev2.sqlite")
    con.executescript(SCHEMA)
    return con


def add_thread(con, tid, title="Thread", *, visited=None, settled=None, snoozed=None,
               pinned=False, parent=None, delegated=False, updated=T2):
    payload = {
        "lineage": {"parentThreadId": parent}, "settledOverride": settled,
        "snoozedUntil": snoozed, "pinnedAt": T0 if pinned else None, "lastVisitedAt": visited,
    }
    if delegated:
        payload["delegatedFrom"] = {"threadId": "parent"}
    con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?)",
                (tid, title, updated, None, None, json.dumps(payload)))


def add_run(con, tid, ordinal, run_status, *, completed=None, payload=None):
    payload = {"startedAt": T0, **(payload or {})}
    run_id = f"{tid}-r{ordinal}"
    con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?)",
                (run_id, tid, ordinal, run_status, completed, json.dumps(payload)))
    return run_id


def add_message(con, mid, tid, run_id, role, payload):
    con.execute("insert into orchestration_v2_projection_messages values (?,?,?,?,?)",
                (mid, tid, run_id, role, json.dumps(payload)))


def add_request(con, rid, tid, kind, req_status):
    con.execute("insert into orchestration_v2_projection_runtime_requests values (?,?,?,?,?)",
                (rid, tid, kind, req_status, "{}"))


def make_home(tmp, n_awake, n_snoozed, n_settled=0, title_len=50):
    con = make_db(tmp)
    rows = []
    for i in range(n_awake + n_snoozed + n_settled):
        payload = {"lineage": {"parentThreadId": None}, "settledOverride": None,
                   "snoozedUntil": None, "pinnedAt": None, "lastVisitedAt": None}
        if i >= n_awake + n_snoozed:
            payload["settledOverride"] = "settled"
        elif i >= n_awake:
            payload["snoozedUntil"] = "2999-01-01T00:00:00.000Z"
        rows.append((f"t{i}", "x" * title_len, f"2026-01-01T00:00:{i % 60:02d}.000Z",
                     None, None, json.dumps(payload)))
    con.executemany("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?)", rows)
    con.execute("insert into orchestration_v2_projection_runs values ('r0','t0',1,'running',null,'{}')")
    # A thread delegated from another one: T3 lists it under its parent, never on its own.
    con.execute("insert into orchestration_v2_projection_threads values ('d0','delegated','2026-01-01',null,null,?)",
                (json.dumps({"lineage": {"parentThreadId": None}, "delegatedFrom": {"threadId": "t0"}}),))
    con.commit()
    con.close()


def local_for(tmp):
    old = os.environ.get("T3CODE_HOME")
    os.environ["T3CODE_HOME"] = tmp
    try:
        return status.local()
    finally:
        if old is None:
            os.environ.pop("T3CODE_HOME", None)
        else:
            os.environ["T3CODE_HOME"] = old


class LocalTests(unittest.TestCase):
    def test_counts_stay_exact_when_rows_are_capped(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_home(tmp, n_awake=450, n_snoozed=150, n_settled=40, title_len=10_000)
            m = local_for(tmp)
        self.assertEqual(len(m["threads"]), status.MAX_THREADS)
        self.assertEqual((m["waiting"], m["running"], m["snoozed"], m["truncated"]), (449, 1, 150, 100))
        self.assertEqual((m["unread"], m["needsInput"]), (0, 0))
        self.assertTrue(all(len(t["title"]) <= 200 for t in m["threads"]))
        self.assertFalse(m["threads"][0]["snoozed"])  # awake listed first

    def test_markup_titles_pass_through_as_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_home(tmp, n_awake=1, n_snoozed=0)
            con = sqlite3.connect(Path(tmp) / "userdata" / "statev2.sqlite")
            con.execute("update orchestration_v2_projection_threads set title = '<img src=\"https://example.invalid/t\">'")
            con.commit(); con.close()
            m = local_for(tmp)
        # The widget renders titles with Text.PlainText; the script must not alter or interpret them.
        self.assertEqual(m["threads"][0]["title"], '<img src="https://example.invalid/t">')

    def test_unread_requires_completion_after_last_visit(self):
        with tempfile.TemporaryDirectory() as tmp:
            con = make_db(tmp)
            add_thread(con, "u", "unread", visited=T0)
            add_run(con, "u", 1, "completed", completed=T1)
            add_thread(con, "read", "read after completion", visited=T2)
            add_run(con, "read", 1, "completed", completed=T1)
            add_thread(con, "never", "never visited", visited=None)
            add_run(con, "never", 1, "completed", completed=T1)
            con.commit(); con.close()
            m = local_for(tmp)
        self.assertEqual((m["unread"], m["needsInput"], m["waiting"]), (1, 0, 3))
        by_id = {t["id"]: t for t in m["threads"]}
        self.assertTrue(by_id["u"]["unread"])
        self.assertFalse(by_id["read"]["unread"])
        self.assertFalse(by_id["never"]["unread"])
        self.assertTrue(m["threads"][0]["unread"])  # unread rows come first

    def test_snoozed_and_settled_unread_are_not_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            con = make_db(tmp)
            add_thread(con, "u", "active unread", visited=T0)
            add_run(con, "u", 1, "completed", completed=T1)
            add_thread(con, "s", "snoozed unread", visited=T0, snoozed="2999-01-01T00:00:00.000Z")
            add_run(con, "s", 1, "completed", completed=T1)
            add_thread(con, "z", "settled unread", visited=T0, settled="settled")
            add_run(con, "z", 1, "completed", completed=T1)
            con.commit(); con.close()
            m = local_for(tmp)
        self.assertEqual((m["waiting"], m["unread"], m["snoozed"], m["needsInput"]), (1, 1, 1, 0))
        by_id = {t["id"]: t for t in m["threads"]}
        self.assertEqual(set(by_id), {"u", "s"})
        self.assertTrue(by_id["u"]["unread"])
        self.assertFalse(by_id["s"]["unread"])  # snoozing parks it: no attention

    def test_needs_input_comes_from_pending_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            con = make_db(tmp)
            add_thread(con, "a", "awaiting input")
            add_request(con, "ra", "a", "user_input", "pending")
            add_thread(con, "b", "unread plus pending approval", visited=T0)
            add_run(con, "b", 1, "completed", completed=T1)
            add_request(con, "rb", "b", "command", "pending")
            add_thread(con, "c", "resolved request")
            add_request(con, "rc", "c", "user_input", "resolved")
            add_thread(con, "s", "snoozed pending", snoozed="2999-01-01T00:00:00.000Z")
            add_request(con, "rs", "s", "user_input", "pending")
            con.commit(); con.close()
            m = local_for(tmp)
        self.assertEqual((m["needsInput"], m["unread"], m["waiting"], m["snoozed"]), (2, 0, 3, 1))
        by_id = {t["id"]: t for t in m["threads"]}
        self.assertTrue(by_id["a"]["needsInput"])
        self.assertFalse(by_id["a"]["unread"])
        self.assertTrue(by_id["b"]["needsInput"])
        self.assertFalse(by_id["b"]["unread"])  # input outranks unread, no double count
        self.assertFalse(by_id["c"]["needsInput"])
        self.assertFalse(by_id["s"]["needsInput"])
        self.assertTrue(m["threads"][0]["needsInput"])

    def test_quiet_scheduled_and_silent_compaction_runs_do_not_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            con = make_db(tmp)
            # Quiet scheduled run: completed, no visible output.
            add_thread(con, "quiet", "quiet schedule", visited=T0)
            r = add_run(con, "quiet", 1, "completed", completed=T1, payload={"userMessageId": "m-q"})
            add_message(con, "m-q", "quiet", r, "user", {"scheduledTaskId": "task-1"})
            # Scheduled run that did say something visible: unread.
            add_thread(con, "visible", "visible schedule", visited=T0)
            r = add_run(con, "visible", 1, "completed", completed=T1, payload={"userMessageId": "m-v"})
            add_message(con, "m-v", "visible", r, "user", {"scheduledTaskId": "task-2"})
            add_message(con, "m-v2", "visible", r, "assistant", {"text": "Here is the report."})
            # Only a silent idle-compaction run: nothing to show.
            add_thread(con, "silent", "silent compaction", visited=T0)
            r = add_run(con, "silent", 1, "completed", completed=T1, payload={"userMessageId": "m-s"})
            add_message(con, "m-s", "silent", r, "user",
                        {"text": " /compact ", "createdBy": "agent", "creationSource": "server"})
            # A silent compaction run on top of a completed unread run: fall back to the real run.
            add_thread(con, "under", "compaction on top", visited=T0, updated=T3)
            add_run(con, "under", 1, "completed", completed=T1)
            r = add_run(con, "under", 2, "completed", completed=T2, payload={"userMessageId": "m-u"})
            add_message(con, "m-u", "under", r, "user",
                        {"text": "/compact", "createdBy": "agent", "creationSource": "server",
                         "idleCompaction": "beforeCacheExpires"})
            con.commit(); con.close()
            m = local_for(tmp)
        self.assertEqual((m["unread"], m["needsInput"], m["waiting"]), (2, 0, 4))
        by_id = {t["id"]: t for t in m["threads"]}
        self.assertFalse(by_id["quiet"]["unread"])
        self.assertTrue(by_id["visible"]["unread"])
        self.assertFalse(by_id["silent"]["unread"])
        self.assertFalse(by_id["silent"]["running"])
        self.assertTrue(by_id["under"]["unread"])
        self.assertEqual([t["id"] for t in m["threads"][:2]], ["under", "visible"])

    def test_presented_run_ignores_held_queued_and_superseded_cancelled_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            con = make_db(tmp)
            add_thread(con, "held", "held queue", visited=T0)
            add_run(con, "held", 1, "completed", completed=T1)
            add_run(con, "held", 2, "queued", payload={"queueHeld": 1})
            add_thread(con, "phantom", "cancel phantom", visited=T0)
            add_run(con, "phantom", 1, "completed", completed=T2)
            add_run(con, "phantom", 2, "cancelled", completed=T1, payload={"startedAt": None})
            add_thread(con, "failed", "failed run", visited=T0)
            add_run(con, "failed", 1, "failed", completed=T1)
            add_thread(con, "busy", "running", visited=T0)
            add_run(con, "busy", 1, "running")
            con.commit(); con.close()
            m = local_for(tmp)
        self.assertEqual((m["unread"], m["running"], m["waiting"]), (2, 1, 3))
        by_id = {t["id"]: t for t in m["threads"]}
        self.assertTrue(by_id["held"]["unread"])
        self.assertTrue(by_id["phantom"]["unread"])
        self.assertFalse(by_id["failed"]["unread"])
        self.assertTrue(by_id["busy"]["running"])
        self.assertFalse(by_id["busy"]["unread"])

    def test_unread_survives_the_row_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            con = make_db(tmp)
            for i in range(510):
                add_thread(con, f"u{i}", f"unread {i}", visited=T0, updated=T0)
                add_run(con, f"u{i}", 1, "completed", completed=T1)
            for i in range(20):
                add_thread(con, f"w{i}", f"waiting {i}", updated=T3)
            con.commit(); con.close()
            m = local_for(tmp)
        self.assertEqual(len(m["threads"]), status.MAX_THREADS)
        self.assertEqual((m["unread"], m["waiting"], m["truncated"]), (510, 530, 30))
        self.assertTrue(all(t["unread"] for t in m["threads"]))

    def test_demo_reports_attention_counts(self):
        machines = status.demo()
        self.assertEqual(sum(m["unread"] for m in machines), 1)
        self.assertEqual(sum(m["needsInput"] for m in machines), 2)
        self.assertEqual(sum(m["waiting"] for m in machines), 6)
        self.assertEqual(sum(m["running"] for m in machines), 1)
        self.assertEqual(sum(m["snoozed"] for m in machines), 5)
        for m in machines:
            first = m["threads"][0]
            self.assertTrue(first["needsInput"] or first["unread"] or m["snoozed"] == len(m["threads"]))


class RemoteTests(unittest.TestCase):
    def fake_ssh(self, body):
        d = tempfile.mkdtemp()
        p = Path(d) / "ssh"
        p.write_text("#!/bin/sh\n" + body + "\n")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
        self.addCleanup(lambda: os.environ.__setitem__("PATH", self.old_path))
        self.old_path = os.environ["PATH"]
        os.environ["PATH"] = d + os.pathsep + self.old_path

    def test_oversized_answer_is_dropped_without_reading_it_all(self):
        self.fake_ssh("echo env-x; exec yes '[{\"id\":\"a\"}]'")  # endless output
        start = time.monotonic()
        with self.assertRaises(ValueError):
            status.remote("host")
        self.assertLess(time.monotonic() - start, 5)

    def test_machine_reports_offline_instead_of_crashing(self):
        self.fake_ssh("exit 255")
        m = status.machine("srv", status.remote, "host")
        self.assertFalse(m["ok"])
        self.assertEqual((m["waiting"], m["unread"], m["needsInput"]), (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
