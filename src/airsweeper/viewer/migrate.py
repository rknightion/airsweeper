"""Checksummed PostgreSQL migrations. Each writer upgrades only the schemas it owns.

Names, not just numbers, are unique: files from different branches can arrive out of order.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import shutil
from collections.abc import Collection
from contextlib import AsyncExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import psycopg
from psycopg import AsyncConnection, Connection, sql

from airsweeper.config import ConfigError

if TYPE_CHECKING:
    from airsweeper.viewer.settings import Settings

# Existing callers iterate SCHEMAS with the viewer edit role, never the loader role.
SCHEMAS = {"edit": "viewer", "derived": "viewer_derived"}
_ALL = {**SCHEMAS, "radio": "radio", "control": "control"}
_LEDGER = "0081_checksum-ledger"
_BASE = Path(__file__).parents[1]
_RADIO = ("search", "replica", "event_keys", "embedding", "transcripts", "copy_marks")
_COPY_MARKS = """SELECT EXISTS(SELECT FROM pg_trigger
    WHERE tgrelid=to_regclass('radio.call') AND tgname='encrypted_copy'
    AND tgfoid=to_regprocedure('radio.encrypted_copy_call()') AND tgenabled IN ('A','O')
    AND tgtype=4 AND tgnewtable='arrived')
    AND to_regprocedure('radio.encrypted_copy_mark(bigint[])') IS NOT NULL
    AND (SELECT count(*) FROM pg_attribute WHERE attrelid=to_regclass('radio.encrypted_copy')
        AND NOT attisdropped AND attname IN ('recording','event_key','status','mp3','encrypted','marked'))=6"""
_MISSING_MARKS = (
    "missing call copy marks or trigger; restore the database before loading or serving"
)
_CALL_MIGRATION = "0100_call-observations"
_RELOAD_CALLS = "unsupported radio call layout; reload calls into a new database"
# Check the validated predicate, not only its name. This avoids a table scan
# on every writer batch and also works for the read-only readiness probe.
_CALL_LAYOUT = """SELECT (SELECT count(*) FROM pg_attribute
    WHERE attrelid=to_regclass('radio.call') AND NOT attisdropped AND NOT atthasdef
    AND attnotnull=(attname='restricted') AND (
        (attname IN ('observed_encrypted','observed_available','restricted') AND atttypid='boolean'::regtype)
        OR (attname='historical_reason' AND atttypid='text'::regtype)))=4
    AND EXISTS(SELECT FROM pg_constraint WHERE conrelid=to_regclass('radio.call')
        AND conname='call_observations' AND contype='c' AND convalidated AND conenforced
        AND pg_get_expr(conbin,conrelid)=
        '(((historical_reason IS NULL) AND (observed_encrypted IS NOT NULL) AND (observed_available IS NOT NULL)) '
        'OR ((historical_reason IS NOT NULL) AND (historical_reason = ''accepted_without_observations''::text) '
        'AND (observed_encrypted IS NULL) AND (observed_available IS NULL)))')"""
# ADD COLUMN IF NOT EXISTS can succeed even if an earlier queue created a
# column with the wrong type. A search-only installation has no queue at all.
_LAST_LOADED = """SELECT to_regclass('radio.harvest_job') IS NULL OR EXISTS(
    SELECT FROM pg_attribute WHERE attrelid=to_regclass('radio.harvest_job')
    AND attname='last_loaded' AND NOT attisdropped AND NOT attnotnull AND NOT atthasdef
    AND atttypid='timestamptz'::regtype AND atttypmod=-1)"""
_QUEUE_CONFLICT = "check radio.harvest_job.last_loaded before loading or serving"
_FOLDER = Path(__file__).with_name("sql")
_LOCK = 319000401
_LOADER_LOCK = 119323301
# Only additive changes reviewed for rolling upgrades. Never run arbitrary pending
# files on start: some older migrations need a reload or an offline index build.
_ONLINE = {
    "radio": {
        "0105_last-loaded": "39d7c8bbaa288d0fc49e2dc7ea7f5b84eea86e104ed36911dea4179e95a143c4",
        "0106_copy-mark-audio": "9cdee570eecb34a454388e999b2d8eb024f8de0111de743737361b620ab03e7f",
        "0107_party-network-scopes": "6d2d17bfffb3c96b000035e692e236d06cbce8a1f245e5d7486d734f2d5eb9e4",
    },
    "edit": {
        "0112_scoped-party-names": "8dfe65d360778cd25d979c5ee28d80faaf3946b39ffdb30e8b22658bdefb03ba",
    },
    "derived": {
        "0108_unknown-shape": "2027b15e52219383da7b8f87d34dde295ca29f81dfdeb3a768fc96b12ef5d531",
        "0109_refresh-directories": "2cf6f697b8349e9198589991c2b45174dc5687e1b723602e66328cca5efcb272",
        "0110_archive-totals": "05030e1791ad5ad1b1c9929735f46edf5f480140f1909ccb474b6519aabcdcb4",
        "0111_identity-network": "1a0e5c05ed700bdaf59eed38babf40ef35e701fe1da8b39e1448db68017973a9",
    },
}


def lock(conn: Connection) -> None:
    conn.execute("SET LOCAL lock_timeout='10s'")
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))


def _scripts(group: str) -> dict[str, bytes]:
    """Hash exactly the bytes we run, including each input of the radio baseline."""
    files = {_LEDGER: _FOLDER / f"{_LEDGER}.sql"}
    if group == "radio":
        for name in _RADIO:
            files[f"0081_{name}"] = _BASE / f"listen_{name}.sql"
    numbered = {path.stem: path for path in sorted((_FOLDER / group).glob("*.sql"))}
    if (not numbered and group != "control") or files.keys() & numbered.keys():
        raise ValueError(f"missing or duplicate migrations for {_ALL[group]}")
    if group == "radio" and "0081_radio-baseline" not in numbered:
        raise ValueError("missing radio baseline")
    try:
        return {name: path.read_bytes() for name, path in (files | numbered).items()}
    except OSError as error:
        raise ValueError(f"cannot read migrations for {_ALL[group]}") from error


def _checksums(scripts: dict[str, bytes]) -> dict[str, str]:
    return {name: hashlib.sha256(body).hexdigest() for name, body in scripts.items()}


def _history(schema: str) -> sql.Composed:
    return sql.SQL("SELECT name,checksum FROM {}.migration").format(sql.Identifier(schema))


def _empty_template(conn: Connection, tables: set[str]) -> bool:
    # The pre-indexed template is the one supported state before the first import.
    # No other tables, not even a version marker from an older release, may be present.
    if tables != {
        "protocol",
        "decoder",
        "recording",
        "batch",
        "event",
        "document",
        "embedding",
        "party",
        "event_party",
        "call",
        "position",
        "measurement",
        "signal_group",
        "signal_shape",
        "activity_hour",
    }:
        return False
    marker = conn.execute("SELECT obj_description('radio.event'::regclass,'pg_class')").fetchone()
    if marker != ("0081 empty search template",):
        return False
    return all(
        conn.execute(
            sql.SQL("SELECT EXISTS(TABLE radio.{})").format(sql.Identifier(table))
        ).fetchone()
        == (False,)
        for table in tables
    )


def _new_schema(conn: Connection, schema: str) -> bool:
    """Refuse untracked data. Return whether the empty search template is already installed."""
    tables = {
        row[0]
        for row in conn.execute(
            """SELECT relname FROM pg_class WHERE relnamespace=to_regnamespace(%s)
        AND relkind IN ('r','p','v','m','f')""",
            (schema,),
        )
    }
    if schema == "radio":
        # Queue seeding can precede the first load. The queue has its own writer.
        tables -= {
            "harvest_plan",
            "harvest_control",
            "harvest_transcript",
            "harvest_job",
            "harvest_scan",
            "harvest_pass",
            "harvest_move",
            "harvest_selection",
            "harvest_winner",
        }
        if _empty_template(conn, tables):
            return True
    if tables:
        raise ValueError(
            f"unsupported {schema} schema without migration history; use a new database"
        )
    return False


def _checked_history(conn: Connection, schema: str, expected: dict[str, str]) -> dict[str, str]:
    try:
        done = dict(conn.execute(_history(schema)).fetchall())
    except psycopg.errors.UndefinedColumn as error:
        raise ValueError(f"unsupported {schema} migration history; use a new database") from error
    _validate_history(schema, expected, done)
    return done


class UnknownMigration(ValueError):
    """The database records a migration absent from this release."""


class ChecksumMismatch(ValueError):
    """An installed migration differs from its recorded checksum."""


class ManualUpgradeRequired(ValueError):
    """The pending changes are not approved for automatic startup."""


def _validate_history(schema: str, expected: dict[str, str], done: dict[str, str]) -> None:
    if not done.keys() <= expected.keys():
        raise UnknownMigration(f"missing migration for {schema}; check the installed release")
    if _LEDGER not in done:
        raise ValueError(f"missing migration for {schema}; check the installed release")
    if any(expected[name] != checksum for name, checksum in done.items()):
        raise ChecksumMismatch(f"migration checksum mismatch for {schema}")


def _insert(schema: str) -> sql.Composed:
    return sql.SQL("INSERT INTO {}.migration(name,checksum) VALUES(%s,%s)").format(
        sql.Identifier(schema)
    )


def _record(conn: Connection, schema: str, name: str, checksum: str) -> None:
    conn.execute(_insert(schema), (name, checksum))


def apply(conn: Connection, group: str, only: Collection[str] | None = None) -> list[str]:
    """Run the files of one group that have not run yet, inside the caller's transaction."""
    schema = _ALL[group]
    scripts = _scripts(group)
    expected = _checksums(scripts)
    conn.execute("SET LOCAL lock_timeout='10s'")
    if conn.execute("SELECT to_regnamespace(%s)", (schema,)).fetchone() == (None,):
        if group not in SCHEMAS:
            raise ValueError(f"prepare the {schema} schema first")
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    conn.execute("SELECT set_config('search_path',%s,true)", (f"{schema},public",))
    if conn.execute("SELECT current_schema()").fetchone() != (schema,):
        raise ValueError(f"cannot use the {schema} schema")
    template = False
    if conn.execute("SELECT to_regclass(%s)", (f"{schema}.migration",)).fetchone() == (None,):
        template = _new_schema(conn, schema)
        conn.execute(scripts[_LEDGER], prepare=False)
        _record(conn, schema, _LEDGER, expected[_LEDGER])
    done = _checked_history(conn, schema, expected)
    if group == "radio" and "0081_radio-baseline" in done:
        if "0081_copy_marks" not in done:
            raise ValueError(_MISSING_MARKS)
        _restore_signal_columns(conn, scripts["0081_radio-baseline"])
    fresh = [name for name in scripts if name not in done and (only is None or name in only)]
    for name in fresh:
        if not (template and name == "0081_search"):
            try:
                conn.execute(scripts[name], prepare=False)
            except psycopg.errors.RaiseException as error:
                if group == "radio" and name == _CALL_MIGRATION:
                    raise ValueError(_RELOAD_CALLS) from error
                raise
        _record(conn, schema, name, expected[name])
    if group == "radio" and (only is None or _CALL_MIGRATION in done or _CALL_MIGRATION in fresh):
        require_copy_marks(conn)
    return fresh


