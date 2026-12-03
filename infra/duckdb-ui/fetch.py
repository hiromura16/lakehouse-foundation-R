"""公式 v2.0.1 Linux amd64 用 UI 拡張の取得と固定ハッシュ確認。"""

import gzip
import hashlib
import urllib.request
from pathlib import Path

URL = "https://extensions.duckdb.org/v2.0.1/linux_amd64/ui.duckdb_extension.gz"
DIGEST = "ca2c5cf127a96d442faa014f2760838c0565ad3bd4ff0df7941bc0bd2e11600c"

with urllib.request.urlopen(URL, timeout=60) as response:
    payload = response.read(20_000_001)
if hashlib.sha256(payload).hexdigest() != DIGEST:
    raise SystemExit("DuckDB UI 拡張の固定ハッシュが一致しません")
Path("/tmp/ui.duckdb_extension").write_bytes(gzip.decompress(payload))
