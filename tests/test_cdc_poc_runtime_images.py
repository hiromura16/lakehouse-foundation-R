"""Check strict PoC image-scope and exact digest evidence without Docker."""

import json
import os
import subprocess
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tests.integration.sqlserver import cdc_poc_runtime_images as poc


class RuntimeContractTest(unittest.TestCase):
    """Require finite image scope and fail on missing security data."""

    def setUp(self):
        """Provide exact synthetic config and manifest rows."""
        self.project = "generic-cdc-e2e-123-2"
        self.ident = "sha256:" + "a" * 64
        self.rows = {
            slot: {"reference": ref, "manifest": self.ident}
            for slot, ref in poc.EXTERNAL.items()
        }
        for slot in ("native", "kafka"):
            self.rows[slot] = {"reference": slot, "manifest": self.ident}
        self.config = {"services": {}}
        for service in poc.SCOPE:
            self.config["services"][service] = {
                "image": poc.expected_image(service, self.project, self.rows)
            }

    def test_registry_alias_changes_not_content_or_origin(self):
        """Canonical Hub spellings agree, unlike a different digest or host."""
        digest = self.ident
        canonical = poc.canonical
        self.assertEqual(
            canonical(f"postgres:tag@{digest}"),
            canonical(f"registry-1.docker.io/library/postgres@{digest}"),
        )
        self.assertNotEqual(
            canonical(f"quay.io/other/postgres:tag@{digest}"),
            canonical(f"postgres:tag@{digest}"),
        )
        with self.assertRaisesRegex(ValueError, "POC_RUNTIME_REF_DIGEST"):
            canonical("postgres:tag")

    def test_only_expected_closed_dependency_graph(self):
        """Missing expected service, new dependency and rebuild fail closed."""
        with patch.object(poc, "engine_image", return_value=self.ident):
            poc.check_compose(
                self.project, "diagnostics", self.rows, self.config
            )
            data = self.config["services"]["catalog"]
            data["depends_on"] = {"outside": {}}
            with self.assertRaisesRegex(
                ValueError, "POC_RUNTIME_UNAPPROVED_SERVICE"
            ):
                poc.check_compose(self.project, "base", self.rows, self.config)
            del data["depends_on"]
            data["pull_policy"] = "build"
            with self.assertRaisesRegex(
                ValueError, "POC_RUNTIME_UNAPPROVED_SERVICE"
            ):
                poc.check_compose(self.project, "base", self.rows, self.config)
            self.config["services"].pop("catalog")
            with self.assertRaisesRegex(
                ValueError, "POC_RUNTIME_SERVICE_MISSING"
            ):
                poc.check_compose(self.project, "base", self.rows, self.config)

    def test_same_service_different_content_not_accepted(self):
        """Do not let correct-looking names replace a distinct digest."""
        self.config["services"]["catalog"]["image"] = (
            "quay.io/lakekeeper/catalog@" + self.ident
        )
        with self.assertRaisesRegex(ValueError, "POC_RUNTIME_SERVICE_REF"):
            poc.check_compose(self.project, "base", self.rows, self.config)

    def test_scan_denies_critical_missing_os_and_missing_role_inventory(self):
        """An absent inventory or any Critical result never becomes zero."""
        counts = {
            severity: {"fix_available": 0, "no_fix_listed": 0}
            for severity in ("CRITICAL", "HIGH")
        }
        record = {
            "image_id": self.ident,
            "os_scanned": True,
            "os": "alpine",
            "counts": {"alpine": counts, "gobinary": counts},
        }
        raw = {
            "Metadata": {
                "ImageID": self.ident,
                "OS": {"Family": "alpine"},
                "ImageConfig": {"os": "linux", "architecture": "amd64"},
            },
            "Results": [
                {
                    "Type": "alpine",
                    "Class": "os-pkgs",
                    "Packages": [{"Name": "base"}],
                },
                {
                    "Type": "gobinary",
                    "Class": "lang-pkgs",
                    "Packages": [{"Name": "lang"}],
                },
            ],
        }
        poc.require_report("postgres", record, self.ident, raw)
        for bucket in counts["CRITICAL"]:
            counts["CRITICAL"][bucket] = 1
            with self.assertRaisesRegex(ValueError, "TRIVY_CRITICAL"):
                poc.require_report("postgres", record, self.ident, raw)
            counts["CRITICAL"][bucket] = 0
        for role in ("storage", "native", "trino", "pgadmin", "catalog"):
            if role == "storage":
                raw["Results"][1]["Packages"] = []
            with self.assertRaisesRegex(
                ValueError, "POC_RUNTIME_SCAN_COVERAGE"
            ):
                poc.require_report(role, record, self.ident, raw)
        record["os_scanned"] = False
        with self.assertRaisesRegex(ValueError, "POC_RUNTIME_SCAN_COVERAGE"):
            poc.require_report("postgres", record, self.ident, raw)

    def test_trino_484_poc_unknown_os_never_waives_findings(self):
        ident = poc.TRINO_484_POC_CONFIG
        remote = ("exact-immutable-leaf", ident, ["exact-diff"])
        counts = {
            name: {"fix_available": 0, "no_fix_listed": 0}
            for name in ("CRITICAL", "HIGH")
        }
        record = {
            "image_id": ident,
            "os_scanned": False,
            "os": "none",
            "counts": {"jar": counts, "gobinary": counts},
        }
        os_meta = {"Family": "none", "Name": ""}
        raw = {
            "Metadata": {
                "ImageID": ident,
                "OS": os_meta,
                "ImageConfig": {"os": "linux", "architecture": "amd64"},
            },
            "Results": [
                {
                    "Class": "lang-pkgs",
                    "Type": kind,
                    "Packages": [{"Name": "fixture"}],
                }
                for kind in ("jar", "gobinary")
            ],
        }

        def covered(proof=remote, mode="base"):
            return poc.trino_poc_os_gap(
                "trino", ident, proof, mode, record, raw
            )

        def validate():
            return poc.require_report(
                "trino",
                record,
                ident,
                raw,
                observe_language=True,
                trino_os_gap=covered(),
            )

        with patch.object(poc, "trino_poc_os_context", return_value=True):
            self.assertTrue(covered())
            self.assertFalse(covered(proof=None))
            self.assertFalse(covered(proof=(remote[0], self.ident, remote[2])))
            self.assertFalse(covered(mode="diagnostics"))
            self.assertEqual(validate(), (0, 0, "OBSERVED"))
            for malformed_os in (None, {}, {"Family": "unknown", "Name": ""}):
                raw["Metadata"]["OS"] = malformed_os
                self.assertFalse(covered())
                with self.assertRaisesRegex(ValueError, "SCAN_COVERAGE"):
                    validate()
            raw["Metadata"]["OS"] = os_meta
            counts["CRITICAL"]["no_fix_listed"] = 1
            with self.assertRaisesRegex(ValueError, "TRIVY_CRITICAL"):
                validate()
            counts["CRITICAL"]["no_fix_listed"] = 0
            raw["Results"][1]["Packages"] = []
            with self.assertRaisesRegex(ValueError, "SCAN_COVERAGE"):
                validate()
            raw["Results"][1]["Class"] = "os-pkgs"
            with self.assertRaisesRegex(ValueError, "SCAN_CLASS"):
                validate()
        with patch.object(poc, "trino_poc_os_context", return_value=False):
            self.assertFalse(covered())

    def test_pr94_keeps_pr90_compose_shortcut_disabled(self):
        env = {
            "GITHUB_EVENT_NAME": "pull_request",
            "CDC_POC_PR_NUMBER": "94",
            "GITHUB_REPOSITORY": "hiromura16/lakehouse-foundation-R",
            "CDC_POC_TRINO_OS_SCOPE": "true",
        }
        with patch.dict(os.environ, env, clear=True):
            self.assertTrue(poc.trino_poc_os_context())
            self.assertTrue(poc.pg_poc_exception_context())
            rows = dict.fromkeys(poc.expected_slots("base"))
            self.assertFalse(poc.pr90_compose_ownership_scope(rows))
            for key, value in (
                ("CDC_POC_PR_NUMBER", "95"),
                ("GITHUB_EVENT_NAME", "push"),
                ("GITHUB_REPOSITORY", "owner/fork"),
                ("CDC_POC_TRINO_OS_SCOPE", "false"),
            ):
                with patch.dict(os.environ, {key: value}):
                    self.assertFalse(poc.trino_poc_os_context())

    def test_trino_os_gap_receipt_keeps_leaf_and_config_distinct(self):
        leaf = self.ident
        config = poc.TRINO_484_POC_CONFIG
        self.assertNotEqual(leaf, config)
        rows = {
            slot: {**row}
            for slot, row in self.rows.items()
            if slot != "pgadmin"
        }
        rows["native"]["reference"] = poc.NATIVE_TAG
        sha = "c" * 40
        receipt = {
            "checkout": sha,
            "scope": "base",
            "images": rows,
            "trino_os": "NOT_ASSESSED",
            "trino_scan_config": config,
        }
        with (
            patch.object(poc, "private_receipt", return_value=receipt),
            patch.object(poc, "verified_kafka", return_value=rows["kafka"]),
            patch.object(poc, "engine_image", return_value=leaf),
            patch.object(poc, "trino_poc_os_context", return_value=True),
        ):
            self.assertEqual(poc.receipt(Path("."), sha), rows)
            rows["trino"]["manifest"] = config
            with self.assertRaisesRegex(ValueError, "RECEIPT_REF"):
                poc.receipt(Path("."), sha)
            rows["trino"]["manifest"] = leaf
            receipt["trino_scan_config"] = leaf
            with self.assertRaisesRegex(ValueError, "RECEIPT_SCOPE"):
                poc.receipt(Path("."), sha)

    def test_pr90_post_start_skips_only_engine_receipt_readback(self):
        leaf = self.ident
        sha = "c" * 40
        config = "sha256:" + "b" * 64
        with TemporaryDirectory() as root:
            archive = Path(root)
            rows = {
                slot: row.copy()
                for slot, row in self.rows.items()
                if slot != "pgadmin"
            }
            rows["native"]["reference"] = poc.NATIVE_TAG
            (archive / "kafka.json").write_text(
                json.dumps({"manifest": leaf, "config": config})
            )
            rows["kafka"]["reference"] = poc.images.local_tag(
                "kafka", "ci", config
            )
            derived = archive / "poc-derived-security.json"
            derived.write_text(
                json.dumps({"checkout": sha, "manifests": {"kafka": leaf}})
            )
            derived.chmod(0o600)
            document = archive / "poc-runtime.json"
            document.write_text(
                json.dumps(
                    {
                        "checkout": sha,
                        "scope": "base",
                        "images": rows,
                        "trino_os": "ASSESSED",
                    }
                )
            )
            document.chmod(0o600)
            with (
                patch.object(
                    poc, "pg_poc_exception_context", return_value=True
                ),
                patch.dict(
                    os.environ,
                    {
                        "CDC_POC_TRINO_OS_SCOPE": "true",
                        "CDC_POC_PR_NUMBER": "90",
                    },
                ),
                patch.object(poc, "engine_image", return_value=leaf) as engine,
            ):
                self.assertEqual(poc.receipt(archive, sha), rows)
                self.assertEqual(engine.call_count, len(rows))
                engine.reset_mock()
                self.assertEqual(
                    poc.receipt(archive, sha, post_start=True), rows
                )
                engine.assert_not_called()
                with patch.dict(
                    os.environ, {"CDC_POC_TRINO_OS_SCOPE": "false"}
                ):
                    self.assertEqual(
                        poc.receipt(archive, sha, post_start=True), rows
                    )
                self.assertEqual(engine.call_count, len(rows))
                derived.write_text(
                    json.dumps({"checkout": sha, "manifests": {}})
                )
                with self.assertRaisesRegex(ValueError, "DERIVED_RECEIPT"):
                    poc.receipt(archive, sha, post_start=True)

    def test_base_catalog_language_unknown_is_not_complete_coverage(self):
        """An OS-only scan may report unknown language only in Base PoC."""
        counts = {
            name: {"fix_available": 0, "no_fix_listed": 0}
            for name in ("CRITICAL", "HIGH")
        }
        record = {
            "image_id": self.ident,
            "os_scanned": True,
            "os": "debian",
            "counts": {"debian": counts},
        }
        os_result = {
            "Type": "debian",
            "Class": "os-pkgs",
            "Packages": [{"Name": "base"}],
        }
        raw = {
            "Metadata": {
                "ImageID": self.ident,
                "OS": {"Family": "debian"},
                "ImageConfig": {"os": "linux", "architecture": "amd64"},
            },
            "Results": [os_result],
        }

        def validate():
            return poc.require_report(
                "catalog", record, self.ident, raw, observe_language=True
            )

        self.assertEqual(validate(), (0, 0, "NOT_OBSERVED"))
        with self.assertRaisesRegex(ValueError, "SCAN_COVERAGE"):
            poc.require_report("catalog", record, self.ident, raw)
        lang_counts = {
            name: {"fix_available": 0, "no_fix_listed": 0}
            for name in ("CRITICAL", "HIGH")
        }
        lang = {
            "Type": "rustbinary",
            "Class": "lang-pkgs",
            "Packages": [{"Name": "crate"}],
        }
        raw["Results"].append(lang)
        record["counts"]["rustbinary"] = lang_counts
        self.assertEqual(validate(), (0, 0, "OBSERVED"))
        lang_counts["CRITICAL"]["no_fix_listed"] = 1
        with self.assertRaisesRegex(ValueError, "TRIVY_CRITICAL"):
            validate()
        lang_counts["CRITICAL"]["no_fix_listed"] = 0
        lang["Packages"] = [{"not_name": "malformed"}]
        with self.assertRaisesRegex(ValueError, "SCAN_PACKAGE_SHAPE"):
            validate()
        lang["Packages"] = []
        os_result["Packages"] = []
        with self.assertRaisesRegex(ValueError, "SCAN_COVERAGE"):
            validate()

    def test_external_pull_has_one_pinned_attempt_and_redacted_failures(self):
        """A failed pull must not inspect, retry, or expose its stderr."""
        reference = poc.EXTERNAL["trino"]
        failure_cases = (
            (b"opaque /local/private/path", "EXIT"),
            (b"write: no space left on device", "DISK"),
            (b"toomanyrequests: raw message", "RATE_LIMIT"),
            (b"MANIFEST UNKNOWN", "MANIFEST"),
            (b"dial: i/o timeout", "NETWORK_TIMEOUT"),
        )
        for raw, reason in failure_cases:
            with self.subTest(reason=reason):

                def fail(argv, **kwargs):
                    self.assertEqual(argv[-1], reference)
                    self.assertEqual(kwargs["timeout"], 240)
                    stderr = kwargs["stderr"]
                    stderr.write(raw)
                    raise subprocess.CalledProcessError(1, argv, stderr=raw)

                with (
                    patch.object(
                        poc.subprocess, "run", side_effect=fail
                    ) as pull,
                    patch.object(poc, "engine_image") as inspect,
                    self.assertRaisesRegex(
                        ValueError, f"^POC_RUNTIME_EXTERNAL_PULL_{reason}$"
                    ),
                ):
                    poc.external_runtime("trino", reference)
                pull.assert_called_once()
                inspect.assert_not_called()

        with (
            patch.object(
                poc.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(["docker"], 240),
            ),
            self.assertRaisesRegex(
                ValueError, "^POC_RUNTIME_EXTERNAL_PULL_TIMEOUT$"
            ),
        ):
            poc.external_runtime("trino", reference)

    def test_external_inspect_keeps_exact_policy_failures(self):
        """After a good immutable pull, distinguish command/schema errors."""
        reference = poc.EXTERNAL["postgres"]
        sentinels = (
            (subprocess.TimeoutExpired(["docker"], 90), "TIMEOUT"),
            (subprocess.CalledProcessError(1, ["docker"]), "EXIT"),
            (OSError("private executable path"), "EXEC"),
            (json.JSONDecodeError("invalid", "private content", 0), "SCHEMA"),
        )
        with patch.object(poc.subprocess, "run") as pull:
            for failure, code in sentinels:
                with (
                    patch.object(poc, "engine_image", side_effect=failure),
                    self.assertRaisesRegex(
                        ValueError, f"^POC_RUNTIME_EXTERNAL_INSPECT_{code}$"
                    ),
                ):
                    poc.external_runtime("postgres", reference)
            with (
                patch.object(
                    poc,
                    "engine_image",
                    side_effect=ValueError("POC_RUNTIME_ORIGIN_DIGEST"),
                ),
                self.assertRaisesRegex(
                    ValueError, "^POC_RUNTIME_ORIGIN_DIGEST$"
                ),
            ):
                poc.external_runtime("postgres", reference)
            with patch.object(poc, "engine_image", return_value=self.ident):
                self.assertEqual(
                    poc.external_runtime("postgres", reference), self.ident
                )
                self.assertEqual(pull.call_args.kwargs["timeout"], 90)

    def test_runtime_scan_diagnostics_never_reveal_raw_errors(self):
        """Classify private process/result failures without allowing them."""

        with TemporaryDirectory() as directory:
            path = Path(directory) / "scan.json"
            for failure, reason in (
                ("TimeoutExpired", "PROCESS_TIMEOUT"),
                ("CalledProcessError", "PROCESS_EXIT"),
                ("JSONDecodeError", "RESULT_JSON"),
                ("hidden secret", "RESULT_ERROR"),
            ):
                with self.subTest(failure=failure):
                    with self.assertRaisesRegex(
                        ValueError, f"^POC_RUNTIME_SCAN_{reason}$"
                    ):
                        poc.validate_scan_record(
                            "postgres",
                            self.ident,
                            {"error": failure},
                            path,
                            Mock(),
                        )
            with self.assertRaisesRegex(ValueError, "RECORD_MISSING"):
                poc.validate_scan_record(
                    "postgres", self.ident, {}, path, Mock()
                )
            path.write_text("{}")
            for failure, reason in (
                ("IMAGE_ID_CHANGED", "IMAGE_ID_CHANGED"),
                ("IMAGE_SCAN_SEVERITY_UNEXPECTED", "SEVERITY_UNEXPECTED"),
                ("hidden secret", "RESULT_ERROR"),
            ):
                with self.subTest(failure=failure):
                    with self.assertRaisesRegex(
                        ValueError, f"^POC_RUNTIME_SCAN_{reason}$"
                    ):
                        poc.validate_scan_record(
                            "postgres",
                            self.ident,
                            {"error": "ValueError"},
                            path,
                            Mock(side_effect=ValueError(failure)),
                        )
            with self.assertRaisesRegex(ValueError, "RECORD_MISMATCH"):
                poc.validate_scan_record(
                    "postgres",
                    self.ident,
                    {"error": "ValueError"},
                    path,
                    Mock(return_value={}),
                )

    def test_registry_scan_requires_exact_index_leaf_and_config(self):
        """A changed registry blob can never approve scanning."""
        from hashlib import sha256

        def blob(value):
            raw = json.dumps(value).encode()
            return raw, "sha256:" + sha256(raw).hexdigest()

        plat = {"os": "linux", "architecture": "amd64"}
        config, config_id = blob(
            {
                **plat,
                "rootfs": {"type": "layers", "diff_ids": [self.ident]},
            }
        )
        leaf, leaf_id = blob(
            {
                "schemaVersion": 2,
                "mediaType": poc.images.OCI_MANIFEST,
                "config": {"digest": config_id, "size": len(config)},
                "layers": [{}],
            }
        )
        index, index_id = blob(
            {
                "schemaVersion": 2,
                "mediaType": poc.images.OCI_INDEX,
                "manifests": [
                    {
                        "digest": leaf_id,
                        "size": len(leaf),
                        "platform": plat,
                        "mediaType": poc.images.OCI_MANIFEST,
                    }
                ],
            }
        )
        ref = f"quay.io/lakekeeper/catalog:v0.15.1@{index_id}"
        blobs = {index_id: index, leaf_id: leaf, config_id: config}

        def fetch(url, token):
            self.assertIsNone(token)
            self.assertTrue(url.startswith("https://quay.io/v2/"))
            return blobs[url.rsplit("/", 1)[-1]]

        with patch.dict(poc.EXTERNAL, catalog=ref):
            self.assertEqual(
                poc.registry_scan_inputs(ref, leaf_id, fetch),
                (
                    f"quay.io/lakekeeper/catalog@{leaf_id}",
                    config_id,
                    [self.ident],
                ),
            )
            with self.assertRaisesRegex(ValueError, "REGISTRY_LEAF"):
                poc.registry_scan_inputs(ref, self.ident, fetch)
            for ident, data in tuple(blobs.items()):
                with self.subTest(ident=ident):
                    blobs[ident] = data + b" "
                    with self.assertRaisesRegex(ValueError, "DIGEST_MISMATCH"):
                        poc.registry_scan_inputs(ref, leaf_id, fetch)
                    blobs[ident] = data

    def test_registry_scanner_routes_only_external_immutable_leaf(self):
        """DB setup and native scan remain unchanged."""
        invoke = Mock()
        ref = f"docker.io/library/postgres@{self.ident}"
        dispatch = poc.route_scan(invoke, {self.ident: ref})
        dispatch("image", "--download-db-only")
        invoke.assert_called_once_with("image", "--download-db-only")
        invoke.reset_mock()
        dispatch("image", "--image-src", "docker", "--quiet", self.ident)
        invoke.assert_called_once_with(
            "image",
            "--image-src",
            "remote",
            "--quiet",
            "--platform",
            "linux/amd64",
            ref,
        )
        invoke.reset_mock()
        dispatch("image", "--image-src", "docker", "unchanged-native")
        invoke.assert_called_once_with(
            "image", "--image-src", "docker", "unchanged-native"
        )

    def test_remote_report_requires_exact_origin_and_ordered_diffs(self):
        """Report source and image-diff metadata must bind to engine bytes."""
        repo = f"docker.io/library/postgres@{self.ident}"
        config = "sha256:" + "b" * 64
        layers = ["sha256:" + "c" * 64, "sha256:" + "d" * 64]
        proof = (repo, config, layers)
        metadata = {
            "RepoDigests": [f"postgres@{self.ident}"],
            "DiffIDs": layers,
            "ImageConfig": {
                "rootfs": {"type": "layers", "diff_ids": layers},
            },
        }
        with TemporaryDirectory() as directory:
            path = Path(directory) / "scan.json"
            path.write_text(json.dumps({"Metadata": metadata}))
            with patch.object(poc, "require_report") as validated:
                poc.validate_scan_record(
                    "postgres",
                    config,
                    {},
                    path,
                    Mock(return_value={}),
                    remote=proof,
                )
                validated.assert_called_once()
            cases = (
                ("RepoDigests", None, "IDENTITY"),
                ("RepoDigests", [repo, repo], "IDENTITY"),
                (
                    "RepoDigests",
                    [repo.replace("docker.io", "quay.io")],
                    "IDENTITY",
                ),
                ("DiffIDs", layers[::-1], "LAYERS"),
                (
                    "ImageConfig",
                    {
                        "rootfs": {"type": "layers", "diff_ids": [config]},
                    },
                    "LAYERS",
                ),
            )
            for key, value, reason in cases:
                with self.subTest(key=key, reason=reason):
                    path.write_text(
                        json.dumps({"Metadata": {**metadata, key: value}})
                    )
                    with self.assertRaisesRegex(
                        ValueError, f"POC_RUNTIME_SCAN_REMOTE_{reason}"
                    ):
                        poc.validate_scan_record(
                            "postgres",
                            config,
                            {},
                            path,
                            Mock(return_value={}),
                            remote=proof,
                        )

    def test_exception_context_only_approved_poc_prs(self):
        """A main push, fork or other PR cannot use the owner exception."""
        env = {
            "GITHUB_EVENT_NAME": "pull_request",
            "CDC_POC_PR_NUMBER": "90",
            "GITHUB_REPOSITORY": "hiromura16/lakehouse-foundation-R",
        }
        for pr in ("90", "94"):
            with patch.dict(
                os.environ, {**env, "CDC_POC_PR_NUMBER": pr}, clear=True
            ):
                self.assertTrue(poc.pg_poc_exception_context())
        for key, value in (
            ("GITHUB_EVENT_NAME", "push"),
            ("GITHUB_EVENT_NAME", "pull_request_target"),
            ("CDC_POC_PR_NUMBER", "91"),
            ("CDC_POC_PR_NUMBER", ""),
            ("GITHUB_REPOSITORY", "another/lakehouse-foundation-R"),
        ):
            with patch.dict(os.environ, {**env, key: value}, clear=True):
                self.assertFalse(poc.pg_poc_exception_context())

    @patch.object(poc, "pg_poc_exception_context", return_value=True)
    def test_narrow_poc_exception_proof_and_expiry(self, _context):
        """Existing runtime equivalence is necessary but not sufficient."""
        now = datetime(2026, 12, 9, tzinfo=UTC)
        config = poc.PG_EXCEPTION_CONFIG
        proof = (poc.PG_EXCEPTION_LEAF, config, [self.ident])
        self.assertTrue(
            poc.pg_poc_exception("postgres", config, proof, "base", now)
        )
        for slot, image, remote, mode, clock in (
            ("catalog", config, proof, "base", now),
            ("postgres", self.ident, proof, "base", now),
            ("postgres", config, None, "base", now),
            ("postgres", config, ("no", config, []), "base", now),
            ("postgres", config, proof, "diagnostics", now),
            ("postgres", config, proof, "base", poc.PG_EXCEPTION_EXPIRES),
        ):
            self.assertFalse(
                poc.pg_poc_exception(slot, image, remote, mode, clock)
            )
        with patch.dict(poc.EXTERNAL, postgres="replacement pinned image"):
            self.assertFalse(
                poc.pg_poc_exception("postgres", config, proof, "base", now)
            )

    def test_exception_only_one_exact_critical_and_keeps_measured_count(self):
        """Do not allow a second CVE, match in another binary, or drift."""
        now = datetime(2026, 12, 9, tzinfo=UTC)
        finding = {
            "Severity": "CRITICAL",
            "VulnerabilityID": poc.PG_EXCEPTION_CVE,
            "PkgName": "stdlib",
            "InstalledVersion": "v1.24.6",
            "FixedVersion": "1.24.13, 1.25.7, 1.26.0-rc.3",
            "SeveritySource": "nvd",
        }
        result = {
            "Target": "usr/local/bin/gosu",
            "Class": "lang-pkgs",
            "Type": "gobinary",
            "Vulnerabilities": [finding],
        }
        counts = {
            "gobinary": {
                "CRITICAL": {"fix_available": 1, "no_fix_listed": 0},
                "HIGH": {"fix_available": 3, "no_fix_listed": 0},
            },
        }
        types = {"gobinary"}
        with patch.object(poc, "kev_allows", return_value=True):
            self.assertEqual(
                poc.enforce_runtime_counts(
                    {"Results": [result]}, counts, types, True, now
                ),
                (1, 1),
            )
            critical = counts["gobinary"]["CRITICAL"]
            self.assertEqual(critical["fix_available"], 1)
            denials = [
                [result, result],
                [{**result, "Target": "bin/unrelated"}],
                [{**result, "Class": "os-pkgs"}],
                [{**result, "Type": "alpine"}],
            ]
            for key, value in finding.items():
                if key != "Severity":
                    denials.append(
                        [
                            {
                                **result,
                                "Vulnerabilities": [
                                    {**finding, key: value + "X"}
                                ],
                            }
                        ]
                    )
            for rows in denials:
                with self.assertRaisesRegex(ValueError, "TRIVY_CRITICAL"):
                    poc.enforce_runtime_counts(
                        {"Results": rows}, counts, types, True, now
                    )
            with self.assertRaisesRegex(ValueError, "TRIVY_CRITICAL"):
                poc.enforce_runtime_counts(
                    {"Results": [result]}, counts, types, False, now
                )
            counts["gobinary"]["CRITICAL"]["fix_available"] = 2
            with self.assertRaisesRegex(ValueError, "EXCEPTION_COUNT"):
                poc.enforce_runtime_counts(
                    {"Results": [result]}, counts, types, True, now
                )
            counts["gobinary"]["CRITICAL"]["fix_available"] = 1
        with patch.object(poc, "kev_allows", return_value=False):
            with self.assertRaisesRegex(ValueError, "EXCEPTION_KEV_BLOCKED"):
                poc.enforce_runtime_counts(
                    {"Results": [result]}, counts, types, True, now
                )

    def test_kev_catalog_missing_or_matching_fails_closed(self):
        """CISA listing, stale/missing data, and duplicate IDs all block."""
        now = datetime(2026, 12, 9, tzinfo=UTC)
        entries = [{"cveID": f"CVE-2024-{n}"} for n in range(1000, 2815)]
        catalog = {
            "dateReleased": "2026-12-08T12:00:00Z",
            "count": len(entries),
            "vulnerabilities": entries,
        }

        def valid(data):
            def fetch(url):
                self.assertEqual(url, poc.CISA_KEV)
                return json.dumps(data).encode()

            return poc.kev_allows(now, fetch)

        self.assertTrue(valid(catalog))
        for change in (
            {"dateReleased": "2026-12-01T12:00:00Z"},
            {"count": 1},
            {"vulnerabilities": entries[:-1] + [entries[0]]},
            {
                "vulnerabilities": [
                    *entries[:-1],
                    {"cveID": poc.PG_EXCEPTION_CVE},
                ]
            },
            {"vulnerabilities": None},
        ):
            self.assertFalse(valid({**catalog, **change}))

    def test_container_verifies_platform_manifest_not_generic_image_id(self):
        """Docker inspect type: prefer actual selected platform descriptor."""
        args = self.project, "catalog", "f" * 20, self.rows
        index_or_config = "sha256:" + "b" * 64

        def inspect(*argv):
            self.assertIn("--type", argv)
            self.assertIn("container", argv)
            fmt = argv[argv.index("--format") + 1]
            if fmt.splitlines()[0] == "{{json .Image}}":
                image = index_or_config
            else:
                self.assertEqual(
                    fmt.splitlines()[0],
                    "{{json .ImageManifestDescriptor}}",
                )
                image = {
                    "digest": self.ident,
                    "mediaType": poc.images.OCI_MANIFEST,
                    "platform": {"os": "linux", "architecture": "amd64"},
                }
            values = (image, self.project, "catalog")
            return "\n".join(map(json.dumps, values)).encode()

        with patch.object(poc, "run", side_effect=inspect):
            poc.verify_container(*args)

    def test_container_rejects_wrong_manifest_or_compose_labels(self):
        """Reject config, indexes, and unscoped containers."""
        valid = {"digest": self.ident, "mediaType": poc.images.DOCKER_MANIFEST}
        for owner, role, descriptor in (
            (self.project + "0", "catalog", valid),
            (self.project, "catalog-migrate", valid),
            (self.project, "catalog", None),
            (self.project, "catalog", self.ident),
            (self.project, "catalog", {**valid, "digest": None}),
            (
                self.project,
                "catalog",
                {**valid, "mediaType": poc.images.OCI_INDEX},
            ),
            (
                self.project,
                "catalog",
                {**valid, "digest": "sha256:" + "b" * 64},
            ),
        ):
            raw = "\n".join(map(json.dumps, (descriptor, owner, role)))
            with (
                patch.object(poc, "run", return_value=raw.encode()),
                self.assertRaisesRegex(
                    ValueError, "POC_RUNTIME_CONTAINER_IMAGE"
                ),
            ):
                poc.verify_container(
                    self.project, "catalog", "f" * 20, self.rows
                )

    def test_pr90_checks_exact_labels_without_inspecting_image_fields(self):
        rows = {
            slot: row for slot, row in self.rows.items() if slot != "pgadmin"
        }
        args = self.project, "catalog", "f" * 20, rows
        env = {
            "GITHUB_EVENT_NAME": "pull_request",
            "CDC_POC_PR_NUMBER": "90",
            "GITHUB_REPOSITORY": "hiromura16/lakehouse-foundation-R",
            "CDC_POC_TRINO_OS_SCOPE": "true",
        }
        with patch.dict(os.environ, env, clear=True):
            self.assertTrue(poc.pr90_compose_ownership_scope(rows))
            self.assertFalse(poc.pr90_compose_ownership_scope(self.rows))
            for key, value in (
                ("CDC_POC_TRINO_OS_SCOPE", "false"),
                ("CDC_POC_PR_NUMBER", "91"),
                ("GITHUB_EVENT_NAME", "push"),
            ):
                with patch.dict(os.environ, {key: value}):
                    self.assertFalse(poc.pr90_compose_ownership_scope(rows))
            for owner, role, allowed in (
                (self.project, "catalog", True),
                ("wrong-owner", "catalog", False),
                (self.project, "catalog-migrate", False),
                (None, "catalog", False),
            ):
                raw = "\n".join(map(json.dumps, (owner, role)))
                with patch.object(
                    poc, "run", return_value=raw.encode()
                ) as call:
                    if allowed:
                        poc.verify_container(*args)
                    else:
                        with self.assertRaisesRegex(
                            ValueError, "POC_RUNTIME_CONTAINER_IMAGE"
                        ):
                            poc.verify_container(*args)
                    command = call.call_args.args
                    fields = command[
                        command.index("--format") + 1
                    ].splitlines()
                    self.assertEqual(len(fields), 2)
                    self.assertTrue(
                        all(".Config.Labels" in field for field in fields)
                    )

    def test_derived_security_receipt_requires_exact_checkout_and_ids(self):
        """No missing/different/unchecked Kafka evidence allowed."""
        sha = "f" * 40
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            proof = directory / "poc-derived-security.json"
            evidence = {
                "checkout": sha,
                "manifests": {"kafka": self.ident},
            }

            def resolve(_archive, *, inspect_engine):
                self.assertTrue(inspect_engine)
                return self.rows["kafka"]

            with patch.object(poc, "derived_kafka", side_effect=resolve):
                with self.assertRaises(OSError):
                    poc.verified_kafka(directory, sha)
                proof.write_text(json.dumps(evidence))
                proof.chmod(0o600)
                self.assertEqual(
                    poc.verified_kafka(directory, sha),
                    self.rows["kafka"],
                )
                with self.assertRaisesRegex(
                    ValueError, "POC_RUNTIME_DERIVED_RECEIPT"
                ):
                    poc.verified_kafka(directory, "e" * 40)
                evidence["manifests"]["kafka"] = "sha256:" + "b" * 64
                proof.write_text(json.dumps(evidence))
                with self.assertRaisesRegex(
                    ValueError, "POC_RUNTIME_DERIVED_RECEIPT"
                ):
                    poc.verified_kafka(directory, sha)

    def test_no_hosted_environment_fails_before_docker(self):
        """The entry check cannot target a shared Docker environment."""
        with (
            patch.dict(poc.os.environ, {}, clear=True),
            patch.object(poc, "run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "POC_RUNTIME_HOSTED_ONLY"):
                poc.hosted()
            run.assert_not_called()

    def test_native_build_inputs_are_pinned(self):
        """No mutable or additional Dockerfile image crosses the scope."""
        source = (poc.gate.ROOT / "native/Dockerfile").read_text()
        poc.check_native_inputs(source)
        for variant in (
            source.replace(poc.NATIVE_PYTHON, "python:latest"),
            source.replace(poc.NATIVE_BUILD_UV, "uv:latest"),
            source + "\nCOPY --from=unrelated:latest /x /x\n",
        ):
            with self.assertRaisesRegex(
                ValueError, "POC_RUNTIME_NATIVE_INPUTS"
            ):
                poc.check_native_inputs(variant)

    def test_publisher_status_is_exact_and_not_a_universal_pass(self):
        """Neither a different pin nor attachment is confirmed evidence."""
        expected_source, expected_id, _ = poc.PUBLISHER_EVIDENCE["storage"]
        storage = self.rows["storage"]
        storage["manifest"] = expected_id
        self.assertTrue(storage["reference"].endswith("@" + expected_source))
        self.assertEqual(
            poc.publisher_evidence("storage", storage), "PRIOR_VERIFIED_EXACT"
        )
        storage["manifest"] = self.ident
        self.assertEqual(
            poc.publisher_evidence("storage", storage), "NOT_VERIFIED"
        )
        storage["manifest"] = expected_id
        storage["reference"] = storage["reference"].split("@")[0] + (
            "@" + self.ident
        )
        self.assertEqual(
            poc.publisher_evidence("storage", storage), "NOT_VERIFIED"
        )
        sqlserver = self.rows["sqlserver"]
        sqlserver["manifest"] = poc.PUBLISHER_EVIDENCE["sqlserver"][1]
        self.assertEqual(
            poc.publisher_evidence("sqlserver", sqlserver),
            "ATTACHMENT_NOT_VERIFIED",
        )
        self.assertEqual(
            poc.publisher_evidence("trino", self.rows["trino"]), "NOT_VERIFIED"
        )
        for slot in ("native", "kafka"):
            self.assertEqual(
                poc.publisher_evidence(slot, self.rows[slot]), "DERIVED_LOCAL"
            )

    def test_optional_diagnostics_requires_scanned_pgadmin(self):
        """Core scan does not contain pgAdmin; diagnostics never borrow it."""
        base = poc.expected_slots("base")
        self.assertEqual(len(base), 7)
        self.assertNotIn("pgadmin", base)
        self.assertEqual(poc.expected_slots("diagnostics"), base | {"pgadmin"})
        with self.assertRaisesRegex(ValueError, "POC_RUNTIME_RECEIPT_SCOPE"):
            poc.expected_slots("other")
        self.rows.pop("pgadmin")
        with patch.object(poc, "engine_image", return_value=self.ident):
            poc.check_compose(self.project, "base", self.rows, self.config)
            with self.assertRaisesRegex(
                ValueError, "POC_RUNTIME_DIAGNOSTIC_SCOPE"
            ):
                poc.check_compose(
                    self.project, "diagnostics", self.rows, self.config
                )
