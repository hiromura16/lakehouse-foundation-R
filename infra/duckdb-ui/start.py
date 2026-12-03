"""DuckDB UI と内部リレーのみを起動し、終了シグナルを転送する。"""

import os
import signal
import subprocess
from pathlib import Path

STATE = Path("/state")
QUERY_DB = STATE / "notebooks.duckdb"
PUBLISHED = Path("/data/published.duckdb")

# 読み取り専用マウントされた明示的な成果物以外を接続しない。
if not PUBLISHED.is_file():
    raise SystemExit("承認済み公開データのスナップショットが必要です")
(STATE / ".duckdb").mkdir(exist_ok=True)
sql = f"""
SET extension_directory='/opt/extensions';
SET autoinstall_known_extensions=false;
SET autoload_known_extensions=false;
SET allow_community_extensions=false;
SET threads=2;
SET memory_limit='3GB';
SET max_temp_directory_size='0B';
SET http_proxy='http://asset-relay:3128';
SET enable_logging=false;
LOAD ui;
ATTACH '/state/.duckdb/extension_data/ui/ui.db' AS _duckdb_ui;
ATTACH '{PUBLISHED}' AS published (READ_ONLY);
SET enable_external_access=false;
SET lock_configuration=true;
CALL start_ui_server();
.shell sleep infinity
"""
# SQL やノートブックの本文をプロセスログへ書き出さない。
env = {**os.environ, "DUCKDB_NO_BROWSER": "1"}
with (
    subprocess.Popen(
        ["duckdb", "-init", "/dev/null", "-batch", "-bail", str(QUERY_DB)],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as engine,
    subprocess.Popen(["python", "relay.py", "internal"]) as relay,
):

    def terminate(_signum, _frame):
        """終了時に CLI と待機子プロセスを残さない。"""
        os.killpg(engine.pid, signal.SIGTERM)
        relay.terminate()

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    engine.communicate(input=sql.encode())
    relay.terminate()
    if engine.returncode not in {0, -signal.SIGTERM}:
        raise SystemExit("公式 DuckDB UI を起動できませんでした")
