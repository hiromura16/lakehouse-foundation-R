"""Foundation Rの起動境界。テストからGitHubやコンテナへ接続しない。"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
STATIC = "validate"
CORE = ("native", "cdc-infrastructure")
PR_ONLY = ("influx-local",)
HOSTED_ACCEPTANCE = ("generic-cdc-e2e",)
MANUAL_ONLY = ("evaluation", "iceberg-interoperability", "rustfs")
STACKED_PR = ("archive-multipart", "recovery", "telemetry")
FOCUSED = (
    "alerting",
    "archive-multipart",
    "cdc-ui",
    "duckdb-ui",
    "edge",
    "observability",
    "postgresql",
    "recovery",
    "renovate",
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
SOURCE_GROUP = GROUP.replace(
    "${{ github.workflow }}-",
    "validate-public-source-${{ inputs.generic-cdc-poc && 'cdc-poc' || "
    "'standalone' }}-",
)
CANCEL = "${{ github.event_name == 'pull_request' }}"
GENERIC_OWNER = (
    "github.repository == 'hiromura16/lakehouse-foundation-R' && "
    "(github.event_name != 'pull_request' || "
    "github.event.pull_request.head.repo.full_name == github.repository)"
)


def definition(name):
    """GitHub構文のonを文字列のまま、固定のリポジトリ内YAMLを読む。"""
    return yaml.load(
        (WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )


def path_match(patterns, changed):
    """検証対象の * と **、後勝ちの除外だけを例に使う。"""
    include = False
    for rule in patterns:
        negative = rule.startswith("!")
        pattern = re.escape(rule[1:] if negative else rule)
        expression = (
            pattern.replace(r"\*\*", "\0")
            .replace(r"\*", "[^/]*")
            .replace("\0", ".*")
        )
        if re.fullmatch(expression, changed):
            include = not negative
    return include


def example_key(workflow, event, ref, run, attempt=1, *, number=None):
    """上で固定する式の分岐を、合成イベントで具体的なキーにする。"""
    if event == "pull_request":
        return f"{workflow}-{number or ref}", True
    return f"{workflow}-run-{run}-{attempt}", False


class TriggerBoundaryTest(unittest.TestCase):
    """作業枝で動作検証が立ち上がらず、mainの両方で維持される。"""

    def test_source_runs_on_pr_main_push_or_explicit_reuse(self):
        """作業枝pushは除外し、同一コミットのPoC明示呼出しを許可する。"""
        source = definition(STATIC)
        self.assertEqual(source["on"]["push"], {"branches": ["main"]})
        self.assertEqual(set(source["jobs"]), {"source"})
        self.assertFalse(source["on"]["pull_request"])
        reusable = source["on"]["workflow_call"]
        self.assertEqual(set(reusable), {"inputs"})
        self.assertEqual(set(reusable["inputs"]), {"generic-cdc-poc"})
        input_spec = reusable["inputs"]["generic-cdc-poc"]
        self.assertEqual(input_spec["type"], "boolean")
        self.assertEqual(input_spec["default"], "false")
        self.assertNotIn("secrets", reusable)
        for name in CORE:
            events = definition(name)["on"]
            for event in ("push", "pull_request"):
                with self.subTest(workflow=name, event=event):
                    if name == "native" and event == "pull_request":
                        self.assertNotIn("branches", events[event])
                    else:
                        self.assertEqual(events[event]["branches"], ["main"])
                    self.assertTrue(events[event]["paths"])
            self.assertEqual(
                events["push"]["paths"], events["pull_request"]["paths"]
            )

    def test_only_canonical_pull_90_deduplicates_public_source(self):
        """同一の汎用CDC呼出しは継続し、他のPRやmainの検査は維持する。"""
        source = definition(STATIC)["jobs"]["source"]
        self.assertEqual(
            source["if"],
            "github.event_name != 'pull_request' || "
            "(github.event.pull_request.head.repo.full_name == "
            "github.repository && "
            "(inputs.generic-cdc-poc || github.repository != "
            "'hiromura16/lakehouse-foundation-R' || "
            "github.event.pull_request.number != 90 || "
            "github.event.pull_request.base.ref != 'main' || "
            "github.event.pull_request.head.ref != "
            "'codex/generic-cdc-acceptance'))",
        )
        generic = definition("generic-cdc-e2e")
        call = generic["jobs"]["source-quality"]
        self.assertEqual(call["uses"], "./.github/workflows/validate.yml")
        self.assertEqual(call["with"], {"generic-cdc-poc": "true"})
        event = generic["on"]["pull_request"]
        self.assertIn("main", event["branches"])
        self.assertIn(".github/workflows/validate.yml", event["paths"])

    def test_core_paths_match_real_inputs_not_unrelated_markdown(self):
        """無関係な文書を除外し、配布物・設定・canaryを外さない。"""
        native = definition("native")["on"]["pull_request"]["paths"]
        cdc = definition("cdc-infrastructure")["on"]["pull_request"]["paths"]
        for path in (
            "README.md",
            "docs/operations/OPERATIONS.md",
            "docs/reviews/cdc-infrastructure.md",
            "monitoring/core/MAINTENANCE.md",
            "tests/integration/sqlserver/README.md",
        ):
            with self.subTest(path=path):
                self.assertFalse(path_match(native, path))
                self.assertFalse(path_match(cdc, path))
        for path in (
            "deploy/operations/compose.gui.yaml",
            "deploy/monitoring/compose.alerting.yaml",
            "native/gui/nginx.conf",
            "operations/backup/backup-native.py",
            "poc/compose.yaml",
            "poc/compose.diagnostics.yaml",
            "poc/expected-demo.json",
            "infra/openobserve/Dockerfile",
            "examples/ai/requirements-mcp.lock",
            "tests/integration/native/monitoring_acceptance.py",
            "docs/presentation/index.html",
            "docs/native/images/runtime-demo.png",
            ".github/workflows/native.yml",
            "infra/cdc/Dockerfile",
            "tests/integration/compose_images.py",
            "native/Dockerfile",
            ".github/actions/setup-pinned-uv/action.yml",
        ):
            with self.subTest(path=path):
                self.assertTrue(path_match(native, path))
        for path in (
            "compose.cdc.infrastructure.verified-tls.yaml",
            "infra/cdc-infrastructure/private-sql-check.sh",
            "infra/cdc-infrastructure/verify-fedora-rpms.sh",
            "scripts/cdc_infrastructure_records.py",
            "tests/integration/sqlserver/run.sh",
            "tests/integration/sqlserver/cdc_infrastructure_secret_gate.py",
            "tests/test_cdc_infrastructure_secret_gate.py",
            "tests/test_cdc_host_uid_probe.py",
            ".github/workflows/cdc-infrastructure.yml",
            ".github/actions/setup-pinned-uv/action.yml",
        ):
            with self.subTest(path=path):
                self.assertTrue(path_match(cdc, path))
                if path != ".github/actions/setup-pinned-uv/action.yml":
                    self.assertFalse(path_match(native, path))
        self.assertFalse(path_match(cdc, "deploy/operations/compose.gui.yaml"))
        self.assertTrue(path_match(cdc, "compose.cdc.infrastructure.yaml"))
        self.assertFalse(path_match(native, "compose.cdc.infrastructure.yaml"))
        for unrelated in (
            "native/edge/application.py",
            "evaluation/config.toml",
            "evaluation/telemetry/runtime.py",
        ):
            self.assertFalse(path_match(native, unrelated))

    def test_existing_focused_workflow_scopes(self):
        """既存の個別受入のパス条件・PR限定・手動・定期を維持する。"""
        for name in FOCUSED:
            events = definition(name)["on"]
            with self.subTest(workflow=name):
                self.assertEqual(events["push"]["branches"], ["main"])
                if name in STACKED_PR:
                    self.assertNotIn("branches", events["pull_request"])
                else:
                    self.assertEqual(
                        events["pull_request"]["branches"], ["main"]
                    )
                self.assertTrue(events["push"]["paths"])
                self.assertEqual(
                    events["push"]["paths"], events["pull_request"]["paths"]
                )
                if name not in ("cdc-ui", "observability"):
                    self.assertIn("workflow_dispatch", events)
        local_influx = definition("influx-local")["on"]
        self.assertEqual(set(local_influx), {"pull_request"})
        self.assertEqual(local_influx["pull_request"]["branches"], ["main"])
        self.assertTrue(local_influx["pull_request"]["paths"])
        self.assertIn("workflow_dispatch", definition("native")["on"])
        self.assertIn("workflow_dispatch", definition(STATIC)["on"])
        self.assertTrue(definition("cdc-ui")["on"]["schedule"][0]["cron"])

    def test_generic_cdc_isolated_hosted_acceptance(self):
        """汎用CDCは同一repoの指定baseか、手動実行だけに限定する。"""
        doc = definition("generic-cdc-e2e")
        self.assertEqual(set(doc["on"]), {"pull_request", "workflow_dispatch"})
        pr = doc["on"]["pull_request"]
        self.assertEqual(
            pr["branches"], ["main", "codex/generic-cdc-pg-iceberg"]
        )
        paths = pr["paths"]
        for changed in (
            "native/cdc.py",
            "infra/cdc/generic_runtime.py",
            "infra/cdc_control/store.py",
            "tests/integration/generic_cdc/run.sh",
            "tests/integration/sqlserver/cdc_poc_runtime_images.py",
            ".github/workflows/validate.yml",
            "deploy/sources/compose.cdc.yaml",
        ):
            with self.subTest(changed=changed):
                self.assertTrue(path_match(paths, changed))
        self.assertFalse(path_match(paths, "README.md"))
        jobs = doc["jobs"]
        self.assertEqual(
            set(jobs), {"source-quality", "synthetic", "gate-results"}
        )
        source = jobs["source-quality"]
        self.assertEqual(source["if"], GENERIC_OWNER)
        self.assertEqual(source["uses"], "./.github/workflows/validate.yml")
        self.assertEqual(source["with"], {"generic-cdc-poc": "true"})
        job = jobs["synthetic"]
        self.assertEqual(job["needs"], "source-quality")
        self.assertEqual(job["runs-on"], "ubuntu-26.04")
        self.assertEqual(job["if"], GENERIC_OWNER)
        self.assertEqual(
            set(job["outputs"]),
            {
                "build-oci",
                "trino-os",
                "security-minimum",
                "cdc-e2e",
                "cleanup",
            },
        )
        self.assertEqual(
            job["outputs"]["trino-os"],
            "${{ steps.security-minimum.outputs.trino-os }}",
        )
        report = jobs["gate-results"]
        self.assertEqual(report["needs"], ["source-quality", "synthetic"])
        self.assertEqual(report["runs-on"], "ubuntu-26.04")
        self.assertEqual(report["if"], "always() && " + GENERIC_OWNER)
        for candidate in jobs.values():
            self.assertNotIn("secrets", candidate)
            self.assertNotIn("secrets.", repr(candidate))
            self.assertNotIn("permissions", candidate)

    def test_native_contract_hash_runs_only_when_dispatched(self):
        """自動分はソース品質に一本化し、手動分の契約照合は残す。"""
        native_steps = definition("native")["jobs"]["compose"]["steps"]
        native_hash = next(
            step
            for step in native_steps
            if step.get("run") == "python3 native/check_contracts.py"
        )
        self.assertEqual(
            native_hash["if"], "github.event_name == 'workflow_dispatch'"
        )
        validate = definition(STATIC)
        self.assertEqual(validate["on"]["push"], {"branches": ["main"]})
        self.assertFalse(validate["on"]["pull_request"])
        validate_steps = validate["jobs"]["source"]["steps"]
        self.assertTrue(
            any(
                "python native/check_contracts.py" in step.get("run", "")
                and "if" not in step
                for step in validate_steps
            )
        )

    def test_archive_default_does_not_watch_manual_only_rustfs_overlay(self):
        """既定SeaweedFSとRustFS手動・専用検証を引き続き使える。"""
        archive = definition("archive-multipart")
        scope = archive["on"]["workflow_dispatch"]["inputs"]["scope"]
        self.assertEqual(scope["default"], "seaweedfs")
        self.assertEqual(scope["options"], ["seaweedfs", "rustfs", "all"])
        overlay = "tests/compose/compose.storage.rustfs.yaml"
        for event in ("push", "pull_request"):
            paths = archive["on"][event]["paths"]
            self.assertFalse(path_match(paths, overlay))
            for path in (
                "compose.yaml",
                "native/archive.py",
                "tests/integration/native/rustfs_archive.py",
            ):
                self.assertTrue(path_match(paths, path))

    def test_alternative_storage_acceptance_remains_manual(self):
        """代替構成の自動ビルドを止め、同じ受入を手動で残す。"""
        checks = {
            "rustfs": {"storage"},
            "iceberg-interoperability": {"append", "upsert"},
        }
        for name, jobs in checks.items():
            with self.subTest(workflow=name):
                workflow = definition(name)
                self.assertEqual(set(workflow["on"]), {"workflow_dispatch"})
                self.assertEqual(set(workflow["jobs"]), jobs)
        storage = definition("rustfs")["jobs"]["storage"]["steps"]
        self.assertTrue(
            any(
                "tests/compose/compose.storage.rustfs.yaml"
                in step.get("run", "")
                for step in storage
            )
        )

    def test_comparative_evaluation_retains_three_manual_jobs(self):
        """標準受入とは別に、三つの比較評価を手動で実行できる。"""
        workflow = definition("evaluation")
        self.assertEqual(set(workflow["on"]), {"workflow_dispatch"})
        self.assertEqual(
            set(workflow["jobs"]),
            {"engines", "business-sql", "factory-timeseries"},
        )

    def test_workflow_catalog_covers_every_file(self):
        """Actionsの表示名から分類と試験の目的を一意に辿れる。"""
        names = (
            STATIC,
            *CORE,
            *PR_ONLY,
            *HOSTED_ACCEPTANCE,
            *MANUAL_ONLY,
            *FOCUSED,
        )
        self.assertCountEqual(
            names, [path.stem for path in WORKFLOWS.glob("*.yml")]
        )
        labels = [definition(name)["name"] for name in names]
        self.assertEqual(len(set(labels)), len(labels))
        prefixes = {label.split(" / ", 1)[0] for label in labels}
        self.assertEqual(
            prefixes,
            {
                "品質",
                "保存・処理",
                "入力・接続",
                "CDC",
                "障害復旧",
                "運用・UI",
                "依存管理",
            },
        )

    def test_concurrency_permissions_and_trusted_pr(self):
        """ワークフローごとの取消、同一repoの通常PR、読取り権限だけ。"""
        for name in (
            STATIC,
            *CORE,
            *PR_ONLY,
            *HOSTED_ACCEPTANCE,
            *MANUAL_ONLY,
            *FOCUSED,
        ):
            with self.subTest(workflow=name):
                doc = definition(name)
                self.assertEqual(doc["permissions"], {"contents": "read"})
                self.assertEqual(
                    doc["concurrency"],
                    {
                        "group": SOURCE_GROUP if name == STATIC else GROUP,
                        "cancel-in-progress": CANCEL,
                    },
                )
                self.assertNotIn("pull_request_target", doc["on"])
                for job_name, job in doc["jobs"].items():
                    if (
                        name == "cdc-infrastructure"
                        and job_name != "transport-ready"
                    ):
                        if job_name == "isolated":
                            self.assertEqual(job["if"], "always()")
                            self.assertNotIn("secrets.", repr(job))
                        else:
                            self.assertIn("transport-ready", job["needs"])
                            self.assertIn(
                                "needs.transport-ready.outputs.attempt",
                                job["if"],
                            )
                        continue
                    self.assertIn(
                        "github.event.pull_request.head.repo.full_name"
                        " == github.repository",
                        job["if"],
                    )

    def test_heavy_matrices_route_only_representative_automatic_cases(self):
        """手動で全シナリオを選べ、通常イベントでは先頭の代表例だけを使う。"""
        expected = (
            ("archive-multipart", "scope", "storage", ["seaweedfs", "rustfs"]),
            ("recovery", "scope", "archive-postgres", ["current", "previous"]),
        )
        for name, field, axis, choices in expected:
            with self.subTest(workflow=name):
                workflow = definition(name)
                inputs = workflow["on"]["workflow_dispatch"]["inputs"][field]
                self.assertEqual(inputs["default"], choices[0])
                self.assertEqual(inputs["options"], [*choices, "all"])
                (job,) = workflow["jobs"].values()
                expression = job["strategy"]["matrix"][axis]
                (plan,) = re.findall(r"fromJSON\('([^']+)'\)", expression)
                self.assertEqual(
                    json.loads(plan),
                    {
                        **{choice: [choice] for choice in choices},
                        "all": choices,
                    },
                )
                self.assertIn(
                    f"[inputs.{field} || '{choices[0]}']", expression
                )

    def test_telemetry_runs_three_protocols_with_full_option(self):
        """標準のMQTT・OPC UA・Modbusを保ち、手動でRTUやNisshiも選べる。"""
        telemetry = definition("telemetry")
        choice = telemetry["on"]["workflow_dispatch"]["inputs"]["scope"]
        self.assertEqual(choice["default"], "standard")
        self.assertEqual(choice["options"], ["standard", "full"])
        (job,) = telemetry["jobs"].values()
        expression = job["strategy"]["matrix"]["scenario"]
        full, standard = map(
            json.loads, re.findall(r"fromJSON\('([^']+)'\)", expression)
        )
        self.assertIn("inputs.scope == 'full' &&", expression)
        self.assertEqual(
            standard, ["MQTTとRedpanda", "OPC UAとRedpanda", "Modbus TCP"]
        )
        self.assertEqual(
            full,
            [
                *standard,
                "Modbus RTU仮想シリアル",
                "MQTTとNisshi",
                "OPC UAとNisshi",
            ],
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
        self.assertIn("tools/quality/check-source.py --history", command_text)

    def test_inline_json_check_rejects_invalid_json(self):
        """CIの実コードで、隠しJSONまで読み、異常値を表示せず失敗。"""
        steps = definition(STATIC)["jobs"]["source"]["steps"]
        run = next(
            s["run"]
            for s in steps
            if "JSON files checked." in s.get("run", "")
        )
        snippet = run.split("python - <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            hidden = root / ".hidden"
            hidden.mkdir()
            source = hidden / "sample.JSON"
            ignored = root / ".git"
            ignored.mkdir()
            (ignored / "mock.json").write_text("ignored invalid")
            for fixture, success in (
                ('{"fixture": 1}', True),
                ('{"fixture": NaN}', False),
                ('{"fixture":', False),
            ):
                source.write_text(fixture)
                result = subprocess.run(
                    [sys.executable, "-c", snippet],
                    cwd=root,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode == 0, success)
                if success:
                    self.assertEqual(
                        result.stdout, "PASS: 1 JSON files checked.\n"
                    )
                else:
                    self.assertEqual(
                        result.stderr, "FAIL: JSON source syntax.\n"
                    )

    def test_cdc_smoke_is_default_and_full_acceptance_is_explicit(self):
        """自動実行の短縮範囲と手動の完全受入を確認する。"""
        workflow = definition("cdc-infrastructure")
        choices = workflow["on"]["workflow_dispatch"]["inputs"]["suite"]
        self.assertEqual(choices["default"], "smoke")
        self.assertEqual(
            choices["options"],
            ["smoke", "namespace", "full-verified", "full-poc"],
        )
        jobs = workflow["jobs"]
        self.assertEqual(
            set(jobs),
            {
                "transport-ready",
                "build-oci",
                "security-gate",
                "functional-cdc",
                "isolated",
            },
        )
        isolated = jobs["isolated"]
        self.assertIn("always()", isolated["if"])
        self.assertEqual(
            isolated["needs"],
            [
                "transport-ready",
                "build-oci",
                "security-gate",
                "functional-cdc",
            ],
        )
        job = jobs["functional-cdc"]
        self.assertIn("&& 60", job["timeout-minutes"])
        self.assertIn("&& 30 || 20", job["timeout-minutes"])
        for item in jobs.values():
            self.assertNotIn("strategy", item)
            self.assertNotIn("continue-on-error", item)
        for name, script in (
            ("build-oci", "cdc_infrastructure_images.sh"),
            ("security-gate", "cdc_infrastructure_image_gate"),
            ("functional-cdc", "run.sh --cdc-infrastructure"),
        ):
            self.assertEqual(
                [
                    job_name
                    for job_name, item in jobs.items()
                    for step in item["steps"]
                    if script in step.get("run", "")
                ],
                [name],
            )
        steps = [step.get("run", "") for step in job["steps"]]
        self.assertTrue(
            any("handoff" in step and "consume" in step for step in steps)
        )
        acceptance = next(
            step
            for step in job["steps"]
            if "run.sh --cdc-infrastructure" in step.get("run", "")
        )
        suite = acceptance["env"]["CDC_INFRA_FIXTURE_SUITE"]
        self.assertIn("inputs.suite", suite)
        self.assertIn("github.event.pull_request.labels.*.name", suite)
        self.assertIn("'cdc-namespace'", suite)
        self.assertIn("|| 'smoke'", suite)

    def test_cdc_oci_is_encrypted_and_either_gate_failure_rejects(self):
        """公開物は暗号文だけとし、成功以外の結果を集約ゲートが拒否する。"""
        jobs = definition("cdc-infrastructure")["jobs"]
        upload = next(
            step["with"]
            for step in jobs["build-oci"]["steps"]
            if "actions/upload-artifact@" in step.get("uses", "")
        )
        self.assertTrue(upload["path"].endswith(".tar.age"))
        self.assertNotIn("*", upload["path"])
        self.assertNotIn("secrets.", repr(jobs["build-oci"]))
        for name in ("security-gate", "functional-cdc"):
            job = jobs[name]
            self.assertEqual(job["needs"], ["transport-ready", "build-oci"])
            download = next(
                step["with"]
                for step in job["steps"]
                if "actions/download-artifact@" in step.get("uses", "")
            )
            self.assertEqual(download["digest-mismatch"], "error")
            self.assertIn(
                "needs.build-oci.outputs.artifact-id", download["artifact-ids"]
            )
            self.assertNotIn("run-id", download)
            self.assertNotIn("pattern", download)
            self.assertEqual(
                repr(job).count("secrets.CDC_INFRA_OCI_AGE_IDENTITY"), 1
            )
        names = (
            "CDC_TRANSPORT_RESULT",
            "CDC_BUILD_RESULT",
            "CDC_SECURITY_RESULT",
            "CDC_FUNCTIONAL_RESULT",
        )
        run = jobs["isolated"]["steps"][0]["run"]
        for results in (
            ("success", "success", "success", "success"),
            ("skipped", "skipped", "skipped", "skipped"),
            ("failure", "skipped", "skipped", "skipped"),
            ("success", "failure", "skipped", "skipped"),
            ("success", "success", "failure", "success"),
            ("success", "success", "success", "failure"),
            ("success", "success", "success", "cancelled"),
            ("success", "success", "skipped", "success"),
        ):
            with self.subTest(results=results):
                outcome = subprocess.run(
                    ["bash", "-c", run],
                    env=dict(zip(names, results, strict=True)),
                    capture_output=True,
                    check=False,
                    timeout=5,
                )
                self.assertEqual(
                    outcome.returncode == 0, set(results) == {"success"}
                )

    def test_cdc_transport_preflight_owner_and_attempt(self):
        """同一repo・所有者・試行に絞り、鍵なしでは暗号化・復号を起動しない。"""
        workflow = definition("cdc-infrastructure")
        self.assertNotIn("pull_request_target", workflow["on"])
        jobs = workflow["jobs"]
        ready = jobs["transport-ready"]
        for condition in (
            "github.repository == 'hiromura16/lakehouse-foundation-R'",
            "github.repository_owner == 'hiromura16'",
            "github.actor == 'hiromura16'",
            "github.triggering_actor == 'hiromura16'",
            "github.event_name == 'pull_request'",
            "github.event.pull_request.head.repo.full_name == "
            "github.repository",
            "github.event.pull_request.user.login == 'hiromura16'",
            "github.event.pull_request.base.ref == 'main'",
            "github.event_name == 'push'",
            "github.event_name == 'workflow_dispatch'",
            "github.ref == 'refs/heads/main'",
        ):
            self.assertIn(condition, ready["if"])
        self.assertEqual(set(ready["outputs"]), {"attempt"})
        self.assertFalse(any("uses" in step for step in ready["steps"]))
        for name in ("build-oci", "security-gate", "functional-cdc"):
            self.assertEqual(
                jobs[name]["if"],
                "needs.transport-ready.outputs.attempt == github.run_attempt",
            )
            self.assertTrue(
                any(
                    "handoff cleanup" in step.get("run", "")
                    and step.get("if") == "always()"
                    for step in jobs[name]["steps"]
                )
            )
        preflight = ready["steps"][0]["run"]
        recipient = "age1" + "q" * 58
        key = "AGE-SECRET-KEY-1" + "Q" * 58
        for public, identity, attempt, allowed in (
            (recipient, key, "2", True),
            (recipient, "", "2", False),
            ("", key, "2", False),
            (recipient, "malformed", "2", False),
            (recipient, key, "", False),
        ):
            with (
                self.subTest(allowed=allowed),
                tempfile.TemporaryDirectory() as temp,
            ):
                output = Path(temp) / "output"
                run = subprocess.run(
                    ["bash", "-e", "-c", preflight],
                    env={
                        "CDC_INFRA_OCI_AGE_RECIPIENT": public,
                        "CDC_INFRA_OCI_AGE_IDENTITY": identity,
                        "GITHUB_RUN_ATTEMPT": attempt,
                        "GITHUB_OUTPUT": str(output),
                    },
                    capture_output=True,
                    check=False,
                    timeout=5,
                )
                self.assertEqual(run.returncode == 0, allowed)
                self.assertNotIn(key.encode(), run.stdout + run.stderr)
                self.assertEqual(output.exists(), allowed)
                if allowed:
                    self.assertEqual(output.read_text(), "attempt=2\n")

    def test_requested_cdc_scope_rejects_failure_or_residual_state(self):
        """実ワークフローで指定した受入だけが一度動くことを確認する。"""
        steps = definition("cdc-infrastructure")["jobs"]["functional-cdc"][
            "steps"
        ]
        run = next(
            s["run"]
            for s in steps
            if "run.sh --cdc-infrastructure" in s.get("run", "")
        )
        for suite, case, expected in (
            ("smoke", "ok", [("poc", "smoke")]),
            ("namespace", "ok", [("poc", "namespace")]),
            ("namespace", "failed", [("poc", "namespace")]),
            ("full-verified", "ok", [("verified", "full")]),
            ("full-poc", "ok", [("poc", "full")]),
            ("invalid", "invalid-suite", []),
            ("smoke", "unexpected-alias", [("poc", "smoke")]),
            ("smoke", "failed", [("poc", "smoke")]),
            ("full-poc", "residual", [("poc", "full")]),
            ("full-verified", "inspect-error", []),
            ("full-verified", "stale-alias", []),
            ("full-verified", "wrong-alias", [("verified", "full")]),
            ("full-verified", "wrong-oci-id", [("verified", "full")]),
            ("full-verified", "typed-manifest", [("verified", "full")]),
            ("full-verified", "alias-inspect-error", [("verified", "full")]),
            ("full-verified", "alias-remove-error", [("verified", "full")]),
            ("full-verified", "alias-stuck", [("verified", "full")]),
        ):
            with (
                self.subTest(suite=suite, case=case),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory)
                commands = root / "bin"
                commands.mkdir()
                fixture = root / "tests/integration/sqlserver"
                fixture.mkdir(parents=True)
                (root / "scripts").mkdir()
                script = "scripts/cdc_infrastructure_images.py"
                shutil.copyfile(WORKFLOWS.parents[1] / script, root / script)

                for kind, config, manifest in (
                    ("kafka", "a", "c"),
                    ("connect", "b", "d"),
                ):
                    manifest_value = "sha256:" + manifest * 64
                    if case == "typed-manifest" and kind == "connect":
                        manifest_value = 7
                    (root / f"{kind}.json").write_text(
                        json.dumps(
                            {
                                "config": "sha256:" + config * 64,
                                "manifest": manifest_value,
                            }
                        ),
                        encoding="utf-8",
                    )
                if case == "stale-alias":
                    (root / "kafka.alias").touch()
                (fixture / "run.sh").write_text(
                    "set -eu\n"
                    'test "$1" = --cdc-infrastructure\n'
                    'test -d "$TMPDIR"\n'
                    'printf "%s %s %s\\n" "$CDC_INFRA_FIXTURE_TLS" '
                    '"$CDC_INFRA_FIXTURE_SCOPE" "$TMPDIR" '
                    '>> "$RUNNER_TEMP/modes"\n'
                    '[[ "$CASE" != failed ]] || exit 19\n'
                    'if [[ "$CASE" == residual ]]; '
                    'then touch "$RUNNER_TEMP/residual"; fi\n'
                    'if [[ "$CDC_INFRA_FIXTURE_SCOPE" == full || '
                    '"$CASE" == unexpected-alias ]]; then\n'
                    '  touch "$RUNNER_TEMP/kafka.alias" '
                    '"$RUNNER_TEMP/connect.alias"\n'
                    "fi\n",
                    encoding="utf-8",
                )
                for name, body in (
                    ("id", "echo 1001"),
                    ("uv", "exit 0"),
                    (
                        "docker",
                        """set -eu