def _restore_signal_columns(conn: Connection, baseline: bytes) -> None:
    """A previous harvest loader can leave a tracked replica in its calls-only layout."""
    row = conn.execute("""SELECT count(*) FROM pg_attribute
        WHERE attrelid=to_regclass('radio.signal_shape') AND NOT attisdropped
        AND attname IN ('occupied_hz','line_hz','layout','evidence')""").fetchone()
    if row == (4,):
        return
    if row == (0,) and conn.execute("""SELECT to_regclass('radio.harvest_source') IS NOT NULL
        AND NOT EXISTS(SELECT FROM pg_attribute WHERE attrelid=to_regclass('radio.harvest_source')
            AND attname='loader' AND NOT attisdropped)""").fetchone() == (True,):
        # Only the column DDL needs replaying. The final COMMENT clears the
        # empty template marker on first install, before event can be a view.
        conn.execute(baseline.removesuffix(b"COMMENT ON TABLE event IS NULL;\n"), prepare=False)
        return
    raise ValueError("unsupported radio signal layout; use a new database")


def initialise_radio(conn: Connection) -> None:
    """The loader owns radio and, when provisioned, the separate control schema."""
    conn.execute("SET LOCAL lock_timeout='10s'")
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (_LOADER_LOCK,))
    if conn.execute("SELECT to_regnamespace('control')").fetchone() != (None,):
        apply(conn, "control")
    apply(conn, "radio")
    if conn.execute(_LAST_LOADED).fetchone() != (True,):
        raise ValueError(_QUEUE_CONFLICT)


