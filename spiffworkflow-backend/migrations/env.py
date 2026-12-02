import logging
import re

from alembic import context
from flask import current_app
from sqlalchemy import event

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# No fileConfig here: create_app already set up logging, and fileConfig would replace our handler and disable our loggers.
logger = logging.getLogger('alembic.env')


def get_engine():
    try:
        # this works with Flask-SQLAlchemy<3 and Alchemical
        return current_app.extensions['migrate'].db.get_engine()
    except TypeError:
        # this works with Flask-SQLAlchemy>=3
        return current_app.extensions['migrate'].db.engine


def get_engine_url():
    try:
        return get_engine().url.render_as_string(hide_password=False).replace(
            '%', '%%')
    except AttributeError:
        return str(get_engine().url).replace('%', '%%')


# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata
config.set_main_option('sqlalchemy.url', get_engine_url())
target_db = current_app.extensions['migrate'].db

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def get_metadata():
    if hasattr(target_db, 'metadatas'):
        return target_db.metadatas[None]
    return target_db.metadata


def run_migrations_offline():
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url, target_metadata=get_metadata(), literal_binds=True
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """

    # this callback is used to prevent an auto-migration from being generated
    # when there are no changes to the schema
    # reference: http://alembic.zzzcomputing.com/en/latest/cookbook.html
    def process_revision_directives(context, revision, directives):
        if getattr(config.cmd_opts, 'autogenerate', False):
            script = directives[0]
            if script.upgrade_ops.is_empty():
                directives[:] = []
                logger.info('No changes in schema detected.')

    connectable = get_engine()

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=get_metadata(),
            process_revision_directives=process_revision_directives,
            **current_app.extensions['migrate'].configure_args
        )

        apply_migration_lock_timeout(connection)
        with context.begin_transaction():
            context.run_migrations()


def apply_migration_lock_timeout(connection):
    """Fail fast instead of queueing behind a long transaction.

    A DDL statement that waits for a lock also blocks every query that arrives on that table
    after it, so a long wait is an outage. With a lock timeout the migration fails instead, and
    can be retried. The value is a whole number of ms, s or min (500ms, 5s, 2min); a bare number
    is seconds, and 0 turns the timeout off.

    Postgres: SET LOCAL keeps the setting off pgbouncer's shared server connections, so it is
    applied at the start of every transaction on this connection. That includes the transaction
    alembic opens again after an autocommit_block, which would otherwise run without a timeout.
    Inside an autocommit_block it is skipped, so CREATE INDEX CONCURRENTLY is not limited by it.

    MySQL: lock_wait_timeout (whole seconds) bounds the metadata lock that DDL waits for. Its
    default is a year. It is set for this session only; the migration connection connects
    straight to MySQL.
    """
    configured = current_app.config.get('SPIFFWORKFLOW_BACKEND_DATABASE_MIGRATION_LOCK_TIMEOUT')
    lock_timeout = '5s' if configured is None or str(configured).strip() == '' else str(configured).strip()
    match = re.fullmatch(r'(\d+)\s*(ms|s|min)?', lock_timeout)
    if match is None:
        raise ValueError(
            f'Invalid SPIFFWORKFLOW_BACKEND_DATABASE_MIGRATION_LOCK_TIMEOUT: {lock_timeout!r}. '
            "Use a whole number of ms, s or min, such as '5s'."
        )
    milliseconds = int(match.group(1)) * {None: 1000, 'ms': 1, 's': 1000, 'min': 60000}[match.group(2)]
    if milliseconds == 0:
        return

    if connection.dialect.name == 'postgresql':

        def set_local_lock_timeout(conn):
            # autocommit_block switches the connection with execution_options; get_isolation_level()
            # would still report the server's READ COMMITTED there.
            if conn.get_execution_options().get('isolation_level') != 'AUTOCOMMIT':
                conn.exec_driver_sql(f"SET LOCAL lock_timeout = '{milliseconds}ms'")

        # the connection is new and not in a transaction yet, so this covers every transaction on it.
        event.listen(connection, 'begin', set_local_lock_timeout)
    elif connection.dialect.name == 'mysql':
        connection.exec_driver_sql(f'SET SESSION lock_wait_timeout = {max(1, -(-milliseconds // 1000))}')


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
