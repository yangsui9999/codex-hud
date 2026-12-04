"""Exercise the installed provider over its public newline-delimited stdio API."""

import json
import os
from pathlib import Path
import re
import runpy
import select
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest


SCRIPT = Path(__file__).with_name("statusline.py")
URI = "ui://codex-hud/footer"
STATE_KEY = "com.openai/codex-statusline-state"


class HudTest(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name).resolve()
        self.server = subprocess.Popen(
            [sys.executable, "-I", "-S", "-B", "-u", str(SCRIPT)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", env=dict(os.environ, CODEX_HOME=str(self.home)),
            start_new_session=os.name == "posix",
        )
        self.addCleanup(self.close_server)
        self.next_id = 0

    def close_server(self):
        self.server.stdin.close()
        try:
            self.server.wait(timeout=3)
        finally:
            if self.server.poll() is None:
                self.server.kill()
                self.server.wait()
            errors = self.server.stderr.read()
            self.server.stdout.close()
            self.server.stderr.close()
        self.assertEqual((self.server.returncode, errors), (0, ""))

    def send(self, payload):
        self.server.stdin.write(payload + "\n")
        self.server.stdin.flush()

    def request(self, method, params=None):
        self.next_id += 1
        self.send(json.dumps({
            "jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}
        }))
        reply = self.reply()
        self.assertEqual((reply["jsonrpc"], reply["id"]), ("2.0", self.next_id))
        return reply

    def reply(self):
        self.assertTrue(select.select([self.server.stdout], [], [], 2)[0], "MCP response timed out")
        return json.loads(self.server.stdout.readline())

    def tree(self, thread=None, account=None, version="0.174.0"):
        state = {"app": {"cli_version": version}, "thread": thread or {}, "account": account or {}}
        reply = self.request("resources/read", {"uri": URI, "_meta": {STATE_KEY: state}})
        self.assertIn("result", reply)
        resource, = reply["result"]["contents"]
        self.assertEqual((resource["uri"], resource["mimeType"]), (URI, "application/json"))
        return json.loads(resource["text"])

    def test_advertised_resource_renders_three_rows(self):
        init = self.request("initialize", {"protocolVersion": "2025-06-18"})["result"]
        self.assertEqual(init["serverInfo"]["name"], "codex-hud")
        self.send('{"jsonrpc":"2.0","method":"notifications/initialized"}')
        tool, = self.request("tools/list")["result"]["tools"]
        self.assertEqual(tool["_meta"]["openai/ui"]["entrypoints"],
                         [{"type": "statusline", "resourceUri": URI}])
        self.assertEqual(tool["title"], "Codex HUD")
        tree = self.tree({"model": {"display_name": "Demo model", "reasoning_level": "high"},
                          "agent": {"state": "ready"}})
        self.assertEqual((tree["type"], tree["props"]["gap"]), ("col", 0))
        self.assertEqual([r["type"] for r in tree["children"]], ["row"] * 3)
        first, second, third = map(content, tree["children"])
        self.assertEqual(first, "\U000f09d1 Demo model (High) │ Ready")
        self.assertEqual((second.strip(), third.strip()), ("", ""))

    def test_text_colors_match_the_agy_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "r2d2"
            subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
            tree = self.tree({
                "model": {"display_name": "Demo", "reasoning_level": "high"},
                "workspace": {"cwd": str(repo)}, "agent": {"state": "ready"},
                "usage": {"context": {"used_tokens": 22, "context_window_size": 100},
                          "total": {"total_input_tokens": 100, "cache_read_input_tokens": 98,
                                    "output_tokens": 45}, "cost": {"total_cost_usd": 0.5}},
            }, {"rate_limits": [{"limit_id": "codex",
                                 "primary_limit": {"window_minutes": 300, "used_percent": 79, "resets_at": 0},
                                 "secondary_limit": {"window_minutes": 10080, "used_percent": 26}}]})
        identity, metrics, session = [row["children"][0]["children"] for row in tree["children"]]
        self.assertEqual({content(span).strip(): span["props"]["color"] for span in identity}, {
            "\U000f09d1 Demo": "#58a6ff", "(High)": "#58a6ff", "│": "#e6edf3",
            "\uf07c r2d2": "#d29922", "\uf126 main": "#bc8cff", "Ready": "#3fb950",
        })
        for span in metrics + session:
            value = content(span)
            if value.strip("█ "):
                expected = "#3fb950" if "cached" in value else "#e6edf3"
                self.assertEqual(span["props"]["color"], expected, value)

    def test_git_uses_displayed_workspace_and_caches_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "sample"
            child = repo / "src"
            child.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", "-b", "demo", repo], check=True)
            def title(cwd):
                tree = self.tree({"workspace": {"cwd": str(cwd)}})
                return content(tree["children"][0])
            self.assertEqual(title(child), "\uf07c sample │ \uf126 demo")
            subprocess.run(["git", "-C", repo, "symbolic-ref", "HEAD", "refs/heads/next"],
                           check=True)
            self.assertEqual(title(child), "\uf07c sample │ \uf126 demo")
            self.assertEqual(title(repo), "\uf07c sample │ \uf126 next")
            self.assertEqual(title(tmp), "\uf07c " + Path(tmp).name)
            time.sleep(5.1)
            self.assertEqual(title(child), "\uf07c sample │ \uf126 next")

    def test_linked_worktree_and_detached_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "main-repo"
            linked = Path(tmp) / "preview"
            subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
            subprocess.run(["git", "-C", repo, "-c", "user.name=HUD", "-c", "user.email=hud@local",
                            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                            "commit", "-qm", "fixture", "--allow-empty"], check=True)
            subprocess.run(["git", "-C", repo, "-c", "core.hooksPath=/dev/null", "worktree", "add",
                            "-q", "-b", "feature/hud", linked], check=True)
            tree = self.tree({"workspace": {"cwd": str(linked)}})
            self.assertEqual(content(tree["children"][0]), "\uf07c preview │ \uf126 feature/hud")
            subprocess.run(["git", "-C", repo, "-c", "core.hooksPath=/dev/null",
                            "checkout", "-q", "--detach"], check=True)
            tree = self.tree({"workspace": {"cwd": str(repo)}})
            self.assertEqual(content(tree["children"][0]), "\uf07c main-repo")

    def test_current_context_and_lifetime_totals_have_separate_sources(self):
        usage = {
            "context": {"used_tokens": 12000, "context_window_size": 24000, "used_percentage": 50},
            "total": {"total_input_tokens": 72000, "cache_read_input_tokens": 18000,
                      "cache_write_input_tokens": 9000, "output_tokens": 2160},
            "cost": {"total_cost_usd": 0.0248, "total_credits": 7},
        }
        tree = self.tree({"usage": usage})
        _, context, session = map(content, tree["children"])
        self.assertEqual(context, "Context ██████████ 50% (12k/24k)")
        self.assertEqual(session, "Tokens 74.2k [in 72k (25% cached) · out 2.16k] │ Cost $0.0248")
        # A subsequent thread with only cumulative input must have an empty context row.
        tree = self.tree({"usage": {"total": {"total_input_tokens": 900000}}})
        self.assertEqual([content(r).strip() for r in tree["children"]], ["", "", "Tokens in 900k"])

    def test_quotas_use_duration_consumption_and_unix_reset(self):
        now = int(time.time())
        five = {"window_minutes": 300, "used_percent": 14.5, "resets_at": now + 7530}
        week = {"window_minutes": 10080, "used_percent": 118, "resets_at": now + 266100}
        pool = {"limit_id": "codex", "primary_limit": week, "secondary_limit": five}
        other = {"limit_id": "review", "primary_limit": dict(five, used_percent=99)}
        def line(*pools):
            tree = self.tree(account={"rate_limits": list(pools)})
            return content(tree["children"][1])
        self.assertEqual(line(other, pool), "Usage ██████████ 14.5% (↻ 2h 5m) │ ██████████ 118% (↻ 3d 1h)")
        self.assertEqual(line({"limit_id": "custom", "primary_limit": dict(five, resets_at=None)}),
                         "Usage 5h ████████ 14.5%")
        self.assertEqual(line({"limit_id": "codex", "primary_limit": dict(five, used_percent=None)}),
                         "Usage 5h (↻ 2h 5m)")
        self.assertEqual(line({"limit_id": "codex", "primary_limit": dict(five, window_minutes=None)}), "")
        self.assertEqual(line(other, dict(other, limit_id="second")), "")

    def test_zero_minute_window_and_unused_five_hour_window_render_differently(self):
        week = {"window_minutes": 10080, "used_percent": 16}
        def usage_for(minutes):
            pool = {"limit_id": "codex", "primary_limit": week,
                    "secondary_limit": {"window_minutes": minutes, "used_percent": 0, "resets_at": None}}
            return content(self.tree(account={"rate_limits": [pool]})["children"][1])
        self.assertEqual(usage_for(0), "Usage 7d ████████ 16%")
        self.assertEqual(usage_for(300), "Usage ██████████ 0% │ ██████████ 16%")

    def test_second_row_matches_context_ratio_and_reference_quota_bars(self):
        context = {"used_tokens": 163816, "context_window_size": 258400, "used_percentage": 62}
        now = int(time.time())
        week = {"window_minutes": 10080, "used_percent": 26, "resets_at": now + 6*86400 + 11*3600 + 30}
        five = {"window_minutes": 300, "used_percent": 79, "resets_at": now + 2*3600 + 46*60 + 30}
        def metrics(primary, secondary=None):
            tree = self.tree({"usage": {"context": context}}, {"rate_limits": [
                {"limit_id": "codex", "primary_limit": primary, "secondary_limit": secondary}]})
            return tree["children"][1]
        row = metrics(week, five)
        self.assertEqual(content(row),
                         "Context ██████████ 63% (164k/258k) │ Usage ██████████ 79% (↻ 2h 46m) │ ██████████ 26% (↻ 6d 11h)")
        bars = [(len(content(s)), s["props"]["color"]) for s in row["children"][0]["children"]
                if re.fullmatch("█+", content(s))]
        self.assertEqual(bars[2:], [(8, "#ee8957"), (2, "#452f27"), (3, "#3fb950"), (7, "#1a3b25")])
        self.assertIn("Usage 7d ████████ 15%", content(metrics(dict(week, used_percent=15))))
        for used, expected in ((0, "0%"), (4999, "49.9%"), (5000, "50%"), (10000, "100%")):
            context.update(used_tokens=used, context_window_size=10000)
            self.assertIn(" " + expected + " (", content(metrics(None)))

    def test_narrow_second_row_keeps_both_quota_percentages(self):
        metrics = runpy.run_path(str(SCRIPT))["metrics_row"]
        now = int(time.time())
        context = {"used_tokens": 163816, "context_window_size": 258400}
        account = {"rate_limits": [{"limit_id": "codex",
                   "primary_limit": {"window_minutes": 300, "used_percent": 79, "resets_at": now + 9990},
                   "secondary_limit": {"window_minutes": 10080, "used_percent": 26, "resets_at": now + 558030}}]}
        def text_at(columns):
            return "".join(text for text, _ in metrics(context, account, "█", columns))
        self.assertEqual(text_at(68), "Context 63% (164k/258k) │ 5h 79% (↻ 2h 46m) │ 7d 26% (↻ 6d 11h)")
        self.assertEqual(text_at(54), "Ctx 63% │ 5h 79% (↻ 2h 46m) │ 7d 26% (↻ 6d 11h)")
        self.assertEqual(text_at(36), "Ctx 63% │ 5h 79% │ 7d 26%")
        self.assertIn("Usage ██████████ 79%", text_at(108))

    def test_custom_provider_quota_comes_from_the_displayed_thread(self):
        tid = "019f1bc7-1234-7100-8000-000000000001"
        thread = {"id": tid, "model": {"provider": "sub2api-codex"}}
        folder = self.home / "sessions/2026/12/04"
        folder.mkdir(parents=True)
        rollout = folder / f"rollout-2026-12-04T10-00-00-{tid}.jsonl"
        with sqlite3.connect(self.home / "state_5.sqlite") as db:
            db.execute("CREATE TABLE threads(id TEXT PRIMARY KEY, rollout_path TEXT, model_provider TEXT, created_at INTEGER)")
            db.execute("INSERT INTO threads VALUES (?, ?, ?, ?)", (tid, str(rollout), "sub2api-codex", 0))
        now = int(time.time())
        def event(primary, secondary=None):
            return json.dumps({"timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                               "type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
                                   "limit_id": "codex", "primary": primary, "secondary": secondary}}}) + "\n"
        def line(t=thread, pools=None):
            return content(self.tree(t, {"rate_limits": pools or []})["children"][1]).strip()
        week = {"window_minutes": 10080, "used_percent": 14.0, "resets_at": now + 86400 + 30}
        five = {"window_minutes": 300, "used_percent": 0, "resets_at": now + 120 + 30}
        rollout.write_text(event(week))
        self.assertIn("7d ████████ 14% (↻ 1d 0h)", line())
        self.assertNotIn("5h", line())
        with rollout.open("a") as f:
            notice = json.loads(event(week))
            del notice["payload"]["rate_limits"]["limit_id"]
            notice["payload"]["rate_limits"]["primary"]["used_percent"] = 99
            f.write(json.dumps(notice) + "\n")
            del notice["payload"]["rate_limits"]
            f.write(json.dumps(notice) + "\n")
        self.assertIn("7d ████████ 14%", line())
        self.assertEqual(line(dict(thread, id="019f1bc7-1234-7100-8000-000000000002")), "")
        self.assertEqual(line(dict(thread, model={"provider": "different"})), "")
        self.assertEqual(line(thread, [{"limit_id": "codex", "primary_limit": five}]).split(" (↻")[0],
                         "Usage 5h ████████ 0%")
        with rollout.open("a") as f:
            update = event(five, dict(week, resets_at=now - 1))
            f.write(update[:-2])
        self.assertIn("14%", line())
        with rollout.open("a") as f:
            f.write(update[-2:])
        self.assertIn("5h ████████ 0%", line())
        self.assertNotIn("7d", line())
        with rollout.open("a") as f:
            f.write(event(None))
        self.assertEqual(line(), "")

    def test_interleaved_threads_catch_up_past_large_transcript_entries(self):
        folder = self.home / "sessions/2026/12/04"
        folder.mkdir(parents=True)
        threads = []
        now = int(time.time())
        with sqlite3.connect(self.home / "state_5.sqlite") as db:
            db.execute("CREATE TABLE threads(id TEXT PRIMARY KEY, rollout_path TEXT, model_provider TEXT, created_at INTEGER)")
            for pct in (14, 36):
                tid = f"019f1bc7-1234-7100-8000-{pct:012d}"
                threads.append({"id": tid, "model": {"provider": "sub2api-codex"}})
                path = folder / f"rollout-2026-12-04T10-00-00-{tid}.jsonl"
                db.execute("INSERT INTO threads VALUES (?, ?, ?, ?)", (tid, str(path), "sub2api-codex", 0))
                window = {"used_percent": pct, "window_minutes": 10080, "resets_at": now + 3600}
                event = {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                         "type": "event_msg", "payload": {"type": "token_count",
                         "rate_limits": {"limit_id": "codex", "primary": window}}}
                path.write_text(json.dumps(event) + "\n" + json.dumps({"output": "x" * 1500000}) + "\n")
        for _ in range(4):
            rows = [content(self.tree(t)["children"][1]) for t in threads]
        self.assertIn("7d ████████ 14%", rows[0])
        self.assertIn("7d ████████ 36%", rows[1])

    def test_unsupported_renderer_gets_a_literal_string(self):
        thread = {"model": {"display_name": "Demo"}, "agent": {"state": "ready"}}
        for version in ("0.173.0", None, "unknown"):
            with self.subTest(version=version):
                self.assertEqual(self.tree(thread, version=version), "Demo │ Ready\n\n")
        ctx = {"context": {"used_percentage": 55}}
        self.assertEqual(self.tree({"usage": ctx}, version="0.173.0"), "\nContext ██████░░░░ 55%\n")

    def test_protocol_errors_and_discovery_do_not_stop_the_next_read(self):
        self.send("{")
        self.assertEqual(self.reply()["error"]["code"], -32700)
        self.send('{"jsonrpc":"1.0","method":"ping","id":3}')
        self.assertEqual(self.reply()["error"]["code"], -32600)
        self.assertEqual(self.request("no/such/method")["error"]["code"], -32601)
        self.assertEqual(self.request("tools/call", {"name": "bad"})["error"]["code"], -32602)
        self.assertEqual(self.request("resources/read", {"uri": "ui://none"})["error"]["code"], -32002)
        self.assertEqual(self.request("ping")["result"], {})
        self.assertEqual(self.request("resources/templates/list")["result"]["resourceTemplates"], [])
        res, = self.request("resources/list")["result"]["resources"]
        self.assertEqual((res["uri"], res["mimeType"]), (URI, "application/json"))
        self.assertIn(URI, self.request("tools/call", {"name": "statusline"})["result"]["content"][0]["text"])

    def test_ten_cell_context_bar_and_gruvbox_thresholds(self):
        for pct, filled, color in ((0, 0, "#374431"), (49.99, 5, "#b8bb26"),
                                   (50, 5, "#fabd2f"), (74.9, 7, "#fabd2f"),
                                   (75, 8, "#fe8019"), (89.9, 9, "#fe8019"),
                                   (90, 9, "#fb4934"), (100, 10, "#fb4934"),
                                   (124, 10, "#fb4934")):
            with self.subTest(pct=pct):
                ctx = {"used_percentage": pct}
                tree = self.tree({"usage": {"context": ctx}})
                row = tree["children"][1]
                bar = re.search(r"█+", content(row)).group()
                self.assertEqual(len(bar), 10)
                spans = row["children"][0]["children"]
                meter = [n for n in spans if re.fullmatch(r"█+", content(n))]
                self.assertEqual(meter[0]["props"]["color"], color)
                if pct:
                    self.assertEqual(content(meter[0]).count("█"), filled)
                if len(meter) == 2:
                    self.assertNotEqual(meter[0]["props"]["color"], meter[1]["props"]["color"])
                self.assertNotEqual(spans[0]["props"]["color"], color)
                if pct == 49.99:
                    self.assertIn("49.9%", content(row))

    def test_partial_snapshots_and_reported_zero(self):
        cases = (
            ({"context": {"used_tokens": 3, "context_window_size": 4}},
             ["Context ██████████ 75% (3/4)", ""]),
            ({"context": {"context_window_size": 4000}}, ["Context window 4k", ""]),
            ({"context": {"used_tokens": 0, "context_window_size": 0},
              "total": {"total_input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0}},
             ["Context 0", "Tokens 0 [in 0 · out 0]"]),
            ({"total": {"total_input_tokens": 10, "cache_read_input_tokens": 0},
              "cost": {"total_cost_usd": 0}}, ["", "Tokens in 10 (0% cached) │ Cost $0"]),
            ({"total": {"total_input_tokens": 10, "cache_read_input_tokens": 12},
              "cost": {"total_credits": 1.5}}, ["", "Tokens in 10 │ Cost 1.5 cr"]),
            ({"context": None, "cost": {"total_cost_usd": 0.000002}}, ["", "Cost <$0.0001"]),
            ({"total": {"output_tokens": 57220}}, ["", "Tokens out 57.2k"]),
            ({"total": {"total_input_tokens": False, "output_tokens": -1}}, ["", ""]),
        )
        for usage, expected in cases:
            with self.subTest(usage=usage):
                rows = self.tree({"usage": usage})["children"]
                self.assertEqual([content(r).strip() for r in rows[1:]], expected)

    def test_long_labels_and_clipping_use_native_single_line_blocks(self):
        tree = self.tree({"workspace": {"cwd": r"C:\Users\example\demo"},
                          "model": {"display_name": "模型\n" + "界" * 300},
                          "agent": {"state": "thinking"}})
        first = content(tree["children"][0])
        self.assertIn("demo", first)
        self.assertNotIn("example", first)
        self.assertIn("…", first)
        self.assertNotIn("\n", first)
        for row in tree["children"]:
            self.assertEqual(row["props"]["wrap"], "nowrap")
            block, = row["children"]
            self.assertEqual(block["props"]["maxLines"], 1)

    def test_empty_rows_reserve_one_blank_terminal_cell(self):
        tree = self.tree({"model": {"display_name": "Demo"}})
        for row in tree["children"][1:]:
            block, = row["children"]
            self.assertEqual(block["children"], ["\u2800"])


def content(node):
    if isinstance(node, str):
        return "" if node == "\u2800" else node
    return "".join(content(n) for n in node["children"])


if __name__ == "__main__":
    unittest.main()