class UntrackedCopy(ValueError):
    """No reliable history and not a recognised empty search template."""


# PostgreSQL 18 catalogues from the released search SQL. Include the definitions,
# not OIDs, storage paths or owners. A name list or a comment cannot prove the layout.
_TEMPLATE_LAYOUT = """WITH objects AS (
    SELECT * FROM pg_class WHERE relnamespace='radio'::regnamespace
), definitions AS (
    SELECT json_build_array('relation',relname,relkind,relpersistence,relrowsecurity,
        relhassubclass,relispartition,relhasrules)::text AS entry FROM objects
    UNION ALL SELECT json_build_array('column',relname,attnum,attname,
        format_type(atttypid,atttypmod),attnotnull,attidentity,attgenerated,
        pg_get_expr(adbin,adrelid))::text FROM objects c JOIN pg_attribute ON attrelid=c.oid
        LEFT JOIN pg_attrdef ON adrelid=c.oid AND adnum=attnum WHERE attnum>0
    UNION ALL SELECT json_build_array('constraint',relname,conname,pg_get_constraintdef(k.oid),
        convalidated,conenforced)::text FROM objects c JOIN pg_constraint k ON conrelid=c.oid
    UNION ALL SELECT json_build_array('index',pg_get_indexdef(indexrelid),indisvalid)::text
        FROM objects c JOIN pg_index ON indrelid=c.oid
    UNION ALL SELECT json_build_array('enum',typname,enumlabel,enumsortorder)::text
        FROM pg_type JOIN pg_enum ON enumtypid=pg_type.oid WHERE typnamespace='radio'::regnamespace
    UNION ALL SELECT json_build_array('trigger',relname,tgname,tgenabled)::text
        FROM objects c JOIN pg_trigger ON tgrelid=c.oid WHERE NOT tgisinternal
    UNION ALL SELECT json_build_array('function',proname)::text FROM pg_proc
        WHERE pronamespace='radio'::regnamespace
) SELECT string_agg(entry, E'\\n' ORDER BY entry COLLATE "C") FROM definitions"""


