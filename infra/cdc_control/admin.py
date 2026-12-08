"""CDC専用の初期化・移行・アクセス規則計画。起動時には呼ばない。"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import re
import secrets
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Any

from infra.cdc_control.config import ControlNames, namespace_identifier
from infra.cdc_control.model import ControlError

SCHEMA = "cdc_control"
MIGRATION = Path(__file__).with_name("001_schema.sql")
_MIGRATION_LOCK = 203608260175210
_MARK = "foundation-r/cdc-control/v1"
_TABLE_PRIVILEGES = {
    "cdc_sources": "SELECT,INSERT,UPDATE",
    "cdc_partition_checkpoints": "SELECT,INSERT,UPDATE",
    "cdc_ingest_batches": "SELECT,INSERT,UPDATE",
    "cdc_source_blocks": "SELECT,INSERT,UPDATE",
    "cdc_failures": "SELECT,INSERT,UPDATE",
    "cdc_replay_runs": "SELECT,INSERT,UPDATE",
    "schema_migrations": "SELECT",
}


def quote(name: str) -> str:
    """限定済みのPostgreSQL識別子としてエスケープする。"""
    return '"' + namespace_identifier(name) + '"'


def _probe_role(names: ControlNames) -> str:
    return (
        "fr_cdc_auth_probe_"
        + hashlib.sha256(names.database.encode("ascii")).hexdigest()[:24]
    )


def _check_diagnostics_network(
    names: ControlNames, occupied_subnets: tuple[str, ...]
) -> None:
    if names.diagnostics_subnet is None:
        return
    try:
        scope = ip_network(names.diagnostics_subnet)
        active = {ip_network(x, strict=True) for x in occupied_subnets}
    except (TypeError, ValueError):
        raise ControlError("CONTROL_DIAGNOSTICS_NETWORK_UNKNOWN") from None
    if len(active) < 2 or not any(x.version == scope.version for x in active):
        raise ControlError("CONTROL_DIAGNOSTICS_NETWORK_UNKNOWN")
    if any(
        net.version == scope.version and net.overlaps(scope) for net in active
    ):
        raise ControlError("CONTROL_DIAGNOSTICS_NETWORK_OVERLAP")


def render_hba(
    names: ControlNames, *, occupied_subnets: tuple[str, ...] = ()
) -> str:
    """既存HBAより前に置く、CDCロールと診断網の規則を返す。"""
    _check_diagnostics_network(names, occupied_subnets)
    users = ",".join(
        quote(role) for role in (*names.roles, _probe_role(names))
    )
    db = quote(names.database)
    prefix = ""
    if names.diagnostics_subnet:
        subnet = names.diagnostics_subnet
        prefix = (
            f"host {db} {quote(names.reader)} {subnet} scram-sha-256\n"
            f"host all all {subnet} reject\n"
        )
    return (
        "# Foundation R CDC専用: 既存規則より前に置く。\n"
        + prefix
        + f"local {db} {users} scram-sha-256\n"
        f"local all {users} reject\n"
        f"host {db} {users} all scram-sha-256\n"
        f"host all {users} all reject\n"
    )


def verify_hba(conn: Any, names: ControlNames) -> None:
    """HBAファイル構文を検査する。読み込まれた規則の証明ではない。"""
    rows = conn.execute(
        "SELECT type,database,user_name,address,netmask,auth_method,error "
        "FROM pg_catalog.pg_hba_file_rules ORDER BY rule_number NULLS LAST"
    ).fetchall()
    roles = [*names.roles, _probe_role(names)]
    target = [names.database]
    expected = []
    if names.diagnostics_subnet:
        network = ip_network(names.diagnostics_subnet)
        base = str(network.network_address)
        mask = str(network.netmask)
        expected.extend(
            [
                (
                    "host",
                    target,
                    [names.reader],
                    base,
                    mask,
                    "scram-sha-256",
                    None,
                ),
                ("host", ["all"], ["all"], base, mask, "reject", None),
            ]
        )
    expected.extend(
        [
            ("local", target, roles, None, None, "scram-sha-256", None),
            ("local", ["all"], roles, None, None, "reject", None),
            ("host", target, roles, "all", None, "scram-sha-256", None),
            ("host", ["all"], roles, "all", None, "reject", None),
        ]
    )
    if (
        len(rows) <= len(expected)
        or rows[: len(expected)] != expected
        or any(row[6] is not None for row in rows)
    ):
        raise ControlError("CONTROL_HBA_ISOLATION_UNVERIFIED")


def bootstrap(
    conn: Any,
    names: ControlNames,
    *,
    restore_target: bool = False,
    occupied_subnets: tuple[str, ...] = (),
) -> None:
    """管理者の明示操作で専用DB・無資格のロールだけ作成する。"""
    _check_diagnostics_network(names, occupied_subnets)
    if not conn.autocommit:
        raise ControlError("CONTROL_BOOTSTRAP_AUTOCOMMIT_REQUIRED")
    if restore_target and "_restore_" not in names.database:
        raise ControlError("CONTROL_RESTORE_SCOPE_INVALID")
    verify_hba(conn, names)
    with conn.transaction():
        conn.execute(
            "SELECT pg_catalog.pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,)
        )
        for role in (*names.roles, _probe_role(names)):
            record = conn.execute(
                "SELECT oid,rolsuper,rolinherit,rolcreaterole,rolcreatedb,"
                "rolreplication,rolbypassrls,"
                "pg_catalog.shobj_description(oid,'pg_authid') "
                "FROM pg_catalog.pg_roles WHERE rolname=%s",
                (role,),
            ).fetchone()
            if record is None:
                ident = quote(role)
                conn.execute(
                    f"CREATE ROLE {ident} NOLOGIN NOSUPERUSER NOCREATEDB "
                    "NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS"
                )
                conn.execute(f"COMMENT ON ROLE {ident} IS '{_MARK}'")
            else:
                if record[7] != _MARK or any(record[1:7]):
                    raise ControlError("CONTROL_BOOTSTRAP_ROLE_COLLISION")
                if conn.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members "
                    "WHERE member=%s OR roleid=%s)",
                    (record[0], record[0]),
                ).fetchone() != (False,):
                    raise ControlError("CONTROL_BOOTSTRAP_ROLE_MEMBERSHIP")
    db = quote(names.database)
    owner = quote(names.migrator)
    # CREATE DATABASEはトランザクションの外でのみ実行可能。
    # 所有・由来が未確認な同名DBを取り込まない。
    locked = conn.execute(
        "SELECT pg_catalog.pg_try_advisory_lock(%s::bigint)",
        (_MIGRATION_LOCK,),
    ).fetchone()
    if locked != (True,):
        raise ControlError("CONTROL_BOOTSTRAP_BUSY")
    try:
        record = conn.execute(
            "SELECT pg_catalog.pg_get_userbyid(datdba),datconnlimit,"
            "pg_catalog.shobj_description(oid,'pg_database') "
            "FROM pg_catalog.pg_database WHERE datname=%s",
            (names.database,),
        ).fetchone()
        if record is None:
            limit = 1 if restore_target else -1
            conn.execute(
                f"CREATE DATABASE {db} WITH OWNER {owner} TEMPLATE template0 "
                f"CONNECTION LIMIT {limit}"
            )
        elif record != (names.migrator, 1 if restore_target else -1, _MARK):
            raise ControlError("CONTROL_BOOTSTRAP_DATABASE_COLLISION")
        with conn.transaction():
            conn.execute(f"REVOKE ALL ON DATABASE {db} FROM PUBLIC")
            conn.execute(
                f"GRANT CONNECT ON DATABASE {db} TO {quote(names.app)}, "
                f"{quote(names.reader)}, {quote(_probe_role(names))}"
            )
            conn.execute(f"COMMENT ON DATABASE {db} IS '{_MARK}'")
    finally:
        conn.execute(
            "SELECT pg_catalog.pg_advisory_unlock(%s::bigint)",
            (_MIGRATION_LOCK,),
        )


_CONNECT_REJECT = re.compile(
    r'pg_hba[.]conf rejects connection for host "([^"]+)"'
)
_Connection = Callable[[str, str, str], Any]


def _server(conn: Any) -> tuple:
    row = conn.execute(
        "SELECT system_identifier::text,pg_catalog.pg_postmaster_start_time() "
        "FROM pg_catalog.pg_control_system()"
    ).fetchone()
    if row is None:
        raise ControlError("CONTROL_HBA_ACTIVE_UNVERIFIED")
    return row


def _reload_stamp(conn: Any) -> Any:
    return conn.execute("SELECT pg_catalog.pg_conf_load_time()").fetchone()[0]


def _owned_role_status(conn: Any, role: str) -> tuple:
    row = conn.execute(
        "SELECT pg_catalog.shobj_description(oid,'pg_authid'),"
        "starts_with(rolpassword,'SCRAM-SHA-256$'),"
        "rolsuper,rolcreaterole,rolcreatedb,rolreplication,rolbypassrls,"
        "rolinherit,rolcanlogin, "
        "NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members "
        "WHERE member=r.oid OR roleid=r.oid) "
        "FROM pg_catalog.pg_authid AS r WHERE rolname=%s",
        (role,),
    ).fetchone()
    if row is None or (row[0] != _MARK or any(row[2:8]) or row[9] is not True):
        raise ControlError("CONTROL_LOGIN_ROLE_NOT_READY")
    return (row[1], row[8])


def _address_matches(
    address: str | None, subnet: str | None, diag: bool
) -> bool:
    found = address is not None and address != "[local]"
    matches = (
        found
        and subnet is not None
        and ip_address(address) in ip_network(subnet)
    )
    return matches == diag


def _probe_accept(
    factory: _Connection,
    db: str,
    role: str,
    password: str,
    server: tuple,
    subnet: str | None,
    *,
    diag: bool = False,
) -> None:
    with factory(db, role, password) as conn:
        identity = conn.execute(
            "SELECT current_database(), current_user, "
            "pg_catalog.host(inet_client_addr())"
        ).fetchone()
        if (
            identity is None
            or identity[:2] != (db, role)
            or _server(conn) != server
            or not _address_matches(identity[2], subnet, diag)
        ):
            raise ControlError("CONTROL_HBA_ACTIVE_UNVERIFIED")


def _probe_reject(
    factory: _Connection,
    db: str,
    role: str,
    password: str,
    subnet: str | None,
    *,
    diag: bool = False,
    wrong_password: bool = False,
) -> None:
    # 接続エラーの生データ、DB名、接続元、秘密は外部へ返さない。
    try:
        with factory(db, role, password):
            raise ControlError("CONTROL_HBA_UNEXPECTED_LOGIN")
    except ControlError:
        raise
    except Exception as exc:
        text = str(exc)
        match = _CONNECT_REJECT.search(text)
        if wrong_password:
            if "password authentication failed" in text:
                return
        elif match and _address_matches(match[1], subnet, diag):
            return
        raise ControlError("CONTROL_HBA_ACTIVE_UNVERIFIED") from None


def _prepare_probe(conn: Any, role: str, password: str) -> None:
    # 平文パスワードをSQLへ埋め込まず、短時間のSCRAM検証子だけ渡す。
    from psycopg import sql

    verifier = conn.pgconn.encrypt_password(
        password.encode("ascii"), role.encode("ascii"), b"scram-sha-256"
    ).decode("ascii")
    expires = datetime.now(UTC) + timedelta(seconds=90)
    conn.execute(
        sql.SQL("ALTER ROLE {} LOGIN PASSWORD {} VALID UNTIL {}").format(
            sql.Identifier(role),
            sql.Literal(verifier),
            sql.Literal(expires.isoformat()),
        )
    )


def _probe_hba(
    conn: Any,
    names: ControlNames,
    role: str,
    token: str,
    server: tuple,
    others: list[str],
    factory: _Connection,
    diagnostics: _Connection | None,
) -> None:
    subnet = names.diagnostics_subnet
    _probe_accept(factory, names.database, role, token, server, subnet)
    _probe_reject(
        factory,
        names.database,
        role,
        secrets.token_urlsafe(32),
        subnet,
        wrong_password=True,
    )
    for db in others:
        _probe_reject(factory, db, role, token, subnet)
    if diagnostics is not None:
        for db in [names.database, *others]:
            _probe_reject(diagnostics, db, role, token, subnet, diag=True)
    elif subnet:
        raise ControlError("CONTROL_DIAGNOSTICS_PROBE_REQUIRED")


def _login_windows(conn: Any, roles: tuple[str, ...]) -> dict[str, tuple]:
    # サーバー時計を使い、もとの有効期限を延ばさずに短い試験窓を作る。
    rows = conn.execute(
        "SELECT rolname,coalesce(rolvaliduntil::text,'infinity'),"
        "least(rolvaliduntil,clock_timestamp()+interval '90 seconds')::text "
        "FROM pg_catalog.pg_authid WHERE rolname=ANY(%s) AND NOT rolcanlogin",
        (list(roles),),
    ).fetchall()
    if {row[0] for row in rows} != set(roles):
        raise ControlError("CONTROL_LOGIN_ROLE_NOT_READY")
    return {row[0]: (row[1], row[2]) for row in rows}


def _set_role_login(conn: Any, role: str, login: bool, expires: str) -> None:
    from psycopg import sql

    mode = sql.SQL("LOGIN") if login else sql.SQL("NOLOGIN")
    conn.execute(
        sql.SQL("ALTER ROLE {} {} VALID UNTIL {}").format(
            sql.Identifier(role), mode, sql.Literal(expires)
        )
    )


def activate_logins(
    conn: Any,
    names: ControlNames,
    *,
    probe_connection: _Connection,
    role_passwords: Mapping[str, str],
    diagnostics_connection: _Connection | None = None,
    migrator_only: bool = False,
    occupied_subnets: tuple[str, ...] = (),
    restored_target_connection: Callable[[], Any] | None = None,
    restore_proof: Any = None,
    write_restore_proof: Callable[[Any], None] | None = None,
) -> None:
    """検証用ロールで稼働中HBAを証明後、実用ロールだけ開放する。"""
    _check_diagnostics_network(names, occupied_subnets)
    if (
        not conn.autocommit
        or bool(names.diagnostics_subnet) != bool(diagnostics_connection)
        or (migrator_only and names.diagnostics_subnet)
    ):
        raise ControlError("CONTROL_HBA_PROBE_CONFIG_INVALID")
    verify_hba(conn, names)
    stamp, server = _reload_stamp(conn), _server(conn)
    probe = _probe_role(names)
    if any(
        x is not None
        for x in (
            restored_target_connection,
            restore_proof,
            write_restore_proof,
        )
    ) and not all(
        x is not None
        for x in (
            restored_target_connection,
            restore_proof,
            write_restore_proof,
        )
    ):
        raise ControlError("CONTROL_RESTORE_PROOF_UNVERIFIED")
    if restored_target_connection is not None:
        from infra.cdc_control.reconcile import (
            CompletedRestore,
            readonly,
            restored_boundary,
        )

        if not isinstance(restore_proof, CompletedRestore):
            raise ControlError("CONTROL_RESTORE_PROOF_UNVERIFIED")

        if migrator_only or names.diagnostics_subnet:
            raise ControlError("CONTROL_RESTORED_BOUNDARY_UNVERIFIED")
        with restored_target_connection() as target, readonly(target):
            if _server(target) != server:
                raise ControlError("CONTROL_RESTORED_BOUNDARY_UNVERIFIED")
            restored_boundary(target, restore_proof, reader=False, names=names)
        enabled = (names.reader,)
    else:
        enabled = (names.migrator,) if migrator_only else names.roles
    if (
        set(role_passwords) != set(enabled)
        or any(
            not isinstance(x, str) or not x for x in role_passwords.values()
        )
        or any(
            _owned_role_status(conn, role)[1] for role in (*names.roles, probe)
        )
        or any(
            _owned_role_status(conn, role)[0] is not True for role in enabled
        )
    ):
        raise ControlError("CONTROL_LOGIN_ROLE_NOT_READY")
    others = [
        row[0]
        for row in conn.execute(
            "SELECT datname FROM pg_catalog.pg_database "
            "WHERE datallowconn AND datname<>%s ORDER BY datname",
            (names.database,),
        ).fetchall()
    ]
    if not others or not {"lakekeeper", "postgres"}.issubset(others):
        raise ControlError("CONTROL_HBA_BOUNDARY_DATABASES_MISSING")
    token = secrets.token_urlsafe(36)
    try:
        _prepare_probe(conn, probe, token)
        _probe_hba(
            conn,
            names,
            probe,
            token,
            server,
            others,
            probe_connection,
            diagnostics_connection,
        )
    except ControlError:
        raise
    except Exception:
        raise ControlError("CONTROL_HBA_ACTIVE_UNVERIFIED") from None
    finally:
        conn.execute(f"ALTER ROLE {quote(probe)} NOLOGIN PASSWORD NULL")
    verify_hba(conn, names)
    if stamp != _reload_stamp(conn):
        raise ControlError("CONTROL_HBA_RELOADED_DURING_PROBE")
    windows = _login_windows(conn, enabled)
    try:
        # COMMITの応答前に割り込まれてもNOLOGINへの復帰を試みる。
        with conn.transaction():
            for role in enabled:
                _set_role_login(conn, role, True, windows[role][1])
        if restored_target_connection is not None:
            with (
                probe_connection(
                    names.database, names.reader, role_passwords[names.reader]
                ) as reader,
                readonly(reader),
            ):
                restored_boundary(
                    reader, restore_proof, reader=True, names=names
                )
        for role in enabled:
            password = role_passwords[role]
            _probe_accept(
                probe_connection,
                names.database,
                role,
                password,
                server,
                names.diagnostics_subnet,
            )
            for db in others:
                _probe_reject(
                    probe_connection,
                    db,
                    role,
                    password,
                    names.diagnostics_subnet,
                )
            if diagnostics_connection is not None:
                if role == names.reader:
                    _probe_accept(
                        diagnostics_connection,
                        names.database,
                        role,
                        password,
                        server,
                        names.diagnostics_subnet,
                        diag=True,
                    )
                else:
                    _probe_reject(
                        diagnostics_connection,
                        names.database,
                        role,
                        password,
                        names.diagnostics_subnet,
                        diag=True,
                    )
                for db in others:
                    _probe_reject(
                        diagnostics_connection,
                        db,
                        role,
                        password,
                        names.diagnostics_subnet,
                        diag=True,
                    )
        verify_hba(conn, names)
        if stamp != _reload_stamp(conn):
            raise ControlError("CONTROL_HBA_RELOADED_DURING_PROBE")
        if write_restore_proof is not None:
            # 強制終了やCOMMIT応答喪失でも、先に検査済み証跡が残る。
            write_restore_proof(restore_proof)
        with conn.transaction():
            for role in enabled:
                original, staged = windows[role]
                if conn.execute(
                    "SELECT clock_timestamp()<%s::timestamptz", (staged,)
                ).fetchone() != (True,):
                    raise ControlError("CONTROL_HBA_PROBE_WINDOW_EXPIRED")
                expiry = original
                if restore_proof is not None:
                    expiry = conn.execute(
                        "SELECT least(%s::timestamptz,clock_timestamp() "
                        "+ interval '15 minutes')::text",
                        (original,),
                    ).fetchone()[0]
                _set_role_login(conn, role, True, expiry)
    except BaseException as exc:
        try:
            with conn.transaction():
                for role in enabled:
                    _set_role_login(conn, role, False, windows[role][0])
        except BaseException:
            code = (
                "CONTROL_RESTORE_READER_OUTCOME_UNVERIFIED"
                if restore_proof is not None
                else "CONTROL_HBA_ROLLBACK_UNVERIFIED"
            )
            raise ControlError(code) from None
        if not isinstance(exc, Exception):
            raise
        if isinstance(exc, ControlError):
            raise
        raise ControlError("CONTROL_HBA_ACTIVE_UNVERIFIED") from None


def apply_migration(conn: Any, names: ControlNames) -> bool:
    """移行専用ロールで、チェックサム付きSQLを一度だけ適用する。"""
    code = MIGRATION.read_bytes()
    digest = hashlib.sha256(code).hexdigest()
    with conn.transaction():
        if conn.execute(
            "SELECT current_database(),current_user"
        ).fetchone() != (names.database, names.migrator):
            raise ControlError("CONTROL_MIGRATION_WRONG_TARGET")
        conn.execute(
            "SELECT pg_catalog.pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,)
        )
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        conn.execute("CREATE SCHEMA IF NOT EXISTS cdc_control")
        if conn.execute(
            "SELECT pg_catalog.pg_get_userbyid(nspowner) "
            "FROM pg_catalog.pg_namespace WHERE nspname='cdc_control'"
        ).fetchone() != (names.migrator,):
            raise ControlError("CONTROL_MIGRATION_SCHEMA_OWNER")
        conn.execute("REVOKE ALL ON SCHEMA cdc_control FROM PUBLIC")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS cdc_control.schema_migrations ("
            "version integer PRIMARY KEY, checksum text NOT NULL "
            "CHECK (checksum ~ '^[0-9a-f]{64}$'), "
            "applied_at timestamptz NOT NULL DEFAULT statement_timestamp())"
        )
        existing = conn.execute(
            "SELECT version,checksum FROM cdc_control.schema_migrations "
            "ORDER BY version"
        ).fetchall()
        if existing and existing != [(1, digest)]:
            raise ControlError("CONTROL_MIGRATION_HISTORY_MISMATCH")
        if not existing:
            conn.execute(code.decode("utf-8"))
            conn.execute(
                "INSERT INTO cdc_control.schema_migrations (version,checksum) "
                "VALUES (1,%s)",
                (digest,),
            )
        app, reader = quote(names.app), quote(names.reader)
        conn.execute(f"REVOKE ALL ON SCHEMA cdc_control FROM {app}, {reader}")
        conn.execute(f"GRANT USAGE ON SCHEMA cdc_control TO {app}, {reader}")
        for table, permissions in _TABLE_PRIVILEGES.items():
            target = f"{SCHEMA}.{table}"
            conn.execute(
                f"REVOKE ALL ON TABLE {target} FROM PUBLIC, {app}, {reader}"
            )
            conn.execute(f"GRANT {permissions} ON TABLE {target} TO {app}")
            conn.execute(f"GRANT SELECT ON TABLE {target} TO {reader}")
        sequence = "cdc_control.cdc_failures_failure_id_seq"
        conn.execute(
            f"REVOKE ALL ON SEQUENCE {sequence} FROM PUBLIC,{app},{reader}"
        )
        conn.execute(f"GRANT USAGE ON SEQUENCE {sequence} TO {app}")
        conn.execute(f"GRANT SELECT ON SEQUENCE {sequence} TO {reader}")
        return not existing


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "render-hba",
            "bootstrap",
            "activate-logins",
            "activate-restore-reader",
            "migrate",
        ),
    )
    defaults = ControlNames()
    for name in ("database", "migrator", "app", "reader"):
        parser.add_argument("--" + name, default=getattr(defaults, name))
    parser.add_argument("--host", default="catalog-db")
    parser.add_argument("--diagnostics-subnet")
    parser.add_argument("--diagnostics-host")
    parser.add_argument("--reserved-subnet", action="append", default=[])
    parser.add_argument("--restore-target", action="store_true")
    parser.add_argument("--restore-archive", type=Path)
    parser.add_argument("--restore-receipt", type=Path)
    parser.add_argument("--restore-target-proof", type=Path)
    parser.add_argument(
        "--restore-completed-proof",
        type=Path,
        help=(
            "私有完了証跡を先に保存。完全一致する既存証跡のみ再利用可。"
            "復元readerの新規接続は最大15分。再試行はNOLOGIN確認後。"
        ),
    )
    parser.add_argument("--confirm-archive-sha256")
    parser.add_argument("--migrator-only", action="store_true")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--maintenance-database", default="postgres")
    parser.add_argument("--maintenance-role")
    parser.add_argument("--sslmode", choices=("disable", "verify-full"))
    parser.add_argument("--sslrootcert")
    return parser


def main() -> int:
    """管理操作を明示選択し、生のドライバエラーは出さない。"""
    args = _parser().parse_args()
    try:
        restored_arguments = (
            args.restore_archive,
            args.restore_receipt,
            args.restore_target_proof,
            args.restore_completed_proof,
            args.confirm_archive_sha256,
        )
        if (
            args.action == "activate-restore-reader"
            and not all(restored_arguments)
        ) or (
            args.action != "activate-restore-reader"
            and any(restored_arguments)
        ):
            raise ControlError("CONTROL_RESTORE_PROOF_UNVERIFIED")
        names = ControlNames(
            args.database, args.migrator, args.app, args.reader
        )
        if args.action == "render-hba":
            print(
                render_hba(
                    names, occupied_subnets=tuple(args.reserved_subnet)
                ),
                end="",
            )
            return 0
        if (
            args.sslmode not in ("disable", "verify-full")
            or (
                args.sslmode == "disable"
                and (args.host != "catalog-db" or args.sslrootcert)
            )
            or (args.sslmode == "verify-full" and not args.sslrootcert)
        ):
            raise ControlError("CONTROL_ADMIN_SSL_MODE_REQUIRED")
        privileged = args.action in (
            "bootstrap",
            "activate-logins",
            "activate-restore-reader",
        )
        if privileged and (
            not args.maintenance_role
            or args.maintenance_role in names.roles
            or args.maintenance_database == names.database
        ):
            raise ControlError("CONTROL_BOOTSTRAP_ADMIN_REQUIRED")
        if not sys.stdin.isatty():
            raise ControlError("CONTROL_ADMIN_TERMINAL_REQUIRED")
        import psycopg

        params = {
            "host": args.host,
            "port": args.port,
            "sslmode": args.sslmode,
            "connect_timeout": 5,
            "dbname": (
                args.maintenance_database if privileged else names.database
            ),
            "user": (args.maintenance_role if privileged else names.migrator),
            "password": getpass.getpass("PostgreSQLパスワード: "),
            "autocommit": privileged,
        }
        if args.sslrootcert:
            params["sslrootcert"] = args.sslrootcert
        with psycopg.connect(**params) as conn:
            if args.action == "bootstrap":
                bootstrap(
                    conn,
                    names,
                    restore_target=args.restore_target,
                    occupied_subnets=tuple(args.reserved_subnet),
                )
            elif args.action in ("activate-logins", "activate-restore-reader"):
                restore_reader = args.action == "activate-restore-reader"
                if restore_reader and (
                    args.migrator_only or args.diagnostics_host
                ):
                    raise ControlError("CONTROL_RESTORED_BOUNDARY_UNVERIFIED")
                if bool(args.diagnostics_host) != bool(
                    names.diagnostics_subnet
                ):
                    raise ControlError("CONTROL_DIAGNOSTICS_PROBE_REQUIRED")
                if (
                    args.sslmode == "disable"
                    and args.diagnostics_host
                    and args.diagnostics_host != "catalog-db-control-admin"
                ):
                    raise ControlError("CONTROL_DIAGNOSTICS_PROBE_REQUIRED")

                def factory(host: str) -> _Connection:
                    def connect(
                        database: str, role: str, password: str
                    ) -> Any:
                        return psycopg.connect(
                            **{
                                **params,
                                "host": host,
                                "dbname": database,
                                "user": role,
                                "password": password,
                            }
                        )

                    return connect

                proof = None
                publish = None
                if restore_reader:
                    from infra.cdc_control.backup import (
                        BackupReceipt,
                        RestoreTarget,
                    )
                    from infra.cdc_control.backup_cli import _read
                    from infra.cdc_control.reconcile import (
                        approved_restore,
                        write_completed,
                    )

                    proof = approved_restore(
                        names,
                        args.restore_archive,
                        _read(args.restore_receipt, BackupReceipt),
                        _read(args.restore_target_proof, RestoreTarget),
                        args.confirm_archive_sha256,
                    )

                    def publish(value):
                        write_completed(args.restore_completed_proof, value)

                    roles = (names.reader,)
                else:
                    roles = (
                        (names.migrator,)
                        if args.migrator_only
                        else names.roles
                    )

                def restored_connection():
                    return psycopg.connect(
                        **{**params, "dbname": names.database}
                    )

                passwords = {
                    role: getpass.getpass(f"{role} の準備済みパスワード: ")
                    for role in roles
                }
                activate_logins(
                    conn,
                    names,
                    probe_connection=factory(args.host),
                    role_passwords=passwords,
                    diagnostics_connection=(
                        factory(args.diagnostics_host)
                        if args.diagnostics_host
                        else None
                    ),
                    migrator_only=args.migrator_only,
                    occupied_subnets=tuple(args.reserved_subnet),
                    restored_target_connection=(
                        restored_connection if restore_reader else None
                    ),
                    restore_proof=proof,
                    write_restore_proof=publish,
                )
            else:
                apply_migration(conn, names)
        if args.action == "activate-restore-reader":
            print("CONTROL_RESTORE_READER_WINDOW_READY_MAX_15_MINUTES")
        else:
            print("CDC制御DBの処理が完了しました。")
        return 0
    except KeyboardInterrupt:
        print("CONTROL_ADMIN_INTERRUPTED")
        return 130
    except ControlError as exc:
        print(exc.code)
        return 1
    except Exception:
        print("CONTROL_ADMIN_FAILED")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
