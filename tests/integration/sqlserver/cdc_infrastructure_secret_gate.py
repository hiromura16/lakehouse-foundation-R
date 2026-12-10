"""CI合成パスワードを実際の観測範囲だけで照合する。"""

import json
import re
from hashlib import sha256

FIELDS = (
    "stdout_match",
    "stderr_match",
    "connect_log_match",
    "container_log_match",
    "rest_response_match",
    "rest_request_match",
    "process_argument_match",
    "subprocess_argument_match",
    "environment_match",
    "container_config_environment_match",
    "generated_artifact_match",
    "test_log_match",
)
COMPONENTS = {
    "fixture_subprocess",
    "connect",
    "broker",
    "sql_fixture",
    "fixture",
}
PHASES = ("initialization", "registered", "restored")
CONNECT_LOG_CHECKPOINTS = {
    "before_register",
    "before_connect_restart",
    "after_connect_restart",
    "before_cold_down",
    "before_failed_worker_removal",
    "after_archive_start",
    "before_final_down",
}
SMOKE_CONNECT_LOG_CHECKPOINTS = {
    "before_register",
    "before_connect_restart",
    "after_connect_restart",
    "before_final_down",
}
INITIALIZATION_FIELDS = {
    "stdout_match",
    "stderr_match",
    "subprocess_argument_match",
    "environment_match",
    "test_log_match",
}


class SyntheticSecretFound(ValueError):
    """表示可能な固定値のみを返す。"""