async def _check_space(volume: Path) -> None:
    if (
        not await asyncio.to_thread(volume.is_dir)
        or (await asyncio.to_thread(shutil.disk_usage, volume)).free < 1024**3
    ):
        raise ValueError("check database volume space")


async def _template_baseline(owner: AsyncConnection) -> set[str]:
    """Recognise only the released search tables with optional indexes and replica metadata."""
    query = """SELECT relname FROM pg_class WHERE relnamespace='radio'::regnamespace
        AND relkind='r' ORDER BY relname"""
    tables = await (await owner.execute(query)).fetchall()
    if not tables:
        raise UntrackedCopy
    # Exclude inserts between the emptiness check and installation, including
    # writers that predate our advisory locks. Readers can still finish.
    await owner.execute(
        sql.SQL("LOCK TABLE {} IN SHARE MODE").format(
            sql.SQL(",").join(sql.Identifier("radio", name) for (name,) in tables)
        )
    )
    layout = await (await owner.execute(_TEMPLATE_LAYOUT)).fetchone()
    if not layout or not layout[0] or await (await owner.execute(query)).fetchall() != tables:
        raise UntrackedCopy
    digest = hashlib.sha256(layout[0].encode()).hexdigest()
    if digest not in {
        "fd0d9c6090444822fdff927372bd7738e37340c757444c83c6fe27b00e11c53e",  # search
        "61e7cca5c40d7d68ed20639840a26ae21749971986b75e145249648d115f752b",  # with indexes
        "edded425956b873007aacf3d076536ec202cda7c45b7232cfca4eb450b8c3b88",  # replica
        "16ba40e78bf239e41301283cb154e721004678b2cd12269e77c358ad46503df5",  # both
    }:
        raise UntrackedCopy
    installed = {"0081_search"}
    await owner.execute("SET LOCAL row_security=off")
    for (name,) in tables:
        if name == "search_version":
            if await (
                await owner.execute("SELECT version FROM radio.search_version")
            ).fetchall() != [(1,)]:
                raise UntrackedCopy
            installed.add("0081_replica")
        else:
            rows = await owner.execute(
                sql.SQL("SELECT FROM radio.{} LIMIT 1").format(sql.Identifier(name))
            )
            if await rows.fetchone() is not None:
                raise UntrackedCopy

    return installed