[[ "$CASE" != inspect-error ]] || exit 22
[[ "$1 $2" == "--context default" ]]
if [[ "$3" != image ]]; then
  if [[ -f "$RUNNER_TEMP/residual" && "$3" == volume ]]; then
    echo residual-id
  fi
  exit 0
fi
case "${!#}" in
  *-kafka:oci-*) kind=kafka; letter=c; config=a ;;
  *-connect:oci-*) kind=connect; letter=d; config=b ;;
  *) exit 23 ;;
esac
printf -v digits '%064d' 0
ref="foundation-r-cdc-$kind:oci-${digits//0/$config}"
[[ "${!#}" == "$ref" || "${!#}" == "reference=$ref" ]]
tag="$RUNNER_TEMP/$kind.alias"
case "$4" in
  ls) if [[ -f "$tag" ]]; then echo alias-id; fi ;;
  inspect)
    [[ -f "$tag" && "$CASE" != alias-inspect-error ]]
    [[ "$5 $6" == "--platform linux/amd64" && "$7" == --format ]]
    type=application/vnd.oci.image.manifest.v1+json
    if [[ "$CASE" == wrong-alias && "$kind" == connect ]]; then
      letter=b
    fi
    manifest="sha256:${digits//0/$letter}"
    id="$manifest"
    if [[ "$CASE" == wrong-oci-id && "$kind" == connect ]]; then
      id="sha256:${digits//0/$config}"
    fi
    printf '{"mediaType":"%s","digest":"%s"}\\n' "$type" "$manifest"
    printf '"%s"\\n"linux"\\n"amd64"\\n' "$id"
    ;;
  rm)
    [[ "$5" == --no-prune && "$CASE" != alias-remove-error ]]
    if [[ "$CASE" != alias-stuck ]]; then rm -- "$tag"; fi
    ;;
  *) exit 24 ;;
