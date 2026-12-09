"""Regression tests for t3-inbox-status: bounded reads, exact counts. Run: python3 -m unittest discover tests"""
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


def make_home(tmp, n_awake, n_snoozed, n_settled=0, title_len=50):
    userdata = Path(tmp) / "userdata"
    userdata.mkdir(parents=True)
    (userdata / "environment-id").write_text("env-test\n")
    con = sqlite3.connect(userdata / "statev2.sqlite")
    con.executescript("""
      create table orchestration_v2_projection_threads (thread_id text primary key, title text, updated_at text,
        archived_at text, deleted_at text, payload_json text);
      create table orchestration_v2_projection_runs (run_id text primary key, thread_id text, ordinal integer, status text);
    """)
    rows = []
    for i in range(n_awake + n_snoozed + n_settled):
        payload = {"lineage": {"parentThreadId": None}, "settledOverride": None, "snoozedUntil": None, "pinnedAt": None}
        if i >= n_awake + n_snoozed:
            payload["settledOverride"] = "settled"
        elif i >= n_awake:
            payload["snoozedUntil"] = "2999-01-01T00:00:00.000Z"
        rows.append((f"t{i}", "x" * title_len, f"2026-01-01T00:00:{i % 60:02d}.000Z", None, None, json.dumps(payload)))
    con.executemany("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?)", rows)
    con.execute("insert into orchestration_v2_projection_runs values ('r0','t0',1,'running')")
    # A thread delegated from another one: T3 lists it under its parent, never on its own.
    con.execute("insert into orchestration_v2_projection_threads values ('d0','delegated','2026-01-01',null,null,?)",
                (json.dumps({"lineage": {"parentThreadId": None}, "delegatedFrom": {"threadId": "t0"}}),))
    con.commit()
    con.close()


class LocalTests(unittest.TestCase):
    def test_counts_stay_exact_when_rows_are_capped(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_home(tmp, n_awake=450, n_snoozed=150, n_settled=40, title_len=10_000)
            os.environ["T3CODE_HOME"] = tmp
            m = status.local()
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
            os.environ["T3CODE_HOME"] = tmp
            m = status.local()
        # The widget renders titles with Text.PlainText; the script must not alter or interpret them.
        self.assertEqual(m["threads"][0]["title"], '<img src="https://example.invalid/t">')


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
