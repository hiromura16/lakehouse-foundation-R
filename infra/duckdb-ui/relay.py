"""内部 TCP リレーと公式 UI 配信ホスト専用 HTTPS CONNECT。"""

import asyncio
import contextlib
import sys

ASSET_HOST = "ui.duckdb.org"
ASSET_REQUEST = b"CONNECT ui.duckdb.org:443 "
LIMIT = asyncio.Semaphore(32)


async def copy(source, target):
    """一方向の TCP データを転送する。通信内容をログへ書かない。"""
    while data := await source.read(65536):
        target.write(data)
        await target.drain()
    if target.can_write_eof():
        target.write_eof()


async def connect(reader, writer, mode):
    """宛先選択を HTTP クライアントや SQL の入力へ委ねない。"""
    upstream = None
    async with LIMIT:
        try:
            async with asyncio.timeout(10):
                if mode == "assets":
                    request = await reader.readuntil(b"\r\n\r\n")
                    if request.split(b"\r\n", 1)[0] not in {
                        ASSET_REQUEST + b"HTTP/1.0",
                        ASSET_REQUEST + b"HTTP/1.1",
                    }:
                        writer.write(
                            b"HTTP/1.1 403 Forbidden\r\n"
                            b"Connection: close\r\n\r\n"
                        )
                        await writer.drain()
                        return
                    remote, upstream = await asyncio.open_connection(
                        ASSET_HOST, 443
                    )
                    writer.write(
                        b"HTTP/1.1 200 Connection Established\r\n\r\n"
                    )
                    await writer.drain()
                else:
                    try:
                        remote, upstream = await asyncio.open_connection(
                            "127.0.0.1", 4213
                        )
                    except OSError:
                        remote, upstream = await asyncio.open_connection(
                            "::1", 4213
                        )
            async with asyncio.TaskGroup() as group:
                group.create_task(copy(reader, upstream))
                group.create_task(copy(remote, writer))
        except (
            OSError,
            EOFError,
            ValueError,
            asyncio.LimitOverrunError,
            ExceptionGroup,
        ):
            pass
        finally:
            for connection in (upstream, writer):
                if connection is not None:
                    with contextlib.suppress(OSError):
                        connection.close()
                        await connection.wait_closed()


async def main(mode):
    """役割ごとに専用ポートで待機する。"""
    port = {"assets": 3128, "internal": 4214}[mode]
    listener = await asyncio.start_server(
        lambda reader, writer: connect(reader, writer, mode),
        "0.0.0.0",
        port,
        limit=8192,
    )
    async with listener:
        await listener.serve_forever()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
