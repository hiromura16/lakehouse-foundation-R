"""短期・閉域PoCでKafkaのローカルイメージIDを検証する。"""

import json
import re

IMAGE_ID = r"sha256:[a-f0-9]{64}"


class LocalImageError(ValueError):
    """非公開値を含まない、ローカルPoC専用の固定診断。"""


def require(condition, reason):
    """照合不能時は続行しない。"""
    if not condition:
        raise LocalImageError(reason)


def check_reference(key, reference, environment):
    """ローカル専用タグとCIとの排他条件だけを確認する。"""
    prefix = "CDC_INFRA_" + key.removesuffix("_IMAGE") + "_CI_IMAGE_"
    require(
        all(
            prefix + field not in environment
            for field in ("CONFIG", "MANIFEST")
        )
        and all(
            environment.get(key, "").casefold() not in {"true", "1"}
            for key in ("CI", "GITHUB_ACTIONS")
        ),
        "LOCAL_POC_MODE_CONFLICT",
    )
    kind = key.removesuffix("_IMAGE").lower()
    require(
        re.fullmatch(
            rf"foundation-r-cdc-infra-{kind}:main-[0-9a-f]{{12}}", reference
        ),
        "LOCAL_POC_TAG_INVALID",
    )


def identify(invoke, reference):
    """pullせずにローカルデーモンのlinux/amd64イメージIDを返す。"""
    code, raw, _ = invoke(
        [
            "image",
            "inspect",
            "--format",
            "{{json .Id}}\n{{json .Os}}\n{{json .Architecture}}",
            reference,
        ]
    )
    result = [json.loads(line) for line in raw.splitlines()]
    require(
        code == 0
        and len(result) == 3
        and isinstance(result[0], str)
        and re.fullmatch(IMAGE_ID, result[0])
        and result[1:] == ["linux", "amd64"],
        "LOCAL_POC_IMAGE_NOT_LINUX_AMD64",
    )
    return result[0]
