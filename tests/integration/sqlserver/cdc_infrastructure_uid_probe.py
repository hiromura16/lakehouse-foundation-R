"""GitHub-hosted合成brokerだけで、非所有UIDからplan/topicsを確認する。"""

import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from cdc_infrastructure import ENV_PREFIX, hosted_fixture  # noqa: E402

SYNTHETIC = b"synthetic-unreadable-probe\n"
SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
PROBE_FILES = (
    "scripts/cdc_infrastructure.py",
    "scripts/cdc_config_layout.py",
    "scripts/cdc_config_placement.py",
    "scripts/cdc_namespace_config.py",
    "scripts/cdc_operator_config.py",
    "scripts/cdc_infrastructure_images.py",
    "scripts/cdc_infrastructure_local.py",
    "scripts/cdc_infrastructure_records.py",
    "scripts/cdc_table_config.py",
    "scripts/cdc_topic_layout.py",
    "compose.cdc.infrastructure.yaml",
    "compose.cdc.infrastructure.verified-tls.yaml",
    "infra/cdc-infrastructure/config/examples/cdc-namespace-example.json",
    "infra/cdc-infrastructure/config/examples/cdc-namespace-existing.json",
    "infra/cdc-infrastructure/private-sql-check.sh",
)
FIXED_FAILURES = frozenset(
    {
        "UID_PROBE_SCOPE",
        "UID_PROBE_SOCKET",
        "UID_PROBE_SOURCE",
        "UID_PROBE_HOST_ACCESS",
        "UID_PROBE_PLAN",
        "UID_PROBE_TOPICS",
        "UID_PROBE_WRONG_REGISTER_MOUNT",
        "UID_PROBE_BAD_METADATA",
        "UID_PROBE_SETUP",
    }
)


class ProbeError(ValueError):
    """子プロセスの出力ではなく、限定された診断だけを保持する。"""


def stage_sources(source, target):
    """公開コードの固定リストだけを別UIDから辿れる新規ディレクトリへ置く。"""
    target.mkdir(mode=0o755)
    target.chmod(0o755)
    for name in PROBE_FILES:
        original = source / name
        destination = target / name
        require(
            original.resolve() == original and original.is_file(),
            "UID_PROBE_SOURCE",
        )
        attrs = original.stat()
        require(
            stat.S_ISREG(attrs.st_mode) and 0 < attrs.st_size < 128 * 1024,
            "UID_PROBE_SOURCE",
        )
        parent = target
        for component in Path(name).parts[:-1]:
            parent /= component
            parent.mkdir(mode=0o755, exist_ok=True)
            parent.chmod(0o755)
        with destination.open("xb") as stream:
            stream.write(original.read_bytes())
        destination.chmod(0o444)


def require(condition, reason="UID_PROBE_SETUP"):
    """秘密や任意CLI出力をログに混ぜない。"""
    if not condition:
        raise ProbeError(reason)


def write_input(path, uid):
    """新規の合成ファイルだけを所有UID 1001にする。"""
    path.write_bytes(SYNTHETIC)
    path.chmod(0o600)
    os.chown(path, uid, uid)


