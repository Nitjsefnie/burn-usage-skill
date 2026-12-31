import json
import sys
from datetime import date
from pathlib import Path
from unittest.mock import patch

from tests.script_case import Clock, ScriptCase, result


class DiscoveryTests(ScriptCase):
    def test_scout_filters_before_ranking_and_saves_full_report(self):
        scout = self.load("scout")
        # scout writes next to its script. Keep even ignored files out of the checkout.
        scout.__file__ = str(self.root / "scout.py")
        scout.EXCLUDE_FILE.write_text("# prior probes\n ExClUdEd \n")
        owners = ["excluded", "quiet", "stale", "thin", "claim", "few", "small", "large"]
        repos = [{"fullName": f"{owner}/repo", "stargazersCount": 1,
                  "updatedAt": "2025-01-15T00:00:00Z"} for owner in owners]
        issue = {"title": "test", "number": 1, "assignees": [], "body": "Acceptance: a.py"}
        stale = {"createdAt": "2024-01-01T00:00:00Z", "author": {"login": "visitor"}}

        def gh(cmd, **kwargs):
            if cmd[:3] == ["gh", "search", "repos"]:
                self.assertIn(">2025-01-13", cmd)
                return result(cmd, repos)
            if cmd[:3] == ["gh", "search", "issues"]:
                self.assertNotIn("excluded/repo", cmd)
                return result(cmd, [] if "quiet/repo" in cmd else [{}])
            repo = cmd[cmd.index("-R") + 1]
            if cmd[1] == "pr":
                if repo == "stale/repo":
                    return result(cmd, [stale] * 3)
                return result(cmd, [stale, dict(stale, author=None), dict(stale, author={"login": "ci[bot]"}),
                                    dict(stale, author={"login": repo.split("/")[0]})])
            self.assertEqual(cmd[1], "issue")
            self.assertNotIn(repo, ["quiet/repo", "stale/repo"])
            extra = {
                "thin/repo": [dict(issue, body=None), dict(issue, body="brief")],
                "claim/repo": [issue, dict(issue, body="Please /take")],
                "few/repo": [issue, dict(issue, assignees=["someone"])],
                "large/repo": [issue, issue, issue],
            }
            return result(cmd, extra.get(repo, [issue, issue]))

        self.run_cmd.side_effect = gh
        with patch.object(scout.dt, "datetime", Clock):
            scout.main()
        report = self.stdout.getvalue()
        self.assertEqual(report, (self.root / "last-scout.txt").read_text())
        self.assertIn("2 candidates (from 8 search hits)", report)
        self.assertLess(report.index("large/repo"), report.index("small/repo"))
        self.assertIn("staleExt=2", report)
        self.assertIn("3 stale external PRs", self.stderr.getvalue())
        self.assertIn("claim-ceremony", self.stderr.getvalue())

    def test_discovery_failure_and_cold_start_leave_no_ranked_file(self):
        rank = self.load("impact-picks", "--author", "writer")
        self.run_cmd.side_effect = [result([], error="offline"), result([], [])]
        self.assertEqual(rank.main(), 1)
        self.assertIn("offline", self.stderr.getvalue())
        self.assertEqual(rank.main(), 2)
        self.assertIn("no warm repos", self.stderr.getvalue())
        self.assertFalse(self.picks.exists())

    def test_ranking_keeps_best_scaled_score_and_reports_partial_failures(self):
        extra = self.root / "extras"
        extra.write_text("org/b # additional\norg/a\n")
        rank = self.load("impact-picks", "--repos-file", str(extra), "--top", "1")
        mine = {"author": {"login": "writer"}}
        other = {"author": {"login": "visitor"}}

        def gh(cmd, **kwargs):
            if cmd[1] == "api":
                return result(cmd, {"login": "writer"})
            if cmd[1] == "search":
                return result(cmd, [{"repository": {"nameWithOwner": name}}
                                    for name in ("writer/own", "org/bad", "org/a", "org/a")])
            repo = cmd[cmd.index("--repo") + 1]
            if repo == "org/bad":
                return result(cmd, error="unavailable")
            rows = {("org/a", "pr"): [mine, mine], ("org/a", "issue"): [mine, other],
                    ("org/b", "pr"): [mine, other], ("org/b", "issue"): [other] * 1000}
            return result(cmd, rows[repo, cmd[1]])

        self.run_cmd.side_effect = gh
        self.assertEqual(rank.main(), 0)
        data = json.loads(self.picks.read_text())
        first, second = data["ranked"]
        self.assertEqual((first["repo"], first["rank"], first["scaled"]), ("org/a", 1, 10))
        self.assertEqual(first["table"], "pull_requests")
        self.assertEqual(first["also"][0]["share_pct"], 50)
        self.assertEqual((second["repo"], second["rank"]), ("org/b", 2))
        self.assertAlmostEqual(second["scaled"], 3.15464877)
        self.assertEqual(data["truncated_totals"], ["org/b"])
        self.assertIn("2 repos (of 3 warm)", self.stdout.getvalue())
        self.assertNotIn("org/b", self.stdout.getvalue())
        self.assertIn("WARN org/bad", self.stderr.getvalue())


