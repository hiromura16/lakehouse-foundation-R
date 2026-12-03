"""Foundation Rの起動境界。テストからGitHubやコンテナへ接続しない。"""

import re
import unittest
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
STATIC = "validate"
CORE = ("native", "cdc-infrastructure")
PR_ONLY = (
    "cdc-consumer-pause",
    "cdc-continuity",
    "cdc-edge-outbox",
    "cdc-poison",
    "cdc-storage-failure",
    "influx-local",
)
FOCUSED = (
    "alerting",
    "archive-multipart",
    "cdc-ui",
    "cdc",
    "duckdb-ui",
    "edge",
    "evaluation",
    "iceberg-interoperability",
    "observability",
    "postgresql",
    "recovery",
    "renovate",
    "rustfs",
    "sqlite",
    "sqlserver",
    "telemetry",
)
GROUP = (
    "${{ github.workflow }}-"
    "${{ github.event_name == 'pull_request' && "
    "(github.event.pull_request.number || github.ref) || "
    "format('run-{0}-{1}', github.run_id, github.run_attempt) }}"
)
CANCEL = "${{ github.event_name == 'pull_request' }}"


def definition(name):
    """GitHub構文のonを文字列のまま、固定のリポジトリ内YAMLを読む。"""
    return yaml.load(
        (WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )


def example_key(workflow, event, ref, run, attempt=1, *, number=None):
    """上で固定する式の分岐を、合成イベントで具体的なキーにする。"""
    if event == "pull_request":
        return f"{workflow}-{number or ref}", True
    return f"{workflow}-run-{run}-{attempt}", False


class TriggerBoundaryTest(unittest.TestCase):
    """作業枝で動作検証が立ち上がらず、mainの両方で維持される。"""

    def test_only_static_on_work_branch(self):
        """作業pushは静的、mainの両イベントでは重い受入を保持。"""
        source = definition(STATIC)
        self.assertFalse(source["on"]["push"])
        self.assertEqual(set(source["jobs"]), {"source"})
        self.assertEqual(source["on"]["pull_request"]["branches"], ["main"])
        for name in CORE:
            events = definition(name)["on"]
            for event in ("push", "pull_request"):
                with self.subTest(workflow=name, event=event):
                    self.assertEqual(events[event], {"branches": ["main"]})

    def test_existing_focused_workflow_scopes(self):
        """既存の個別受入のパス条件・PR限定・手動・定期を維持する。"""
        for name in FOCUSED:
            events = definition(name)["on"]
            with self.subTest(workflow=name):
                for event in ("push", "pull_request"):
                    self.assertEqual(events[event]["branches"], ["main"])
                    self.assertTrue(events[event]["paths"])
                if name not in ("cdc-ui", "observability"):
                    self.assertIn("workflow_dispatch", events)
        for name in PR_ONLY:
            events = definition(name)["on"]
            with self.subTest(workflow=name):
                self.assertEqual(set(events), {"pull_request"})
                self.assertEqual(events["pull_request"]["branches"], ["main"])
                self.assertTrue(events["pull_request"]["paths"])
        self.assertIn("workflow_dispatch", definition("native")["on"])
        self.assertIn("workflow_dispatch", definition(STATIC)["on"])
        self.assertTrue(definition("cdc-ui")["on"]["schedule"][0]["cron"])

    def test_concurrency_permissions_and_trusted_pr(self):
        """ワークフローごとの取消、同一repoの通常PR、読取り権限だけ。"""
        for name in (STATIC, *CORE, *PR_ONLY, *FOCUSED):
            with self.subTest(workflow=name):
                doc = definition(name)
                self.assertEqual(doc["permissions"], {"contents": "read"})
                self.assertEqual(
                    doc["concurrency"],
                    {"group": GROUP, "cancel-in-progress": CANCEL},
                )
                self.assertNotIn("pull_request_target", doc["on"])
                for job in doc["jobs"].values():
                    self.assertIn(
                        "github.event.pull_request.head.repo.full_name"
                        " == github.repository",
                        job["if"],
                    )

    def test_pending_groups_isolate_non_pr_events(self):
        """同一PRのみまとめ、mainのpush、手動、定期は待機中も分離。"""
        workflow = definition("cdc-ui")["name"]
        self.assertEqual(definition("cdc-ui")["concurrency"]["group"], GROUP)
        main = "refs/heads/main"
        ref = "refs/pull/71/merge"
        first = example_key(workflow, "pull_request", ref, 11, number=71)
        latest = example_key(workflow, "pull_request", ref, 12, number=71)
        other = example_key(
            workflow, "pull_request", "refs/pull/72/merge", 13, number=72
        )
        self.assertEqual(first, latest)
        self.assertNotEqual(first, other)
        self.assertTrue(first[1])
        same_ref = (
            example_key(workflow, "push", main, 21),
            example_key(workflow, "push", main, 22),
            example_key(workflow, "workflow_dispatch", main, 23),
            example_key(workflow, "schedule", main, 24),
            example_key(workflow, "push", main, 21, 2),
        )
        self.assertEqual(len({key for key, _ in same_ref}), len(same_ref))
        self.assertTrue(all(not cancel for _, cancel in same_ref))
        self.assertNotIn(first[0], {key for key, _ in same_ref})

    def test_static_workflow_has_no_container_runtime(self):
        """ブランチの静的ジョブにはComposeレンダリングしかない。"""
        command_text = "\n".join(
            step.get("run", "")
            for step in definition(STATIC)["jobs"]["source"]["steps"]
        )
        shell = command_text.replace(chr(92) + "\n", " ")
        compose = re.findall(r"docker compose[^\n]*", shell)
        self.assertGreaterEqual(len(compose), 7)
        self.assertTrue(all("config --quiet" in line for line in compose))
        self.assertNotRegex(shell, r"(?m)docker (run|pull|build|exec)\b")
        self.assertIn("python -m unittest discover", command_text)
        self.assertIn("gitleaks git --redact=100", command_text)
        self.assertIn("gitleaks dir --redact=100", command_text)
        self.assertIn("scripts/check-source.py --history", command_text)

    def test_verified_and_poc_tls_stay_a_single_matrix(self):
        """二方式の実受入と、verified側だけの固定イメージスキャン。"""
        jobs = definition("cdc-infrastructure")["jobs"]
        self.assertEqual(set(jobs), {"isolated"})
        job = jobs["isolated"]
        values = job["strategy"]["matrix"]["sql-tls"]
        self.assertEqual(values, ["verified", "poc"])
        steps = job["steps"]
        self.assertEqual(
            sum(
                "run.sh --cdc-infrastructure" in step.get("run", "")
                for step in steps
            ),
            1,
        )
        scanners = [
            step
            for step in steps
            if "cdc_infrastructure_image_gate" in step.get("run", "")
        ]
        self.assertEqual(len(scanners), 1)
        self.assertIn("matrix.sql-tls == 'verified'", scanners[0]["if"])
