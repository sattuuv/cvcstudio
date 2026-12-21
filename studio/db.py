"""Persistent records for ClipVault Studio, defined once with SQLAlchemy Core.

The same table definitions serve both supported backends: PostgreSQL when
``DATABASE_URL`` points at a server, otherwise a local SQLite file.  Column
names, widths, defaults, indexes and delete behaviour are part of the stored
data contract -- existing databases must keep opening unchanged, so this
module describes the schema rather than migrating it.
"""

from __future__ import annotations

import time

import sqlalchemy as sa

from . import config

__all__ = [
    "engine", "meta", "users", "sessions", "usage", "email_ok",
    "email_tokens", "feedback", "notices", "admin_log", "init", "now",
]

_SQLITE = config.DATABASE_URL.startswith("sqlite")


def _make_engine() -> sa.Engine:
    """Build the engine, tuning only the parts that differ per backend."""
    options: dict = {"future": True, "pool_size": 20, "max_overflow": 40}
    if _SQLITE:
        # A local file needs no liveness probe, but writers may have to queue
        # briefly behind one another.
        options["pool_pre_ping"] = False
        options["connect_args"] = {"timeout": 30}
    else:
        # Server connections can be dropped while idle; check before use.
        options["pool_pre_ping"] = True
    return sa.create_engine(config.DATABASE_URL, **options)


engine = _make_engine()

if _SQLITE:
    @sa.event.listens_for(engine, "connect")
    def _tune_sqlite_connection(dbapi_connection, _record) -> None:
        # WAL keeps readers moving while a write is in flight; NORMAL sync
        # survives an application crash without an fsync on every commit;
        # the busy timeout matches the connect timeout above.
        cursor = dbapi_connection.cursor()
        try:
            for pragma in ("journal_mode=WAL", "synchronous=NORMAL",
                           "busy_timeout=30000"):
                cursor.execute(f"PRAGMA {pragma}")
        finally:
            cursor.close()


meta = sa.MetaData()


def _table(name: str, *columns_and_indexes) -> sa.Table:
    return sa.Table(name, meta, *columns_and_indexes)


def _id_column() -> sa.Column:
    return sa.Column("id", sa.Integer, primary_key=True, autoincrement=True)


def _owner_column(*, ondelete: str = "CASCADE", nullable: bool = False) -> sa.Column:
    return sa.Column(
        "user_id", sa.String(40),
        sa.ForeignKey("users.id", ondelete=ondelete), nullable=nullable,
    )


# Accounts.  ``email`` is stored lower-case; ``password_hash`` stays empty for
# accounts that only ever sign in through Google (``google_sub``).
users = _table(
    "users",
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("email", sa.String(254), nullable=False, unique=True),
    sa.Column("name", sa.String(120), nullable=False, server_default=""),
    sa.Column("password_hash", sa.String(300)),
    sa.Column("google_sub", sa.String(64), unique=True),
    sa.Column("is_admin", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("disabled", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("last_seen", sa.Float),
)

# Sign-in sessions.  Only the sha256 of the cookie is stored, never the
# cookie itself, so a leaked database cannot be replayed as a login.
sessions = _table(
    "sessions",
    sa.Column("token_hash", sa.String(64), primary_key=True),
    sa.Column("user_id", sa.String(40),
              sa.ForeignKey("users.id", ondelete="CASCADE"),
              nullable=False, index=True),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("expires_at", sa.Float, nullable=False),
    sa.Column("ip", sa.String(64)),
    sa.Column("agent", sa.String(300)),
)

# One row per AI call, for the usage page and per-user accounting.
usage = _table(
    "usage",
    _id_column(),
    _owner_column(),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column("tokens_in", sa.Integer, nullable=False, server_default="0"),
    sa.Column("tokens_out", sa.Integer, nullable=False, server_default="0"),
    sa.Column("purpose", sa.String(60), nullable=False),
    sa.Column("creator", sa.String(80)),
    sa.Column("place", sa.String(200)),
    sa.Index("usage_user_t", "user_id", "t"),
)

# Addresses proven to belong to the account.  The reserved ``_existing`` row
# marks that accounts predating verification have been accounted for.
email_ok = _table(
    "email_ok",
    sa.Column("user_id", sa.String(40), primary_key=True),
    sa.Column("verified_at", sa.Float, nullable=False),
)

# One-time emailed links (verify / reset); again only the hash is stored.
email_tokens = _table(
    "email_tokens",
    sa.Column("token_hash", sa.String(64), primary_key=True),
    sa.Column("user_id", sa.String(40),
              sa.ForeignKey("users.id", ondelete="CASCADE"),
              nullable=False, index=True),
    sa.Column("purpose", sa.String(10), nullable=False),
    sa.Column("expires_at", sa.Float, nullable=False),
    sa.Column("used_at", sa.Float),
)

# Bug reports and ideas, triaged by admins.  Kept (with the author blanked)
# when an account is deleted, hence SET NULL rather than CASCADE.
feedback = _table(
    "feedback",
    _id_column(),
    _owner_column(ondelete="SET NULL", nullable=True),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("kind", sa.String(10), nullable=False),  # bug | idea | other
    sa.Column("message", sa.Text, nullable=False),
    sa.Column("page", sa.String(200), nullable=False, server_default=""),
    sa.Column("context", sa.String(1000), nullable=False, server_default=""),
    sa.Column("status", sa.String(10), nullable=False,
              server_default="new", index=True),  # new | seen | done
    sa.Column("updated_at", sa.Float, nullable=False),
)

# The notification bell.  ``ref`` is set when a notice must be sent only once.
notices = _table(
    "notices",
    _id_column(),
    _owner_column(),
    sa.Column("t", sa.Float, nullable=False),
    # live | clips | post | account | feedback
    sa.Column("kind", sa.String(20), nullable=False),
    sa.Column("title", sa.String(160), nullable=False),
    sa.Column("body", sa.String(400), nullable=False, server_default=""),
    sa.Column("link", sa.String(200), nullable=False, server_default=""),
    sa.Column("ref", sa.String(80)),
    sa.Column("read_at", sa.Float),
    sa.Index("notices_user_t", "user_id", "t"),
)

# Append-only record of admin actions (disable/enable/delete/role changes).
admin_log = _table(
    "admin_log",
    _id_column(),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("admin_id", sa.String(40), nullable=False),
    sa.Column("action", sa.String(30), nullable=False),
    sa.Column("target_id", sa.String(40)),
    sa.Column("detail", sa.String(300), nullable=False, server_default=""),
)


def init() -> None:
    """Create any missing tables; existing tables are left as they are."""
    meta.create_all(engine)


def now() -> float:
    """Current time as epoch seconds, the unit every ``*_at``/``t`` column uses."""
    return time.time()