esac""",
                    ),
                ):
                    command = commands / name
                    command.write_text(
                        "#!/bin/bash\n" + body + "\n", encoding="utf-8"
                    )
                    command.chmod(0o700)
                result = subprocess.run(
                    ["bash", "-c", run],
                    cwd=root,
                    env={
                        "PATH": f"{commands}{os.pathsep}{os.defpath}",
                        "CASE": case,
                        "CDC_INFRA_FIXTURE_SUITE": suite,
                        "RUNNER_TEMP": str(root),
                        "CDC_INFRA_ARCHIVES_DIR": str(root),
                    },
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                rows = root / "modes"
                called = [
                    tuple(row.split())
                    for row in (
                        rows.read_text(encoding="utf-8").splitlines()
                        if rows.exists()
                        else []
                    )
                ]
                self.assertEqual([entry[:2] for entry in called], expected)
                for mode, _, scratch in called:
                    path = Path(scratch)
                    self.assertEqual(path.parent, root)
                    self.assertTrue(path.name.startswith(f"cdc-sql-{mode}."))
                self.assertEqual(result.returncode == 0, case == "ok")
                self.assertNotIn("residual-id", result.stdout + result.stderr)
                self.assertEqual(
                    "CDC_INFRA_MODE_COMPLETE=" in result.stdout,
                    case == "ok",
                )
                if case == "invalid-suite":
                    self.assertIn("CDC_INFRA_BAD_SUITE", result.stderr)
                if case in ("residual", "inspect-error"):
                    self.assertIn(
                        "CDC_INFRA_SCOPE_NOT_EMPTY="
                        + (
                            "poc:after"
                            if case == "residual"
                            else "verified:before"
                        ),
                        result.stderr,
                    )
                if case in (
                    "stale-alias",
                    "wrong-alias",
                    "wrong-oci-id",
                    "typed-manifest",
                    "alias-inspect-error",
                    "alias-remove-error",
                    "alias-stuck",
                ):
                    phase = "before" if case == "stale-alias" else "after"
                    self.assertIn(
                        f"CDC_INFRA_OCI_ALIAS_SCOPE_FAILED=verified:{phase}",
                        result.stderr,
                    )
                    self.assertTrue((root / "kafka.alias").exists())
                if case in (
                    "wrong-alias",
                    "wrong-oci-id",
                    "typed-manifest",
                    "alias-inspect-error",
                ):
                    self.assertTrue((root / "connect.alias").exists())
                if case == "ok":
                    self.assertFalse(list(root.glob("*.alias")))
                if case == "unexpected-alias":
                    self.assertIn(
                        "CDC_INFRA_OCI_ALIAS_SCOPE_FAILED=poc:after",
                        result.stderr,
                    )
                    self.assertTrue((root / "kafka.alias").exists())
