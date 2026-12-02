"""add process_instance.guid (tasks#4)

Revision ID: 598be0007947
Revises: de58bb78800e
Create Date: 2026-12-01 11:59:45

Zero-downtime shape, since some envs have millions of process_instance rows
and old app containers keep serving while this runs:
- the column is nullable with no server default, so adding it only changes
  table metadata and old code that does not set it keeps inserting fine.
- the unique index is built without blocking writes: CONCURRENTLY on postgres
  (which cannot run in a transaction), online DDL on mysql.
- existing rows are not backfilled here. new rows get a guid from the model default.
- it can be rerun after failing partway (for example on the lock timeout set in
  env.py, or a CONCURRENTLY build that left an invalid index behind).
- run one migrator at a time. the ADD COLUMN commits before the index build, so a
  second migrator starting during the build sees the column and skips the ALTER
  (taking the table lock again would make every query wait behind the build), and
  it fails instead of treating the build in progress as a failed one.
- guid is TEXT on postgres on purpose: there a length limit costs the same and buys
  nothing. it holds a uuid4 string, 36 characters.
- downgrade drops every guid; any id that was handed out stops resolving.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '598be0007947'
down_revision = 'de58bb78800e'
branch_labels = None
depends_on = None

INDEX_NAME = 'ix_process_instance_guid'


class IndexBuildInProgressError(Exception):
    # not RuntimeError: flask-migrate catches that and only logs it, so the message would not show.
    pass


def upgrade():
    bind = op.get_bind()
    dialect = bind.dialect.name

    if dialect == 'postgresql':
        # ALTER TABLE takes its exclusive lock even when IF NOT EXISTS ends up skipping it.
        if not _has_column(bind):
            op.execute('ALTER TABLE process_instance ADD COLUMN guid TEXT')
        with op.get_context().autocommit_block():
            if _postgres_index_build_in_progress(bind):
                raise IndexBuildInProgressError(
                    f'another session is building {INDEX_NAME} right now. '
                    'wait for that migration to finish, then run the upgrade again.'
                )
            if _postgres_index_is_invalid(bind):
                op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {INDEX_NAME}')
            op.execute(f'CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {INDEX_NAME} ON process_instance (guid)')
        return

    if not _has_column(bind):
        with op.batch_alter_table('process_instance', schema=None) as batch_op:
            batch_op.add_column(sa.Column('guid', sa.String(length=36), nullable=True))
    if not _has_index(bind):
        if dialect == 'mysql':
            op.execute(f'ALTER TABLE process_instance ADD UNIQUE INDEX {INDEX_NAME} (guid), ALGORITHM=INPLACE, LOCK=NONE')
        else:
            op.create_index(INDEX_NAME, 'process_instance', ['guid'], unique=True)


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        # dropping the column drops its index too, in the same short lock, under the lock timeout.
        if _has_column(bind):
            op.execute('ALTER TABLE process_instance DROP COLUMN guid')
        return

    if _has_index(bind):
        op.drop_index(INDEX_NAME, table_name='process_instance')
    if _has_column(bind):
        with op.batch_alter_table('process_instance', schema=None) as batch_op:
            batch_op.drop_column('guid')


def _has_column(bind):
    return 'guid' in [column['name'] for column in sa.inspect(bind).get_columns('process_instance')]


def _has_index(bind):
    return INDEX_NAME in [index['name'] for index in sa.inspect(bind).get_indexes('process_instance')]


def _postgres_index_build_in_progress(bind):
    """An index that CREATE INDEX CONCURRENTLY is still building is also marked invalid.

    pg_stat_progress_create_index shows other sessions' rows to the role that owns them. Building an
    index needs ownership of the table, so another migrator is the same role (or a superuser).
    """
    return bool(
        bind.execute(
            sa.text(
                'SELECT 1 FROM pg_stat_progress_create_index p JOIN pg_class c ON c.oid = p.index_relid '
                'WHERE c.relname = :name AND p.pid <> pg_backend_pid()'
            ),
            {'name': INDEX_NAME},
        ).scalar()
    )


def _postgres_index_is_invalid(bind):
    return bool(
        bind.execute(
            sa.text(
                'SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid '
                'WHERE c.relname = :name AND NOT i.indisvalid'
            ),
            {'name': INDEX_NAME},
        ).scalar()
    )