class PickerTests(ScriptCase):
    def test_bad_gate_entries_stop_before_github(self):
        picker = self.load("pick-next", "--no-rerank")
        self.picks.write_text('{"ranked": [{"rank": 1, "repo": "org/r"}]}')
        for key, entry in [("blocked", {"until": "2025-02-30"}), ("proven_by", {})]:
            with self.subTest(gate=key):
                Path(picker.DEFAULT_GATES).write_text(json.dumps({key: {"org/r": entry}}))
                self.assertEqual(picker.main(), 2)
                self.assertIn("org/r", self.stderr.getvalue())
                self.stderr.truncate(0)
                self.stderr.seek(0)
        self.run_cmd.assert_not_called()

    def test_ranker_arguments_and_failure_prevent_stale_walk(self):
        picker = self.load("pick-next")
        self.picks.write_text('{"ranked": []}')
        self.run_cmd.side_effect = [result([], error="no warm repos"), result([]), result([])]
        self.assertEqual(picker.main(), 1)
        self.assertIn("no warm repos", self.stderr.getvalue())
        path = str(self.picks)
        picker.rerank(path, "rank --file={picks}")
        picker.rerank(path, "rank")
        self.assertEqual([call.args[0] for call in self.run_cmd.call_args_list], [
            [sys.executable, str(Path(picker.__file__).with_name("impact-picks.py")), "--out", path],
            ["rank", "--file=" + path], ["rank", "--out", path],
        ])

    def test_walk_orders_gates_counts_only_candidates_and_stops(self):
        picker = self.load("pick-next", "--no-rerank", "--json", "--skip", "1")
        names = ["manual", "error", "archive", "empty", "old", "probe", "busy",
                 "landed", "next", "later"]
        ranked = [{"rank": i, "repo": name} for i, name in enumerate(names, 1)]
        self.picks.write_text(json.dumps({"ranked": ranked[::-1]}))
        gates = {"blocked": {"manual": {"reason": "hold"}, "archive": {"until": "2025-01-16"}},
                 "dormant_days": 15, "proven_by": {"landed": {"evidence": "https://example.org/pr"}}}
        Path(picker.DEFAULT_GATES).write_text(json.dumps(gates))

        def gh(cmd, **kwargs):
            if cmd[1] == "api":
                repo = cmd[2].split("/")[-1]
                if repo == "error":
                    return result(cmd, error="offline")
                day = "2024-12-31" if repo == "old" else "2025-01-01"
                return result(cmd, {"archived": repo == "archive", "pushed_at": day + "T12:00:00Z"})
            repo = cmd[cmd.index("--repo") + 1]
            if cmd[1] == "issue":
                return result(cmd, [] if repo in ("archive", "empty") else [{"number": 1}])
            if "merged" in cmd:
                return result(cmd, [{"number": 4}] if repo == "busy" else [])
            count = {"busy": 3, "landed": 2, "probe": 1}.get(repo, 0)
            return result(cmd, [{"number": i + 1} for i in range(count)])

        self.run_cmd.side_effect = gh
        picker.datetime = Clock
        with patch.object(picker, "date", wraps=date) as today:
            today.today.return_value = date(2025, 1, 16)
            self.assertEqual(picker.main(), 0)
        rows = json.loads(self.stdout.getvalue())
        self.assertEqual([r["verdict"] for r in rows["rows"]], [
            "MANUAL", "ERROR", "ARCHIVED", "NO_QUEUE", "DORMANT", "CAP", "CAP",
            "CANDIDATE", "CANDIDATE"])
        self.assertNotIn("repos/manual", [a for c in self.run_cmd.call_args_list for a in c.args[0]])
        for row, evidence in zip(rows["rows"], [
            "hold", "offline", "expired", "0 open issues", "16d", "unproven",
            "#1, #2, #3", "https://example.org/pr", "open ours: 0"], strict=True):
            self.assertIn(evidence, row["evidence"])
        self.assertEqual(rows["summary"]["selected_candidate"]["repo"], "next")
