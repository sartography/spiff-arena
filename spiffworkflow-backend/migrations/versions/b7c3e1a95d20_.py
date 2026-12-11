"""schedule cycle timer start events from the process model files

Revision ID: b7c3e1a95d20
Revises: f08d8d852581
Create Date: 2026-12-10 12:00:00

Adds process_model_schedule: one row per process model whose primary process has a cycle timer start event, kept
in step with the model files when the process model caches refresh. A background job starts each run. Before this,
each completed run created the next one, starting from a manual start, using process_model_cycle.

The table starts empty; the cache refresh at boot fills it from the model files. process_model_cycle is left as it
is, so a backend still on the previous version (during a rolling deploy, or after a rollback) keeps working. A later
release drops it.

Scheduled runs are started as the system user (spiff_system_user), not as whoever last started the model, so
permissions they need, such as running privileged scripts, must be granted to that user in the permissions yaml.
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "b7c3e1a95d20"
down_revision = "f08d8d852581"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "process_model_schedule",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("process_model_identifier", sa.String(length=255), nullable=False),
        sa.Column("bpmn_timer_expression", sa.Text(), nullable=True),
        sa.Column("max_runs", sa.Integer(), nullable=True),
        # The time columns are 64-bit, so they work after January 2038.
        sa.Column("timer_start_at_in_seconds", sa.BigInteger(), nullable=True),
        sa.Column("interval_in_seconds", sa.Integer(), nullable=True),
        sa.Column("next_run_at_in_seconds", sa.BigInteger(), nullable=True),
        sa.Column("updated_at_in_seconds", sa.BigInteger(), nullable=True),
        sa.Column("created_at_in_seconds", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("process_model_schedule", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_process_model_schedule_process_model_identifier"), ["process_model_identifier"], unique=True
        )
        batch_op.create_index(
            batch_op.f("ix_process_model_schedule_next_run_at_in_seconds"), ["next_run_at_in_seconds"], unique=False
        )


def downgrade():
    with op.batch_alter_table("process_model_schedule", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_process_model_schedule_next_run_at_in_seconds"))
        batch_op.drop_index(batch_op.f("ix_process_model_schedule_process_model_identifier"))
    op.drop_table("process_model_schedule")
