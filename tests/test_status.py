"""Regression tests for t3-inbox-status: bounded reads, exact counts, pending background work.

Run: python3 -B -m unittest discover tests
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

SCHEMA = """
  create table orchestration_v2_projection_threads (thread_id text primary key, title text, updated_at text,
    archived_at text, deleted_at text, payload_json text);
  create table orchestration_v2_projection_runs (run_id text primary key, thread_id text, ordinal integer,
    status text, completed_at text, payload_json text);
  create table orchestration_v2_projection_turn_items (turn_item_id text primary key, thread_id text,
    run_id text, node_id text, type text, status text, payload_json text);
  create table orchestration_v2_projection_provider_threads (provider_thread_id text primary key,
    thread_id text, payload_json text);
  create table orchestration_v2_projection_subagents (subagent_id text primary key, thread_id text,
    run_id text, origin text, status text, completion_delivery_state text, payload_json text);
"""


def make_db(tmp):
    """Create an empty T3-shaped database in tmp and return its connection."""
    userdata = Path(tmp) / "userdata"
    userdata.mkdir(parents=True, exist_ok=True)
    (userdata / "environment-id").write_text("env-test\n")
    con = sqlite3.connect(userdata / "statev2.sqlite")
    con.executescript(SCHEMA)
    return con


def add_thread(con, tid, title="Thread", *, snoozed=None, pinned=False, delegated=False,
               updated=T2, extra=None):
    payload = {
        "lineage": {"parentThreadId": None}, "settledOverride": None,
        "snoozedUntil": snoozed, "pinnedAt": T0 if pinned else None,
    }
    if delegated:
        payload["delegatedFrom"] = {"threadId": "parent"}
    payload.update(extra or {})
    con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?)",
                (tid, title, updated, None, None, json.dumps(payload)))


def add_run(con, tid, ordinal, run_status, *, completed=None, payload=None):
    run_id = f"{tid}-r{ordinal}"
    con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?)",
                (run_id, tid, ordinal, run_status, completed, json.dumps(payload or {})))
    return run_id


def add_turn_item(con, iid, tid, run_id, item_type, item_status, *, node_id=None, payload=None):
    con.execute("insert into orchestration_v2_projection_turn_items values (?,?,?,?,?,?,?)",
                (iid, tid, run_id, node_id, item_type, item_status, json.dumps(payload or {})))


def add_provider_thread(con, pid, tid, tasks):
    payload = {"id": pid, "pendingBackgroundTasks": tasks}
    con.execute("insert into orchestration_v2_projection_provider_threads values (?,?,?)",
                (pid, tid, json.dumps(payload)))


def add_subagent(con, sid, tid, run_id, sg_status, delivery=None, *, origin="app_owned"):
    con.execute("insert into orchestration_v2_projection_subagents values (?,?,?,?,?,?,?)",
                (sid, tid, run_id, origin, sg_status, delivery, "{}"))


def make_home(tmp, n_awake, n_snoozed, n_settled=0, title_len=50):
    con = make_db(tmp)
    rows = []
    for i in range(n_awake + n_snoozed + n_settled):
        payload = {"lineage": {"parentThreadId": None}, "settledOverride": None,
                   "snoozedUntil": None, "pinnedAt": None}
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

    def test_active_subagents_keep_completed_thread_working(self):
        with tempfile.TemporaryDirectory() as tmp:
            con = make_db(tmp)
            # Latest run completed, but a subagent it started is still running.
            add_thread(con, "sub", "family history")
            add_run(con, "sub", 1, "completed", completed=T1)
            add_turn_item(con, "ti-sub", "sub", "sub-r1", "subagent", "running", node_id="sa1")
            # A subagent from an earlier run still running after later runs completed.
            add_thread(con, "earlier", "older subagent")
            add_run(con, "earlier", 1, "completed", completed=T1)
            add_run(con, "earlier", 2, "completed", completed=T2)
            add_turn_item(con, "ti-old", "earlier", "earlier-r1", "subagent", "running", node_id="sa2")
            # Finished subagents no longer hold the thread.
            add_thread(con, "done", "finished")
            add_run(con, "done", 1, "completed", completed=T1)
            add_turn_item(con, "ti-done", "done", "done-r1", "subagent", "completed", node_id="sa3")
            con.commit(); con.close()
            m = local_for(tmp)
        self.assertEqual((m["running"], m["waiting"]), (2, 1))
        by_id = {t["id"]: t for t in m["threads"]}
        for tid in ("sub", "earlier"):
            self.assertTrue(by_id[tid]["running"], tid)
        self.assertFalse(by_id["done"]["running"])
        self.assertEqual([t["id"] for t in m["threads"]][0], "done")

    def test_undelivered_subagent_result_still_held_until_delivered(self):
        with tempfile.TemporaryDirectory() as tmp:
            con = make_db(tmp)
            add_thread(con, "ow", "handoff")
            add_run(con, "ow", 1, "completed", completed=T1, payload={
                "delegatedCompletion": {"disposition": "open", "delivery": {"messageId": "deliver-1"}},
            })
            add_turn_item(con, "ti-ow", "ow", "ow-r1", "subagent", "completed", node_id="sa1")
            add_subagent(con, "sa1", "ow", "ow-r1", "completed", "pending")
            con.commit()
            before = local_for(tmp)
            con.execute("update orchestration_v2_projection_subagents set completion_delivery_state = 'delivered'")
            con.commit()
            after = local_for(tmp)
            con.close()
        self.assertEqual((before["running"], before["waiting"]), (1, 0))
        self.assertTrue(before["threads"][0]["running"])
        self.assertEqual((after["running"], after["waiting"]), (0, 1))
        self.assertFalse(after["threads"][0]["running"])

    def test_background_tools_and_provider_tasks_hold_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            con = make_db(tmp)
            # An active non-persistent dynamic tool holds completion.
            add_thread(con, "tool", "background tool")
            add_run(con, "tool", 1, "completed", completed=T1)
            add_turn_item(con, "ti-tool", "tool", "tool-r1", "dynamic_tool", "running")
            # Persistent dynamic tools and plain commands do not hold on their own.
            add_thread(con, "persist", "persistent tool")
            add_run(con, "persist", 1, "completed", completed=T1)
            add_turn_item(con, "ti-persist", "persist", "persist-r1", "dynamic_tool", "running",
                          payload={"input": {"persistent": True}})
            add_thread(con, "cmd", "command")
            add_run(con, "cmd", 1, "completed", completed=T1)
            add_turn_item(con, "ti-cmd", "cmd", "cmd-r1", "command_execution", "running")
            # Turn items from a rolled-back run are ignored.
            add_thread(con, "rb", "rolled back")
            add_run(con, "rb", 1, "rolled_back", completed=T1)
            add_run(con, "rb", 2, "completed", completed=T2)
            add_turn_item(con, "ti-rb", "rb", "rb-r1", "subagent", "running")
            # Provider pending tasks on the active provider thread hold if awaited or subagent.
            add_thread(con, "prov", "provider subagent", extra={"activeProviderThreadId": "p1"})
            add_run(con, "prov", 1, "completed", completed=T1)
            add_provider_thread(con, "p1", "prov", [{"taskId": "task-a", "kind": "subagent"}])
            add_thread(con, "other", "inactive provider", extra={"activeProviderThreadId": "p2"})
            add_run(con, "other", 1, "completed", completed=T1)
            add_provider_thread(con, "p1b", "other", [{"taskId": "task-b", "kind": "subagent"}])
            add_thread(con, "await", "awaited command", extra={"activeProviderThreadId": "p3"})
            add_run(con, "await", 1, "completed", completed=T1)
            add_provider_thread(con, "p3", "await", [{"taskId": "task-c", "kind": "command", "awaited": True}])
            add_thread(con, "nawait", "unawaited command", extra={"activeProviderThreadId": "p4"})
            add_run(con, "nawait", 1, "completed", completed=T1)
            add_provider_thread(con, "p4", "nawait", [{"taskId": "task-d", "kind": "command"}])
            # A pending background task needing user action keeps the thread waiting.
            add_thread(con, "action", "sign-in needed", extra={"activeProviderThreadId": "p5"})
            add_run(con, "action", 1, "completed", completed=T1)
            add_provider_thread(con, "p5", "action", [
                {"taskId": "task-e", "kind": "command", "awaited": True, "needsUserAction": True},
            ])
            con.commit(); con.close()
            m = local_for(tmp)
        self.assertEqual((m["running"], m["waiting"]), (3, 6))
        by_id = {t["id"]: t for t in m["threads"]}
        for tid in ("tool", "prov", "await"):
            self.assertTrue(by_id[tid]["running"], tid)
        for tid in ("persist", "cmd", "rb", "other", "nawait", "action"):
            self.assertFalse(by_id[tid]["running"], tid)

    def test_watched_pull_request_holds_only_while_awaited(self):
        with tempfile.TemporaryDirectory() as tmp:
            con = make_db(tmp)
            add_thread(con, "pr", "awaited watch", extra={"pullRequests": [
                {"source": "manual", "watch": {"checksPending": True, "until": "merged"},
                 "snapshot": {"state": "open"}},
            ]})
            add_run(con, "pr", 1, "completed", completed=T1)
            add_thread(con, "quiet", "quiet watch", extra={"pullRequests": [
                {"source": "manual", "watch": {"checksPending": False},
                 "snapshot": {"state": "open"}},
            ]})
            add_run(con, "quiet", 1, "completed", completed=T1)
            add_thread(con, "nochecks", "watch without checksPending", extra={"pullRequests": [
                {"source": "manual", "watch": {"until": "open"}, "snapshot": {"state": "open"}},
            ]})
            add_run(con, "nochecks", 1, "completed", completed=T1)
            con.commit(); con.close()
            m = local_for(tmp)
        self.assertEqual((m["running"], m["waiting"]), (2, 1))
        by_id = {t["id"]: t for t in m["threads"]}
        for tid in ("pr", "nochecks"):
            self.assertTrue(by_id[tid]["running"], tid)
        self.assertFalse(by_id["quiet"]["running"])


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
        self.assertEqual(m["waiting"], 0)


if __name__ == "__main__":
    unittest.main()
