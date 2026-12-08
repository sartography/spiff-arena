"""compare permission_target.uri exactly on mysql

Revision ID: f08d8d852581
Revises: 598be0007947
Create Date: 2026-12-08 12:00:00

Permissions are now matched exactly in python, but on mysql permission_target.uri used the
table's collation, which by default ignores case and accents. Looking up a target and the
unique index then treated /process-models/team:Foo/* and /process-models/team:foo/* as the
same row, so the second one was stored against the first one's uri.

utf8mb4_0900_bin compares code points, like the python matcher. It is NO PAD, so trailing
spaces count too; utf8mb4_bin is PAD SPACE and would still treat "/x" and "/x " as the same
target. It needs mysql 8.0.17 or newer. postgres and sqlite already compare exactly, so
nothing changes there.

Assignments stored against the wrong spelling before this migration are fixed the next time
permissions are refreshed from the permissions yaml: the right target is created and the old
assignment is removed because it is no longer in the yaml.

Downgrade fails if the table now has uris that differ only in case, accents or trailing spaces, since the
unique index would treat them as duplicates again.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql


# revision identifiers, used by Alembic.
revision = 'f08d8d852581'
down_revision = '598be0007947'
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name != 'mysql':
        return
    with op.batch_alter_table('permission_target', schema=None) as batch_op:
        batch_op.alter_column(
            'uri',
            existing_type=sa.String(length=255),
            type_=mysql.VARCHAR(length=255, charset='utf8mb4', collation='utf8mb4_0900_bin'),
            existing_nullable=False,
            nullable=False,
        )


def downgrade():
    if op.get_bind().dialect.name != 'mysql':
        return
    # without an explicit collation the column goes back to the table default
    with op.batch_alter_table('permission_target', schema=None) as batch_op:
        batch_op.alter_column(
            'uri',
            existing_type=mysql.VARCHAR(length=255, charset='utf8mb4', collation='utf8mb4_0900_bin'),
            type_=sa.String(length=255),
            existing_nullable=False,
            nullable=False,
        )