async def _start_template(owner: AsyncConnection, reader: str, volume: Path) -> bool:
    await owner.execute("SET LOCAL lock_timeout='10s'")
    installed = await _template_baseline(owner)
    await _check_space(volume)
    scripts = await asyncio.to_thread(_scripts, "radio")
    expected = _checksums(scripts)
    # Pin the reviewed empty install through 0104. Later files need the same
    # explicit approval as a tracked upgrade, even on a verified empty copy.
    baseline = "".join(
        name + checksum
        for name, checksum in expected.items()
        if _ONLINE["radio"].get(name) != checksum
    )
    if (
        hashlib.sha256(baseline.encode()).hexdigest()
        != "3cc26de54baf8c60b49a9d32a57abcdd7cfcdc0a4eb50f1bc1004c14350f5bd6"
    ):
        raise ManualUpgradeRequired("manual upgrade required")
    await owner.execute("SET LOCAL search_path=radio,public")
    if await (await owner.execute("SELECT current_schema()")).fetchone() != ("radio",):
        raise ValueError("cannot use the radio schema")
    # As in apply(), do not replay CREATE TABLE on the verified baseline.
    for name, body in scripts.items():
        if name not in installed:
            await owner.execute(body, prepare=False)
        await owner.execute(_insert("radio"), (name, expected[name]))
    await _verify_radio(owner)
    grants = await owner.execute(
        """SELECT has_schema_privilege(%s,'radio','USAGE') AND
        bool_and(has_table_privilege(%s,oid,'SELECT')) FROM pg_class
        WHERE relnamespace='radio'::regnamespace AND relkind IN ('r','p','v')""",
        (reader, reader),
    )
    if await grants.fetchone() != (True,):
        raise ValueError("check default reader grants")
    return True


async def _check_role(conn: AsyncConnection) -> None:
    await conn.execute("SET LOCAL search_path=pg_catalog")
    role = await conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user")
    if await role.fetchone() != (False,):
        raise ValueError("use a non-superuser upgrade role")