class SecretAudit:
    """一致内容は一切保存せず、観測件数と固定ラベルのみを保持する。"""

    def __init__(self, reader, writer, trust):
        """本番値や短い合成値を受け付けず、試験用の生成形式に限定する。"""
        if not (
            all(
                re.fullmatch(r"Aa9![a-f0-9]{48}", value)
                for value in (reader, writer)
            )
            and reader != writer
            and (trust is None or re.fullmatch(r"[a-f0-9]{48}", trust))
        ):
            raise SyntheticSecretFound("SYNTHETIC_MARKERS_INVALID")
        self.markers = tuple(
            value.encode("ascii") for value in (reader, writer, trust) if value
        )
        self.observed = dict.fromkeys(FIELDS, 0)
        self.by_phase = {phase: dict.fromkeys(FIELDS, 0) for phase in PHASES}
        self.connect_logs = {}
        self.rest_methods = {
            verb: {"request": 0, "response": 0} for verb in ("GET", "POST")
        }
        self.matches = dict.fromkeys(FIELDS)
        self.phase = "initialization"
        self.source = ("fixture", self.phase)

    def inspect(self, field, content, component):
        """値の全体をバイト単位で検査し、値や行をエラーへ含めない。"""
        if field not in FIELDS or component not in COMPONENTS:
            raise SyntheticSecretFound("SYNTHETIC_SURFACE_INVALID")
        if not isinstance(content, bytes):
            content = str(content).encode("utf-8", errors="replace")
        if self.phase not in PHASES:
            raise SyntheticSecretFound("SYNTHETIC_PHASE_INVALID")
        self.observed[field] += 1
        self.by_phase[self.phase][field] += 1
        if self.matches[field] is None:
            self.matches[field] = False
        if any(marker in content for marker in self.markers):
            self.matches[field] = True
            self.source = component, self.phase
            raise SyntheticSecretFound("SYNTHETIC_PRIVATE_VALUE_FOUND")

    def connect_logs_seen(self, checkpoint, status):
        """所有コンテナのログを取得した固定段階と状態だけ保持する。"""
        if checkpoint not in CONNECT_LOG_CHECKPOINTS or status not in {
            "running",
            "exited",
        }:
            raise SyntheticSecretFound("SYNTHETIC_LOG_CHECKPOINT_INVALID")
        self.connect_logs[checkpoint] = status

    def merge_contract_receipt(self, receipt, fields):
        """子は観測件数、固定の種類と真偽以外を返してはならない。"""

        def valid_count(value):
            return type(value) is int and 0 <= value <= 5000

        if (
            type(receipt) is not dict
            or receipt.keys() != {"observed", "matches", "methods"}
            or not all(type(value) is dict for value in receipt.values())
            or set(receipt["observed"]) != set(fields)
            or set(receipt["matches"]) != set(fields)
            or receipt["methods"].keys() != self.rest_methods.keys()
        ):
            raise SyntheticSecretFound("SYNTHETIC_REST_INVALID_RECEIPT")
        for field in fields:
            count = receipt["observed"][field]
            match = receipt["matches"][field]
            if not (
                valid_count(count)
                and (type(match) is bool if count else match is None)
            ):
                raise SyntheticSecretFound("SYNTHETIC_REST_INVALID_RECEIPT")
            if count:
                self.observed[field] += count
                self.by_phase[self.phase][field] += count
                if self.matches[field] is None or match is True:
                    self.matches[field] = match
            if match is True:
                self.source = "connect", self.phase
                raise SyntheticSecretFound("SYNTHETIC_PRIVATE_VALUE_FOUND")
        for verb, observations in receipt["methods"].items():
            if (
                type(observations) is not dict
                or observations.keys() != self.rest_methods[verb].keys()
                or not all(valid_count(n) for n in observations.values())
                or observations["response"] > observations["request"]
            ):
                raise SyntheticSecretFound("SYNTHETIC_REST_INVALID_RECEIPT")
            for part, count in observations.items():
                self.rest_methods[verb][part] += count

    def completeness(self, *, smoke=False):
        """受入範囲に必要なREST、ログ、観測面を照合する。"""
        if not all(
            all(sides.values()) for sides in self.rest_methods.values()
        ):
            raise SyntheticSecretFound(
                "SYNTHETIC_REST_REQUEST_OR_RESPONSE_MISSING"
            )
        checkpoints = (
            SMOKE_CONNECT_LOG_CHECKPOINTS if smoke else CONNECT_LOG_CHECKPOINTS
        )
        if self.connect_logs.keys() != checkpoints:
            raise SyntheticSecretFound("SYNTHETIC_LOG_CHECKPOINT_MISSING")
        if smoke:
            if any(self.matches.values()):
                raise SyntheticSecretFound("SYNTHETIC_PRIVATE_VALUE_FOUND")
            return
        for phase, counters in self.by_phase.items():
            fields = (
                INITIALIZATION_FIELDS if phase == "initialization" else FIELDS
            )
            if not all(counters[name] for name in fields):
                raise SyntheticSecretFound("SYNTHETIC_SURFACE_NOT_OBSERVED")

    def fingerprints(self):
        """成功した合成照合だけ、終了済みジョブの検証用情報を返す。"""
        self.completeness()
        if any(self.matches.values()):
            raise SyntheticSecretFound("SYNTHETIC_PRIVATE_VALUE_FOUND")
        shapes = ("sql_prefix_lower_hex_48",) * 2 + ("lower_hex_48",)
        return json.dumps(
            {
                "schema": 1,
                "algorithm": "sha256",
                "markers": [
                    {
                        "length_bytes": len(marker),
                        "shape": shape,
                        "sha256": sha256(marker).hexdigest(),
                    }
                    for shape, marker in zip(shapes, self.markers)
                ],
                "archive_scanned": False,
            },
            sort_keys=True,
        )

    def receipt(self):
        """固定名・真偽・件数だけを返す。全GitHubログの監査とは異なる。"""
        source, phase = self.source
        if not any(self.matches.values()):
            source, phase = "fixture", self.phase
        if phase not in PHASES:
            raise SyntheticSecretFound("SYNTHETIC_PHASE_INVALID")
        return json.dumps(
            {
                "source_component": source,
                "source_phase": phase,
                **self.matches,
                "observed": self.observed,
                "observed_by_phase": self.by_phase,
                "connect_logs_by_checkpoint": self.connect_logs,
                "actual_connector_http": self.rest_methods,
                "live_java_process_environment_scanned": False,
                "private_fixture_inputs_scanned": False,
                "sql_admin_bootstrap_credential_is_a_marker": False,
                "broker_and_sql_logs_registered_and_restored_only": True,
                "github_complete_logs_scanned": False,
            },
            sort_keys=True,
        )


class GuardedText:
    """CIに転送する前に、分割された書き込みも行単位で照合する。"""

    def __init__(self, stream, audit, channel):
        self.stream = stream
        self.audit = audit
        self.channel = channel
        self.pending = ""

    def write(self, text):
        """診断行が分割されても、一部を先に流さない。"""
        self.pending += text
        if len(self.pending) > 65536:
            self.pending = ""
            raise SyntheticSecretFound("SYNTHETIC_TEST_LOG_TOO_LARGE")
        pos = self.pending.rfind("\n")
        if pos >= 0:
            end = pos + 1
            line, self.pending = self.pending[:end], self.pending[end:]
            self.audit.inspect(self.channel, line, "fixture")
            self.audit.inspect("test_log_match", line, "fixture")
            self.stream.write(line)
        return len(text)

    def flush(self):
        """print(flush=True)でも始めの断片をそのまま公開しない。"""
        self.stream.flush()
