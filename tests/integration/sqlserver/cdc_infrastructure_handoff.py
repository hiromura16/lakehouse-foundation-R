"""GitHubホスト上だけで、同じ実行・試行で生成した固定OCI受け渡しを検証する。"""

import argparse
import json
import os
import platform
import re
import stat
import subprocess
import sys
import tarfile
from pathlib import Path
from shutil import copyfileobj, rmtree

from scripts import cdc_infrastructure_images as images

SLOTS = ("kafka", "connect")
IDENTITY = "handoff.json"
FILES = {
    IDENTITY,
    "connect-source.json",
    *(f"{slot}.{ext}" for slot in SLOTS for ext in ("tar", "json")),
}
MAX_RECEIPT = 64 * 1024
CI_FIELDS = {
    "repository": ("GITHUB_REPOSITORY", r"hiromura16/lakehouse-foundation-R"),
    "run_id": ("GITHUB_RUN_ID", r"[1-9][0-9]*"),
    "attempt": ("GITHUB_RUN_ATTEMPT", r"[1-9][0-9]*"),
    "sha": ("GITHUB_SHA", r"[a-f0-9]{40}"),
}


class HandoffError(ValueError):
    """公開可能な定型診断だけを保持する。"""


def require(check, reason):
    """期待した証跡を得られない場合は後続を実行しない。"""
    if not check:
        raise HandoffError(reason)


def command(args):
    """子プロセスの生出力は検証だけに使い、失敗時も公開しない。"""
    return subprocess.run(
        args,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=180,
    ).stdout


def hosted_identity(env):
    """使い捨てrunnerと現在の実行・試行を検査する。"""
    require(
        env.get("GITHUB_ACTIONS") == "true"
        and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and env.get("RUNNER_OS") == "Linux"
        and env.get("RUNNER_ARCH") == "X64"
        and platform.machine() == "x86_64",
        "HOSTED_AMD64_ONLY",
    )
    values = {key: env.get(name, "") for key, (name, _) in CI_FIELDS.items()}
    require(
        all(
            re.fullmatch(rule, values[key])
            for key, (_, rule) in CI_FIELDS.items()
        ),
        "INVALID_RUN_IDENTITY",
    )
    return values


def context(env):
    """現在のrunnerとcheckoutを独立に検査する。"""
    values = hosted_identity(env)
    require(
        command(["git", "rev-parse", "HEAD"]).decode().strip() == values["sha"]
        and not command(
            ["git", "status", "--porcelain", "--untracked-files=all"]
        ),
        "CHECKOUT_DRIFT",
    )
    return values


def checked_directory(directory, runner, prefix="cdc-infrastructure-oci."):
    """同じrunnerの所有者専用領域だけを参照する。"""
    require(
        directory.parent == runner.resolve(strict=True)
        and directory.resolve(strict=True) == directory
        and re.fullmatch(
            re.escape(prefix) + r"[A-Za-z0-9]{6,16}", directory.name
        ),
        "RUNNER_DIRECTORY",
    )
    info = directory.stat()
    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "RUNNER_DIRECTORY_MODE",
    )


def checked_file(path, max_size):
    """通常ファイルだけを受け入れ、サイズを制限する。"""
    info = path.lstat()
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
        and 0 < info.st_size <= max_size,
        "ARTIFACT_FILE",
    )
    return path


def read_receipt(path):
    """限定された公開情報のJSONのみを読む。"""
    raw = checked_file(path, MAX_RECEIPT).read_bytes()
    return raw, images.decode(raw)


def evidence(directory):
    """OCI manifestからconfigとレイヤまで照合し、公開受け渡しを構成する。"""
    source_raw, source = read_receipt(directory / "connect-source.json")
    require(
        isinstance(source, dict)
        and set(source) == {"index", "manifest", "config", "layers"}
        and isinstance(source["layers"], list)
        and bool(source["layers"]),
        "SOURCE_RECEIPT",
    )
    for value in (
        *source["layers"],
        source["index"],
        source["manifest"],
        source["config"],
    ):
        images.checked_digest(value)
    receipts = {}
    for slot in SLOTS:
        row_raw, row = read_receipt(directory / f"{slot}.json")
        require(
            isinstance(row, dict)
            and set(row) == {"archive_sha256", "manifest", "config"},
            "ARCHIVE_RECEIPT",
        )
        archive = checked_file(directory / f"{slot}.tar", images.MAX_ARCHIVE)
        for value in row.values():
            images.checked_digest(value)
        verified = images.verify_archive(
            archive,
            row["archive_sha256"].removeprefix("sha256:"),
            row["manifest"],
            row["config"],
            source_layers=source["layers"] if slot == "connect" else None,
        )
        require(
            verified
            == (row["archive_sha256"], row["manifest"], row["config"]),
            "ARCHIVE_IDENTITY",
        )
        receipts[slot] = {**row, "receipt_sha256": images.digest(row_raw)}
    require(
        len({row["manifest"] for row in receipts.values()}) == len(SLOTS)
        and len({row["config"] for row in receipts.values()}) == len(SLOTS),
        "DUPLICATE_IMAGES",
    )
    return {
        "connect_source_receipt_sha256": images.digest(source_raw),
        "images": receipts,
    }


def receipt(directory, identity):
    """公開物だけから、同じ実行・試行とGit SHAに固定した証跡を作る。"""
    return {
        "schema": "cdc-infrastructure-ci-oci-v1",
        **identity,
        **evidence(directory),
    }


