"""一回限りの隔離検証の公開CI境界を、実行せず検査する。"""

import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/validate.yml"
MODULE = "tests.integration.sqlserver.validate_pg_trino_once"
BRANCH = "refs/heads/codex/poc-image-proof"


class ProofDispatchTest(unittest.TestCase):
    """手動入力・専用実行機・結果の非公開境界を固定する。"""

    def setUp(self):
        self.workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
        self.job = self.workflow["jobs"]["pg-trino-proof"]
        self.step = self.job["steps"][-1]

    def test_initial_owner_dispatch_is_explicit_and_bounded(self):
        events = self.workflow["on"]
        proof = events["workflow_dispatch"]["inputs"]["pg-trino-proof"]
        self.assertEqual(proof["type"], "boolean")
        self.assertEqual(proof["default"], "false")
        self.assertEqual(
            set(events), {"pull_request", "push", "workflow_dispatch"}
        )
        guard = self.job["if"]
        for term in (
            "github.event_name == 'workflow_dispatch'",
            "github.repository == 'hiromura16/lakehouse-foundation-R'",
            f"github.ref == '{BRANCH}'",
            "github.actor == 'hiromura16'",
            "github.triggering_actor == 'hiromura16'",
            "github.run_attempt == '1'",
            "inputs.pg-trino-proof == true",
            "inputs.cdc == false",
        ):
            self.assertIn(term, guard)
        self.assertNotIn("||", guard)
        self.assertEqual(self.job["needs"], "source")
        self.assertEqual(self.job["runs-on"], "ubuntu-26.04")
        self.assertEqual(self.job["timeout-minutes"], "45")
        self.assertEqual(self.step["timeout-minutes"], "40")
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        for key in ("environment", "secrets", "permissions", "strategy"):
            self.assertNotIn(key, self.job)
        self.assertEqual(
            self.job["steps"][0]["with"],
            {
                "ref": "${{ github.sha }}",
                "persist-credentials": "false",
            },
        )
        self.assertEqual(self.step["run"].count(f"-m {MODULE}"), 1)
        self.assertNotIn("artifact", repr(self.job))

    def exercise(self, **settings):
        """固定メッセージを返す偽モジュールを使い、実ツールを起動しない。"""
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            test_bin = root / "bin"
            test_bin.mkdir()
            for name, script in {
                "uname": "printf '%s\\n' x86_64",
                "python3": textwrap.dedent("""\
                    [[ "$#" -eq 3 && "$1" == "-B" && "$2" == "-m" ]]
                    [[ "${3##*.}" == validate_pg_trino_once ]]
                    [[ -z "${PRIVATE_SENTINEL+x}" ]]
                    echo invoked >> "$RUNNER_TEMP/attempts"
                    echo 'UNSAFE_SENTINEL'
                    echo 'PROOF_POSTGRES=SCANNED_STARTED_RESTARTED'
                    if [[ -e "$RUNNER_TEMP/no-trino" ]]; then
                      echo 'PROOF_RESULT=PASS'
                      exit 0
                    fi
                    echo 'PROOF_TRINO=HUMMINGBIRD_RPM_SCANNED'
                    echo 'PROOF_RESULT=PASS'
                    [[ ! -e "$RUNNER_TEMP/failed-process" ]]
                """),
            }.items():
                executable = test_bin / name
                executable.write_text(f"#!/bin/bash\nset -eu\n{script}\n")
                executable.chmod(0o700)
            env = {
                "PATH": f"{test_bin}:/usr/bin:/bin",
                "RUNNER_TEMP": dirname,
                "GITHUB_ACTIONS": "true",
                "RUNNER_ENVIRONMENT": "github-hosted",
                "RUNNER_OS": "Linux",
                "RUNNER_ARCH": "X64",
                "GITHUB_REPOSITORY": "hiromura16/lakehouse-foundation-R",
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "GITHUB_RUN_ATTEMPT": "1",
                "GITHUB_REF": BRANCH,
                "GITHUB_SHA": "a" * 40,
                "PRIVATE_SENTINEL": "discard",
            }
            markers = settings.pop("markers", ())
            for marker in markers:
                (root / marker).touch()
            env.update(settings)
            with patch.dict(os.environ, env, clear=True):
                result = subprocess.run(
                    ["/bin/bash", "-c", self.step["run"]],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
            attempts = root / "attempts"
            count = (
                len(attempts.read_text().splitlines())
                if attempts.exists()
                else 0
            )
            self.assertEqual(list(root.glob("pg-trino-proof.*")), [])
            self.assertNotIn("UNSAFE_SENTINEL", result.stdout + result.stderr)
            return result.returncode, count

    def test_wrong_environment_never_invokes_the_script(self):
        for settings in (
            {"GITHUB_REF": "refs/heads/main"},
            {"GITHUB_EVENT_NAME": "pull_request"},
            {"GITHUB_RUN_ATTEMPT": "2"},
            {"RUNNER_OS": "Windows"},
            {"RUNNER_ARCH": "ARM64"},
            {"RUNNER_ENVIRONMENT": "self-hosted"},
            {"DOCKER_HOST": ""},
            {"DOCKER_CONTEXT": ""},
        ):
            with self.subTest(settings=settings):
                status, count = self.exercise(**settings)
                self.assertNotEqual(status, 0)
                self.assertEqual(count, 0)

    def test_failure_not_masked_by_pass_marker(self):
        for marker in ("no-trino", "failed-process"):
            with self.subTest(marker=marker):
                status, count = self.exercise(markers=(marker,))
                self.assertNotEqual(status, 0)
                self.assertEqual(count, 1)
        self.assertEqual(self.exercise(), (0, 1))