async def _upgrade_lock(conn: AsyncConnection) -> int:
    await _check_role(conn)
    await conn.execute("SET LOCAL lock_timeout='5min'")
    for key in (_LOADER_LOCK, _LOCK):
        await conn.execute("SELECT pg_advisory_xact_lock(%s)", (key,))
    # Verify the physical database even when a server hosts several copies.
    probe = secrets.randbits(63)
    await conn.execute("SELECT pg_advisory_xact_lock(%s)", (probe,))
    return probe


async def _check_target(writer: AsyncConnection, service: AsyncConnection, probe: int) -> None:
    lock = await service.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (probe,))
    if service.info.user == writer.info.user or await lock.fetchone() != (False,):
        raise ValueError("check the upgrade connection")


type _StartupScript = tuple[str, str, str, bytes]


async def _pending_startup(
    reader: AsyncConnection, *, editing: bool
) -> tuple[list[_StartupScript], list[_StartupScript]]:
    await reader.execute("SET LOCAL search_path=pg_catalog")
    await reader.execute("SET LOCAL lock_timeout='10s'")
    loader: list[_StartupScript] = []
    viewer: list[_StartupScript] = []
    installed = set()
    for group, schema in _ALL.items():
        namespace = await reader.execute("SELECT to_regnamespace(%s)", (schema,))
        if await namespace.fetchone() == (None,):
            if group == "radio" or (group in SCHEMAS and editing):
                raise ValueError("prepare the database first")
            continue
        installed.add(schema)
        scripts = await asyncio.to_thread(_scripts, group)
        expected = _checksums(scripts)
        done = dict(await (await reader.execute(_history(schema))).fetchall())
        _validate_history(schema, expected, done)
        pending = viewer if group in SCHEMAS else loader
        for name, checksum in expected.items():
            if name not in done:
                if _ONLINE.get(group, {}).get(name) != checksum:
                    raise ManualUpgradeRequired("manual upgrade required")
                pending.append((schema, name, checksum, scripts[name]))
    await _verify_radio(reader)
    await _verify_viewer(reader, installed)
    return loader, viewer


async def _apply_startup(
    conn: AsyncConnection, pending: list[_StartupScript], volume: Path
) -> None:
    if pending:
        await _check_space(volume)
    # Run exactly the checked, schema-qualified bytes with only pg_catalog on the path.
    await conn.execute("SET LOCAL lock_timeout='10s'")
    for schema, name, checksum, body in pending:
        await conn.execute(body, prepare=False)
        await conn.execute(_insert(schema), (name, checksum))


async def upgrade(owner: AsyncConnection, settings: Settings, volume: Path) -> bool:
    """Check every ledger and upgrade each writer's own schemas before serving."""
    probe = await _upgrade_lock(owner)
    state = await owner.execute("""SELECT to_regnamespace('radio') IS NOT NULL,
        to_regclass('radio.migration') IS NULL, to_regnamespace('control') IS NULL
        AND to_regnamespace('viewer') IS NULL AND to_regnamespace('viewer_derived') IS NULL""")
    row = await state.fetchone()
    assert row
    radio, untracked, standalone = row
    if radio and untracked:
        if not standalone or settings.edit_dsn:
            raise UntrackedCopy
        async with await AsyncConnection.connect(settings.read_dsn, connect_timeout=5) as reader:
            await _check_target(owner, reader, probe)
            return await _start_template(owner, reader.info.user, volume)
    async with AsyncExitStack() as connections:
        reader = await connections.enter_async_context(
            await AsyncConnection.connect(settings.read_dsn, connect_timeout=5)
        )
        await _check_target(owner, reader, probe)
        loader, viewer = await _pending_startup(reader, editing=bool(settings.edit_dsn))
        await reader.rollback()  # Release read locks before either writer runs DDL.
        editor = None
        if settings.edit_dsn:
            editor = await connections.enter_async_context(
                await AsyncConnection.connect(settings.edit_dsn, connect_timeout=5)
            )
            await _check_target(owner, editor, probe)
            if viewer:
                await _check_role(editor)
            await editor.execute("SET LOCAL lock_timeout='10s'")
            await _verify_viewer(editor, SCHEMAS.values())
            await editor.rollback()
        elif viewer:
            raise ManualUpgradeRequired("manual upgrade required")
        await _apply_startup(owner, loader, volume)
        if await (await owner.execute(_LAST_LOADED)).fetchone() != (True,):
            raise ValueError(_QUEUE_CONFLICT)
        if not viewer:
            return bool(loader)

        # The next writer owns different tables. Release the first transaction,
        # then check again under both locks: a concurrent start may have finished.
        assert editor is not None
        await owner.commit()
        probe = await _upgrade_lock(editor)
        await _check_target(editor, reader, probe)
        still_loader, viewer = await _pending_startup(reader, editing=True)
        await reader.rollback()
        if still_loader:
            raise ManualUpgradeRequired("manual upgrade required")
        await _apply_startup(editor, viewer, volume)
        return bool(loader or viewer)