def seal(directory, identity):
    """生成側では予定したファイル以外を許さず、受け渡しを固定する。"""
    require(
        {path.name for path in directory.iterdir()} == FILES - {IDENTITY},
        "UNEXPECTED_ARTIFACT_FILES",
    )
    raw = (
        json.dumps(receipt(directory, identity), sort_keys=True).encode()
        + b"\n"
    )
    with (directory / IDENTITY).open("xb") as stream:
        stream.write(raw)
    return images.digest(raw)


def extract(directory, packed):
    """復号済み通常ファイルを厳密なファイル名とサイズで書き出す。"""
    require(not any(directory.iterdir()), "NONEMPTY_ARTIFACT_DIRECTORY")
    checked_file(packed, len(SLOTS) * images.MAX_ARCHIVE + 1024**2)
    seen = set()
    with tarfile.open(packed, mode="r|") as archive:
        for member in archive:
            require(
                member.name in FILES
                and member.name not in seen
                and member.isreg(),
                "UNEXPECTED_PACKED_MEMBER",
            )
            cap = (
                images.MAX_ARCHIVE
                if member.name.endswith(".tar")
                else MAX_RECEIPT
            )
            require(0 < member.size <= cap, "PACKED_MEMBER_SIZE")
            seen.add(member.name)
            with (
                archive.extractfile(member) as source,
                (directory / member.name).open("xb") as dest,
            ):
                copyfileobj(source, dest, length=1024**2)
    require(seen == FILES, "MISSING_PACKED_MEMBERS")


def consumer(directory, identity, expected):
    """二つの消費側とも、固定受け渡しを検査してから元と同じ像だけをロードする。"""
    require(
        {path.name for path in directory.iterdir()} == FILES,
        "UNEXPECTED_ARTIFACT_FILES",
    )
    raw, observed = read_receipt(directory / IDENTITY)
    require(
        images.digest(raw) == images.checked_digest(expected), "HANDOFF_DIGEST"
    )
    require(observed == receipt(directory, identity), "HANDOFF_IDENTITY")
    engine = ["docker", "--context", "default", "image"]
    for slot, row in observed["images"].items():
        manifest = row["manifest"]
        archive_tag = images.local_tag(slot, "archive")
        ci_tag = images.local_tag(slot, "ci", row["config"])
        for alias in (archive_tag, ci_tag):
            require(
                not command(
                    [*engine, "ls", "-q", "--filter", "reference=" + alias]
                ),
                "PREEXISTING_IMAGE_ALIAS",
            )
        command([*engine, "load", "--input", str(directory / f"{slot}.tar")])
        for reference in (archive_tag, manifest):
            images.verify_engine_inspection(
                command(images.inspect_command(reference)), manifest
            )
        command([*engine, "tag", archive_tag, ci_tag])
        images.verify_engine_inspection(
            command(images.inspect_command(ci_tag)), manifest
        )
        print(
            "CDC_INFRA_HANDOFF_LOADED="
            + slot
            + " "
            + manifest
            + " "
            + row["config"]
        )


def cleanup(env, runner):
    """この実行専用の復号済みデータと暗号文だけを削除する。"""
    identity = hosted_identity(env)
    for name, prefix in (
        ("CDC_INFRA_ARCHIVES_DIR", "cdc-infrastructure-oci."),
        ("CDC_INFRA_CIPHERTEXT_DIR", "cdc-infrastructure-cipher."),
    ):
        value = env.get(name)
        if value:
            directory = Path(value)
            checked_directory(directory, runner, prefix)
            rmtree(directory)
    if env.get("CDC_INFRA_ARCHIVES_DIR") and not env.get(
        "CDC_INFRA_CIPHERTEXT_DIR"
    ):
        # 暗号化済みのbuilder成果物だけ。消費側は上の専用dirごと削除する。
        output = (
            runner
            / f"cdc-oci-{identity['run_id']}-{identity['attempt']}.tar.age"
        )
        if output.exists() or output.is_symlink():
            checked_file(
                output, len(SLOTS) * images.MAX_ARCHIVE + 32 * 1024**2
            )
            output.unlink()
    print("CDC_INFRA_HANDOFF_TEMP_CLEAN")


def main(argv=None):
    """GitHub上でだけ使用し、設定ファイルや生出力は共有しない。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("seal", "extract", "consume", "cleanup")
    )
    parser.add_argument("directory", type=Path, nargs="?")
    parser.add_argument("--packed", type=Path)
    args = parser.parse_args(argv)
    try:
        os.umask(0o077)
        runner = Path(os.environ["RUNNER_TEMP"])
        if args.action == "cleanup":
            cleanup(os.environ, runner)
            return 0
        identity = context(os.environ)
        require(args.directory is not None, "RUNNER_DIRECTORY_REQUIRED")
        checked_directory(args.directory, runner)
        if args.action == "seal":
            result = seal(args.directory, identity)
            with Path(os.environ["GITHUB_OUTPUT"]).open(
                "a", encoding="utf-8"
            ) as out:
                out.write(f"handoff_sha256={result}\n")
        elif args.action == "extract":
            require(args.packed is not None, "PACKED_ARTIFACT_REQUIRED")
            extract(args.directory, args.packed)
        else:
            consumer(
                args.directory,
                identity,
                os.environ["CDC_INFRA_HANDOFF_SHA256"],
            )
    except HandoffError as exc:
        print("CDC_INFRA_HANDOFF_FAILED=" + str(exc), file=sys.stderr)
        return 1
    except (
        OSError,
        KeyError,
        ValueError,
        TypeError,
        tarfile.TarError,
        subprocess.SubprocessError,
    ):
        print("CDC_INFRA_HANDOFF_FAILED=LOCAL_OR_IMAGE_GATE", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
