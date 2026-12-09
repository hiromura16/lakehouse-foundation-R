"""同一repo・使い捨て境界と受入トリガーを静的検査する。"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hosted_stage import from_hosted
from prepare_services import connector_request

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/generic-cdc-e2e.yml"


class HostedWiringTest(unittest.TestCase):
    """単体検査は外部接続やDocker起動を行わない。"""

    def test_effective_dependencies_trigger_ordinary_same_repo_pr(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        for dependency in (
            "tests/integration/generic_cdc/**",
            "infra/cdc/**",
            "infra/cdc_control/**",
            "infra/cdc-infrastructure/**",
            "native/cdc.py",
            "native/Dockerfile",
            "compose.yaml",
            "deploy/sources/compose.cdc.yaml",
            "native/edge/**",
        ):
            self.assertIn(f"\n      - {dependency}\n", text)
        self.assertIn("branches: [main, codex/generic-cdc-pg-iceberg]", text)
        self.assertIn("runs-on: ubuntu-26.04", text)
        self.assertLess(
            text.index("cdc_infrastructure_image_gate"),
            text.index("tests/integration/generic_cdc/run.sh\n"),
        )
        compose = (
            ROOT / "tests/integration/generic_cdc/"
            "compose.services.generic-cdc-e2e.yaml"
        ).read_text()
        for slot in ("KAFKA", "CONNECT"):
            self.assertIn(
                f"image: ${{GENERIC_CDC_{slot}_IMAGE:?}}\n"
                "    pull_policy: never",
                compose,
            )
        self.assertIn("pull_request.head.repo.full_name", text)
        self.assertNotIn("pull_request_target", text)
        self.assertIn("persist-credentials: false", text)

    def test_trino_readback_does_not_publish_a_host_port(self):
        suite = ROOT / "tests/integration/generic_cdc"
        compose = (suite / "compose.trino.generic-cdc-e2e.yaml").read_text()
        self.assertNotIn("\n    ports:", compose)
        self.assertIn(
            "networks: [generic_cdc_query, generic_cdc_readback]", compose
        )
        probe = compose.split("  trino-readback:\n")[1].split("  catalog:")[0]
        self.assertIn("networks: [generic_cdc_readback]", probe)
        self.assertNotIn("env_file:", probe)
        self.assertIn("generic_cdc_readback:\n    internal: true", compose)
        runner = (suite / "run.sh").read_text()
        self.assertIn(
            'run_pinned base trino-readback 360 -- "$stage_name"',
            runner,
        )
        self.assertNotIn("port trino-generic-cdc", runner)

    def test_restore_handoff_preserves_maintenance_boundary(self):
        suite = ROOT / "tests/integration/generic_cdc"
        fixture = (suite / "control_backup_probe.py").read_text()
        self.assertIn(
            "bootstrap(admin, _TARGET, restore_target=True)", fixture
        )
        self.assertLess(
            fixture.index("prove_session_capacity(app_password, 1)"),
            fixture.index("ALTER DATABASE {} CONNECTION LIMIT 2"),
        )
        self.assertLess(
            fixture.index("ALTER DATABASE {} CONNECTION LIMIT 2"),
            fixture.index("prove_session_capacity(app_password, 2)"),
        )
        self.assertIn('sqlstate == "53300"', fixture)
        runner = (suite / "run.sh").read_text()
        self.assertIn("runtime-stopped code=KAFKA_CHECKPOINT_DIVERGED", runner)
        self.assertIn('[[ "$actual" == KAFKA_CHECKPOINT_DIVERGED ]]', runner)

    def test_pgadmin_fixture_uses_product_loopback_without_publish(self):
        suite = ROOT / "tests/integration/generic_cdc"
        runner = (suite / "run.sh").read_text()
        compose = (suite / "compose.pgadmin.generic-cdc-e2e.yaml").read_text()
        self.assertIn("scripts/cdc_pgadmin_loopback.py", runner)
        self.assertIn('--tls-cert "$CDC_PGADMIN_TLS_CERT" --port 0', runner)
        self.assertIn('--cacert "$CDC_PGADMIN_TLS_CERT"', runner)
        self.assertNotIn("port cdc-control-pgadmin", runner)
        self.assertNotIn("CDC_PGADMIN_PORT", runner)
        self.assertNotIn("ports:", compose)

    def test_browser_pins_cert_before_accessing_any_password(self):
        suite = ROOT / "tests/integration/generic_cdc"
        runner = (suite / "run.sh").read_text()
        browser = (suite / "pgadmin_browser.mjs").read_text()
        self.assertIn("certutil -A", runner)
        self.assertIn("-t 'P,,'", runner)
        self.assertIn(".local/share/pki/nssdb", runner)
        self.assertIn("HOME: home", browser)
        self.assertIn("ERR_CERT_AUTHORITY_INVALID", browser)
        self.assertNotIn("ignoreHTTPSErrors", browser)
        self.assertNotIn("ignore-certificate-errors", browser)
        self.assertLess(
            browser.index("ERR_CERT_AUTHORITY_INVALID"),
            browser.index('secret("pgadmin.password")'),
        )
        self.assertLess(
            browser.index("GENERIC_CDC_PGADMIN_BROWSER_PINNED_CERT_TRUSTED"),
            browser.index('secret("control-reader.password")'),
        )

    def test_pgadmin_reader_ui_and_authoritative_postgres_permissions(self):
        suite = ROOT / "tests/integration/generic_cdc"
        browser = (suite / "pgadmin_browser.mjs").read_text()
        reader = (suite / "pgadmin_db_probe.py").read_text()
        runner = (suite / "run.sh").read_text()
        self.assertIn("#id-object-explorer", browser)
        self.assertLess(
            browser.index('expand("Synthetic CDC Sources",'),
            browser.index('secret("control-reader.password")'),
        )
        self.assertLess(
            browser.index('expand("Databases",'),
            browser.index("Execute script"),
        )
        self.assertIn("current_user, current_database(), count(*)", browser)
        self.assertIn("HAVING count(*) > 0", browser)
        self.assertIn("BROWSER_READER_SELECT_PASS", browser)
        for sql in (
            "INSERT INTO",
            "UPDATE cdc_control",
            "DELETE FROM",
            "CREATE TABLE",
        ):
            self.assertNotIn(sql, browser)
            self.assertIn(sql, reader)
        self.assertIn('exc.sqlstate != "42501"', reader)
        self.assertIn("force_rollback=True", reader)
        self.assertIn('reject("lakekeeper", _READER, reader)', reader)
        off = runner.index("stop cdc-control-pgadmin")
        after_off = runner.index('control_read "$offset" restored', off)
        self.assertGreater(
            runner.index("GENERIC_CDC_PGADMIN_OFF_CDC_PROGRESS_PASS"),
            after_off,
        )

    def test_detailed_diagnostics_are_not_mandatory_hosted(self):
        suite = ROOT / "tests/integration/generic_cdc"
        runner = (suite / "run.sh").read_text()
        self.assertIn("1:--diagnostics) diagnostics_requested=1", runner)
        self.assertIn(
            'if ((diagnostics_requested)); then\n    phase="pgadmin-prepare"',
            runner,
        )
        self.assertIn(
            "GENERIC_CDC_PGADMIN_RUNTIME=NOT_RUN_ONSITE_REQUIRED",
            runner,
        )
        self.assertIn(
            "GENERIC_CDC_DETAILED_POSTGRES_DIAGNOSTICS="
            "NOT_RUN_ONSITE_REQUIRED",
            runner,
        )
        self.assertIn(
            "if ((diagnostics_requested)); then\n"
            "    phase=postgres-role-diagnostics",
            runner,
        )
        scope = runner.index("verify_compose_recipe diagnostics")
        self.assertLess(
            scope,
            runner.index("-d --wait --wait-timeout 120 catalog-db", scope),
        )
        self.assertNotIn("run.sh --diagnostics", WORKFLOW.read_text())

    def test_default_path_cannot_enter_backup_or_restore_diagnostics(self):
        runner = (ROOT / "tests/integration/generic_cdc/run.sh").read_text()
        definition = runner.index("run_restore_diagnostics() {")
        boundary = runner.index(
            "if ((diagnostics_requested)); then\n    run_restore_diagnostics",
            definition,
        )
        pgadmin = runner.index(
            'if ((diagnostics_requested)); then\n    phase="pgadmin-prepare"',
            boundary,
        )
        dispatch = runner[boundary:pgadmin]
        for call in (
            "restore_tool backup",
            "restore_tool restore",
            "restore_tool handoff",
            "reconcile-restored",
        ):
            self.assertIn(call, runner[definition:boundary])
            self.assertNotIn(call, runner[:definition] + runner[boundary:])
        script = (
            "set -e; diagnostics_requested=$1; "
            "run_restore_diagnostics() { echo RESTORE_INVOKED; return 19; }\n"
            + dispatch
        )
        default = subprocess.run(
            ["bash", "-c", script, "test", "0"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            default.stdout.strip(),
            "GENERIC_CDC_POSTGRES_BACKUP_RESTORE=NOT_RUN_ONSITE_REQUIRED",
        )
        explicit = subprocess.run(
            ["bash", "-c", script, "test", "1"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(explicit.returncode, 19)
        self.assertEqual(explicit.stdout.strip(), "RESTORE_INVOKED")
        stop = runner.index("phase=isolated-stop-consumer")
        reset = runner.index("phase=isolated-offset-reset-baseline")
        self.assertIn('"${compose[@]}" stop native-cdc', runner[stop:reset])
        self.assertNotIn("backup_offset", runner[stop:])
        self.assertIn(
            "expect_blocked KAFKA_CHECKPOINT_DIVERGED meters", runner[reset:]
        )

    def test_dependency_outages_and_forced_reset_require_explicit_diagnostics(
        self,
    ):
        runner = (ROOT / "tests/integration/generic_cdc/run.sh").read_text()
        for fn, marker, action, next_phase in (
            (
                "run_dependency_outage_diagnostics",
                "DEPENDENCY_OUTAGES",
                'stop "$dependency"',
                "phase=edge-outbox",
            ),
            (
                "run_forced_offset_reset_diagnostics",
                "FORCED_OFFSET_RESET",
                "--reset-offsets --to-offset",
                "phase=isolated-retention-gap",
            ),
        ):
            start = runner.index(f"{fn}() {{")
            branch = runner.index(
                f"if ((diagnostics_requested)); then\n    {fn}", start
            )
            end = runner.index(next_phase, branch)
            with self.subTest(function=fn):
                self.assertIn(action, runner[start:branch])
                self.assertNotIn(action, runner[:start] + runner[branch:])
                dispatch = runner[branch:end]
                script = (
                    "set -e; diagnostics_requested=$1; "
                    f"{fn}() {{ echo DIAGNOSTIC_INVOKED; return 23; }}\n"
                    + dispatch
                )
                default = subprocess.run(
                    ["bash", "-c", script, "test", "0"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    default.stdout.strip(),
                    f"GENERIC_CDC_{marker}=NOT_RUN_ONSITE_REQUIRED",
                )
                explicit = subprocess.run(
                    ["bash", "-c", script, "test", "1"],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(explicit.returncode, 23)
                self.assertEqual(explicit.stdout.strip(), "DIAGNOSTIC_INVOKED")
        self.assertIn("GENERIC_CDC_CONSUMER_RESTART_PROGRESS_PASS", runner)
        self.assertIn('for boundary in "${commit_boundaries[@]}"; do', runner)

    def test_only_bronze_live_commit_fault_required_by_default(self):
        runner = (ROOT / "tests/integration/generic_cdc/run.sh").read_text()
        select = runner.index("commit_boundaries=(bronze)")
        loop = runner.index(
            'for boundary in "${commit_boundaries[@]}"; do', select
        )
        dispatch = runner[select:loop]
        script = (
            "set -e; diagnostics_requested=$1;\n"
            + dispatch
            + 'printf "%s\\n" "${commit_boundaries[@]}"\n'
        )
        for mode, expected in (
            (
                "0",
                [
                    "GENERIC_CDC_EXTENDED_COMMIT_BOUNDARIES="
                    "NOT_RUN_ONSITE_REQUIRED",
                    "bronze",
                ],
            ),
            ("1", ["raw", "bronze", "before", "after"]),
        ):
            with self.subTest(mode=mode):
                result = subprocess.run(
                    ["bash", "-c", script, "test", mode],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.stdout.splitlines(), expected)
        finish = runner.index("run_dependency_outage_diagnostics() {", loop)
        fault = runner[loop:finish]
        assertions = (
            'control_read "$offset" new',
            'control_read "$offset" "$boundary"',
            'boundary_rows "$offset" "$boundary"',
            'control_read "$offset" restored',
            'boundary_rows "$offset" restored',
            "GENERIC_CDC_COMMIT_BOUNDARY_PASS=%s",
        )
        positions = [fault.index(assertion) for assertion in assertions]
        self.assertEqual(positions, sorted(set(positions)))

    def test_initial_snapshot_and_live_checkpoint_precede_streaming(self):
        runner = (ROOT / "tests/integration/generic_cdc/run.sh").read_text()
        stages = (
            "retry_for 240 snapshot_broker",
            "read_while_native_live snapshot /dev/null",
            'phase="initial-consumer-checkpoints"',
            "GENERIC_CDC_INITIAL_SNAPSHOT_VERIFIED",
            'sql < "$suite/20-stream.sql"',
        )
        positions = [runner.index(stage) for stage in stages]
        self.assertEqual(positions, sorted(set(positions)))

    def test_cleanup_requires_absence_not_just_compose_down(self):
        runner = (ROOT / "tests/integration/generic_cdc/run.sh").read_text()
        self.assertIn("label=com.docker.compose.project=$project", runner)
        self.assertIn("CLEANUP_QUERY_FAILED", runner)
        self.assertIn("CLEANUP_RESIDUAL", runner)
        self.assertIn('[[ -e "$stage" || -L "$stage" ]]', runner)
        start = runner.index("cleanup() {")
        end = runner.index("trap cleanup EXIT")
        cleanup = runner[start:end]
        self.assertLess(
            cleanup.index("down --volumes"),
            cleanup.index("verify_cleanup_resources"),
        )
        self.assertLess(
            cleanup.index("verify_cleanup_resources"),
            cleanup.index("CLEANUP=VERIFIED"),
        )

    def test_restart_and_final_uniqueness_are_mandatory(self):
        suite = ROOT / "tests/integration/generic_cdc"
        runner = (suite / "run.sh").read_text()
        before = runner.index(
            "restart_offset=$(control_read 0 initial meters)"
        )
        restart = runner.index("restart native-cdc", before)
        after = runner.index(
            'control_read "$restart_offset" restored', restart
        )
        progress = runner.index("GENERIC_CDC_CONSUMER_RESTART_PROGRESS_PASS")
        self.assertLess(before, restart)
        self.assertLess(after, progress)
        self.assertIn(
            "read_while_native_live boundary-rows", runner[after:progress]
        )
        unique = runner.index("readback unique-event-ids /dev/null")
        self.assertLess(
            unique, runner.index("GENERIC_CDC_SQL_TO_TRINO_PHASES_PASS")
        )
        self.assertGreater(unique, runner.index("isolated-retention-gap"))

    def test_runtime_recipe_and_actual_container_identity_are_required(self):
        suite = ROOT / "tests/integration/generic_cdc"
        runner = (suite / "run.sh").read_text()
        overlay = (suite / "compose.services.generic-cdc-e2e.yaml").read_text()
        self.assertIn('runtime_image bind "$project"', runner)
        self.assertIn(
            'runtime_image verify-compose "$project" "$scope"', runner
        )
        self.assertIn("config --format json 2>/dev/null |", runner)
        self.assertIn("verify_compose_recipe diagnostics", runner)
        self.assertIn('"$container" >&2', runner)
        self.assertIn('run --pull never --name "$name"', runner)
        self.assertIn("up --no-build --pull never", runner)
        self.assertNotIn("up -d --build", runner)
        self.assertNotIn("run --rm -T --no-deps", runner)
        self.assertIn("lakehouse:", overlay)
        self.assertIn("pull_policy: never", overlay)
        proof = runner.index("GENERIC_CDC_RUNTIME_ONEOFF_UNVERIFIED")
        self.assertLess(
            proof, runner.index('docker --context default rm "$container"')
        )
        self.assertLess(proof, runner.index('cat -- "$evidence"'))

    def test_no_local_execution_and_no_stage_reuse(self):
        with self.assertRaises(ValueError):
            from_hosted({})
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "GITHUB_ACTIONS": "true",
                "RUNNER_ENVIRONMENT": "github-hosted",
                "RUNNER_TEMP": tmp + "/runner",
                "GITHUB_RUN_ID": "12345",
                "GITHUB_RUN_ATTEMPT": "2",
            }
            Path(env["RUNNER_TEMP"]).mkdir()
            with self.assertRaises(ValueError):
                from_hosted({**env, "RUNNER_ENVIRONMENT": "self-hosted"})
            stage = from_hosted(env)
            self.assertEqual(stage.namespace, "generic_e2e_12345_2")
            stage.create()
            with self.assertRaises(FileExistsError):
                stage.create()
            other = from_hosted({**env, "GITHUB_RUN_ATTEMPT": "3"})
            self.assertNotEqual(stage.project, other.project)

    def test_connector_marks_exact_topics_no_server_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = Path(tmp).resolve() / "runner"
            runner.mkdir()
            with patch.dict(
                os.environ,
                {
                    "GITHUB_ACTIONS": "true",
                    "RUNNER_ENVIRONMENT": "github-hosted",
                    "RUNNER_TEMP": str(runner),
                    "GITHUB_RUN_ID": "12345",
                    "GITHUB_RUN_ATTEMPT": "1",
                },
                clear=True,
            ):
                initial = json.loads(connector_request(expanded=False))
                expanded = json.loads(connector_request(expanded=True))
        self.assertEqual(len(initial["transforms"].split(",")), 3)
        self.assertEqual(len(expanded["transforms"].split(",")), 5)
        self.assertIn(r"fresh\.segments", expanded["table.include.list"])
        self.assertIn(r"stage\ area\.計測点", expanded["table.include.list"])
        self.assertTrue(expanded["database.password"].startswith("${file:"))
        self.assertEqual(
            expanded["schema.history.internal.store.only.captured.tables.ddl"],
            "false",
        )
        for alias in expanded["predicates"].split(","):
            pattern = expanded[f"predicates.{alias}.pattern"]
            self.assertTrue(pattern.endswith("$"))
            self.assertRegex(
                expanded[f"transforms.{alias}.value.literal"],
                r"^capture-[0-9a-f]{64}$",
            )


if __name__ == "__main__":
    unittest.main()