def probe(settings, environment):
    """UID 1000の実OS権限で、秘密不可読のまま両コマンドを通す。"""
    require(
        os.getuid() == 0 and hosted_fixture(environment), "UID_PROBE_SCOPE"
    )
    socket = Path("/var/run/docker.sock").stat()
    require(stat.S_ISSOCK(socket.st_mode), "UID_PROBE_SOCKET")
    with tempfile.TemporaryDirectory(
        prefix="foundation-r-uid-probe.", dir="/tmp"
    ) as tmp:
        root = Path(tmp)
        root.chmod(0o711)
        sources = root / "source"
        stage_sources(ROOT, sources)
        props, store, env_file, home, event = (
            root / name
            for name in (
                "sql.properties",
                "trust.p12",
                "site.env",
                "home",
                "event.json",
            )
        )
        for path in (props, store):
            write_input(path, 1001)
        home.mkdir(mode=0o700)
        os.chown(home, 1000, 1000)
        if environment.get("GITHUB_EVENT_NAME") == "pull_request":
            # 実イベント検査済み。同一repoの情報だけ使う。
            event.write_text(
                '{"pull_request":{"head":{"repo":{"full_name":'
                '"hiromura16/lakehouse-foundation-R"}}}}'
            )
            event.chmod(0o644)
        environment |= {
            "HOME": str(home),
            "GITHUB_EVENT_PATH": str(event),
            "PATH": SYSTEM_PATH,
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        values = {}
        for line in settings.read_text(encoding="utf-8").splitlines():
            key, value = line.split("=", 1)
            require(key.startswith(ENV_PREFIX))
            values[key] = value
        values[ENV_PREFIX + "SQL_PROPERTIES_FILE"] = str(props)
        trust_key = ENV_PREFIX + "TRUSTSTORE_FILE"
        if trust_key in values:
            values[trust_key] = str(store)

        table_file = root / "generic-cdc-tables.json"
        table_file.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "source": {
                        "database": values[ENV_PREFIX + "SQL_DATABASE"]
                    },
                    "tables": [
                        {
                            "schema": "cdc_transport",
                            "table": "synthetic_readings",
                            "enabled": True,
                            "primary_key": ["fixture_id"],
                            "current_state": True,
                            "capture_generation": "capture-" + "a" * 64,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        table_file.chmod(0o600)
        os.chown(table_file, 1000, 1000)

        def write_settings():
            env_file.write_text(
                "".join(f"{key}={value}\n" for key, value in values.items())
            )
            env_file.chmod(0o600)
            os.chown(env_file, 1000, 1000)

        def run(args):
            """ユーザーと補助グループを合成検査専用に指定する。"""
            return subprocess.run(
                ["/usr/bin/python3", *args],
                env=environment,
                cwd=sources,
                capture_output=True,
                timeout=120,
                user=1000,
                group=1000,
                extra_groups=[socket.st_gid],
                check=False,
            )

        def contract(*args):
            """既存のFoundation R入口を本物のUIDで呼ぶ。"""
            return run(
                (
                    str(sources / "scripts/cdc_infrastructure.py"),
                    "--env-file",
                    str(env_file),
                    "--table-config",
                    str(table_file),
                    *args,
                )
            )

        write_settings()
        # 実際のこの合成ファイルだけを対象に、UID 1000が読めないことを証明。
        denial = run(
            (
                "-c",
                """
import json
import os
import sys
assert os.getuid() == 1000
for name in sys.argv[1:]:
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW)
    except PermissionError:
        continue
    os.close(fd)
    raise SystemExit(1)
""",
                str(props),
                str(store),
            )
        )
        require(
            denial.returncode == 0 and not denial.stdout and not denial.stderr,
            "UID_PROBE_HOST_ACCESS",
        )
        for args, reason in (
            (("plan",), "UID_PROBE_PLAN"),
            (("topics", "--initialize"), "UID_PROBE_TOPICS"),
        ):
            result = contract(*args)
            require(
                result.returncode == 0
                and b'"result": "ok"' in result.stdout
                and not result.stderr
                and SYNTHETIC.strip() not in result.stdout,
                reason,
            )
        # 起動済みの実Connectは元の合成private bindだけを持つ。
        # ここで使う別の合成パスは、登録・内容参照前に拒否されることを確認。
        result = contract("register", "--initialize")
        require(
            result.returncode == 1
            and not result.stdout
            and result.stderr.strip() == b"CONTAINER_MOUNTS_MISMATCH",
            "UID_PROBE_WRONG_REGISTER_MOUNT",
        )
        link = root / "link"
        link.symlink_to(props)
        for path, owner, mode in (
            (props, 1001, 0o640),
            (props, 1000, 0o600),
            (link, 1001, 0o600),
        ):
            props.chmod(mode)
            os.chown(props, owner, owner)
            values[ENV_PREFIX + "SQL_PROPERTIES_FILE"] = str(path)
            write_settings()
            result = contract("plan")
            require(
                result.returncode == 1
                and not result.stdout
                and result.stderr.strip() == b"PRIVATE_SQL_INPUT_REQUIRED",
                "UID_PROBE_BAD_METADATA",
            )


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2)
        probe(Path(sys.argv[1]), dict(os.environ))
    except ProbeError as error:
        name = str(error)
        raise SystemExit(
            name if name in FIXED_FAILURES else "UID_PROBE_SETUP"
        ) from None
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        raise SystemExit("UID_PROBE_SETUP") from None
    print("CDC_INFRA_UID1000_METADATA_PROBE_PASS")
