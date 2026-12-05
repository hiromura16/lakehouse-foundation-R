"""隔離CIの本運用イメージで、合成素材の不在と実APIの拒否を照合する。"""

import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def main():
    """コンテナ自身にだけ照会し、操作トークンは検証結果に含めない。"""
    root = Path("/opt/lakehouse")
    assert not (root / "poc").exists()
    assert not (root / "samples").exists()
    assert "FOUNDATION_R_SYNTHETIC_VERIFY" not in os.environ
    request = Request(
        "http://127.0.0.1:8080/run",
        data=b'{"action":"verify"}',
        headers={
            "Authorization": "Bearer " + os.environ["WORKER_TOKEN"],
            "Content-Type": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=5):
            raise AssertionError("本運用イメージが合成ジョブを受理しました。")
    except HTTPError as error:
        with error:
            assert error.code == 403
            assert (
                json.load(error)["error"] == "SYNTHETIC_VERIFICATION_DISABLED"
            )
    print("本運用イメージは合成素材を含まず、合成ジョブをHTTP 403で拒否。")


if __name__ == "__main__":
    main()