def require_call_layout(conn: Connection) -> None:
    """Check the source columns before working on an already installed copy."""
    if conn.execute(_CALL_LAYOUT).fetchone() != (True,):
        raise ValueError(_RELOAD_CALLS)


def require_copy_marks(conn: Connection) -> None:
    """Never recreate a missing ledger: an empty one cannot restore past decisions."""
    if conn.execute(_COPY_MARKS).fetchone() != (True,):
        raise ValueError(_MISSING_MARKS)
    require_call_layout(conn)


type Scope = Literal["reader", "editor", "loader"]


async def verify(
    conn: AsyncConnection, *, editing: bool, allow_detached: bool = False, scope: Scope = "reader"
) -> bool:
    """Check installed files and report whether the search schema is present."""
    # A search-only installation needs no viewer tables. Check optional groups as soon
    # as they have a ledger, even when this particular viewer has no edit connection.
    rows = await conn.execute("""SELECT nspname FROM pg_namespace n WHERE nspname IN ('radio','control')
        OR EXISTS(SELECT FROM pg_class WHERE relnamespace=n.oid AND (relname='migration'
            OR nspname='viewer' AND relname='edit'
            OR nspname='viewer_derived' AND relname='loaded'))""")
    installed = {schema for (schema,) in await rows.fetchall()}
    groups = [
        group
        for group, schema in _ALL.items()
        # Only a completely absent schema counts as detached during a rebuild.
        # A replacement must have its own valid ledger from the first read.
        if (group == "radio" and not allow_detached)
        or schema in installed
        or (editing and group in SCHEMAS)
    ]
    # Only the reader has a grant on the control ledger. After a restore, the
    # editor can see its own schema before the reader receives the new grants.
    if scope == "editor":
        groups = [group for group in groups if group != "control"]
    elif scope == "loader":
        groups = [group for group in groups if group not in SCHEMAS]
    expected = await asyncio.to_thread(_installed_checksums, groups)
    for schema, checksums in expected.items():
        done = dict(await (await conn.execute(_history(schema))).fetchall())
        if done != checksums:
            raise ValueError(f"incomplete or changed migrations for {schema}")
    # Also resolve the core columns: a ledger alone cannot serve a page after a partial restore.
    if "radio" in expected:
        await _verify_radio(conn)
    await _verify_viewer(conn, expected)
    return "radio" in expected


async def _verify_viewer(conn: AsyncConnection, schemas: Collection[str]) -> None:
    if "viewer" in schemas:
        await conn.execute("SELECT item,value FROM viewer.edit LIMIT 0")
    if "viewer_derived" in schemas:
        await conn.execute("SELECT step,recording FROM viewer_derived.loaded LIMIT 0")


