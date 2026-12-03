"""GitHub-hosted合成brokerだけで、非所有UIDからplan/topicsを確認する。"""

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


def require(condition):
    """秘密や任意CLI出力をログに混ぜない。"""
    if not condition:
        raise ValueError("UID_PROBE_MISMATCH")


def write_input(path, uid):
    """新規の合成ファイルだけを所有UID 1001にする。"""
    path.write_bytes(SYNTHETIC)
    path.chmod(0o600)
    os.chown(path, uid, uid)


def probe(settings, environment):
    """UID 1000の実OS権限で、秘密不可読のまま両コマンドを通す。"""
    require(os.getuid() == 0 and hosted_fixture(environment))
    socket = Path("/var/run/docker.sock").stat()
    require(stat.S_ISSOCK(socket.st_mode))
    with tempfile.TemporaryDirectory(prefix="foundation-r-uid-probe.") as tmp:
        root = Path(tmp)
        root.chmod(0o711)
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
        environment |= {"HOME": str(home), "GITHUB_EVENT_PATH": str(event)}
        values = {}
        for line in settings.read_text(encoding="utf-8").splitlines():
            key, value = line.split("=", 1)
            require(key.startswith(ENV_PREFIX))
            values[key] = value
        values[ENV_PREFIX + "SQL_PROPERTIES_FILE"] = str(props)
        trust_key = ENV_PREFIX + "TRUSTSTORE_FILE"
        if trust_key in values:
            values[trust_key] = str(store)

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
                cwd=root,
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
                    str(ROOT / "scripts/cdc_infrastructure.py"),
                    "--env-file",
                    str(env_file),
                    *args,
                )
            )

        write_settings()
        # 実際のこの合成ファイルだけを対象に、UID 1000が読めないことを証明。
        denial = run(
            (
                "-c",
                """
import os
import sys
from pathlib import Path
assert os.getuid() == 1000
for name in sys.argv[1:]:
    try:
        Path(name).read_bytes()
    except PermissionError:
        continue
    raise SystemExit(1)
""",
                str(props),
                str(store),
            )
        )
        require(denial.returncode == 0)
        for args in (("plan",), ("topics", "--initialize")):
            result = contract(*args)
            require(
                result.returncode == 0
                and b'"result": "ok"' in result.stdout
                and not result.stderr
                and SYNTHETIC.strip() not in result.stdout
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
                and result.stderr.strip() == b"PRIVATE_SQL_INPUT_REQUIRED"
            )


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2)
        probe(Path(sys.argv[1]), dict(os.environ))
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        raise SystemExit("CDC_INFRA_UID1000_METADATA_PROBE_FAILED") from None
    print("CDC_INFRA_UID1000_METADATA_PROBE_PASS")