async def _verify_radio(conn: AsyncConnection) -> None:
    if await (await conn.execute(_COPY_MARKS)).fetchone() != (True,):
        raise ValueError(_MISSING_MARKS)
    if await (await conn.execute(_CALL_LAYOUT)).fetchone() != (True,):
        raise ValueError(_RELOAD_CALLS)
    await conn.execute("SELECT event_key,event_key_bytes,recording_id FROM radio.event LIMIT 0")
    await conn.execute("SELECT occupied_hz,line_hz,layout,evidence FROM radio.signal_shape LIMIT 0")


def _installed_checksums(groups: list[str]) -> dict[str, dict[str, str]]:
    return {_ALL[group]: _checksums(_scripts(group)) for group in groups}


def _let_read(conn: Connection, reader: str) -> None:
    """The pages show edits through the reading connection."""
    for schema in SCHEMAS.values():
        if conn.execute("SELECT to_regnamespace(%s)", (schema,)).fetchone() == (None,):
            continue
        for text in (
            "GRANT USAGE ON SCHEMA {0} TO {1}",
            "GRANT SELECT ON ALL TABLES IN SCHEMA {0} TO {1}",
        ):
            conn.execute(sql.SQL(text).format(sql.Identifier(schema), sql.Identifier(reader)))


def _checked_reader(settings: Settings) -> str:
    """Check the loader's schemas with the read role before changing either viewer schema."""
    with psycopg.connect(settings.read_dsn, connect_timeout=5) as conn:
        reader = conn.info.user
        # An empty restore destination is fine. Never upgrade the viewer alongside
        # an incompatible loader database, or ask the editor to repair it.
        conn.execute("SET LOCAL lock_timeout='10s'")
        for schema in ("radio", "control"):
            if conn.execute("SELECT to_regclass(%s)", (f"{schema}.migration",)).fetchone() == (
                None,
            ):
                _new_schema(conn, schema)
            else:
                expected = _checksums(_scripts(schema))
                if _checked_history(conn, schema, expected) != expected:
                    raise ValueError(f"run the loader to upgrade {schema} first")
                if schema == "radio":
                    require_copy_marks(conn)
    return reader


def finish(conn: Connection, reader: str) -> list[str]:
    """Upgrade and grant access inside the caller's locked edit transaction."""
    ran = [name for group in SCHEMAS for name in apply(conn, group)]
    if reader != conn.info.user:
        _let_read(conn, reader)
    return ran


def migrate(settings: Settings) -> list[str]:
    """Bring both schemas up to date in one transaction. Return the files that ran."""
    reader = _checked_reader(settings)
    with psycopg.connect(settings.edit_dsn, connect_timeout=5) as conn:
        lock(conn)
        return finish(conn, reader)


def command(settings: Settings, action: str, path: Path | None) -> str:
    """Run "airsweeper viewer ACTION". Return what to print."""
    if not settings.edit_dsn:
        raise ConfigError(f"viewer {action} needs edit_dsn_file")
    try:
        return _run(settings, action, path)
    except psycopg.Error as error:
        # The driver's own text can hold host names and values.
        raise ValueError(f"the database did not allow this ({type(error).__name__})") from error


def _run(settings: Settings, action: str, path: Path | None) -> str:
    from airsweeper.viewer.edits import backup

    if action == "waveforms":
        import asyncio

        from airsweeper.viewer.waveforms import rebuild

        return asyncio.run(rebuild(settings))
    if action == "migrate":
        ran = migrate(settings)
        return f"added {', '.join(ran)}" if ran else "the viewer's tables are up to date"
    if path is None:
        raise ConfigError(f"viewer {action} needs a {'folder' if action == 'backup' else 'file'}")
    if action == "backup":
        return f"wrote {backup.write(settings.edit_dsn, path)}"
    if action == "import-suggestions":
        from airsweeper.viewer.edits import suggestions

        return suggestions.load(settings.edit_dsn, path)
    rows = backup.restore(settings.edit_dsn, path, reader=_checked_reader(settings))
    return f"restored {rows} rows"
