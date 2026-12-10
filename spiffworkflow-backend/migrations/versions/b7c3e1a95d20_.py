"""schedule cycle timer start events from the process model files

Revision ID: b7c3e1a95d20
Revises: f08d8d852581
Create Date: 2026-12-10 12:00:00

process_model_cycle is renamed process_model_schedule. It keeps one row per process model with a cycle timer
start event, in step with the model files when the process model caches refresh, and a background job starts each
run. Before this, each completed run created the next one, starting from a manual start.

Scheduled runs are started as the system user (spiff_system_user), not as whoever last started the model, so
permissions they need, such as running privileged scripts, must be granted to that user in the permissions yaml.

Existing rows have an empty bpmn_timer_expression, so the next cache refresh (at boot) computes their next run from
the model files. cycle_count becomes max_runs (null, not -1, for a timer that repeats forever) and
duration_in_seconds becomes interval_in_seconds. Duplicate rows for one process model, which the old design could
leave, are deleted (the newest is kept) so that process_model_identifier can be unique.
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "b7c3e1a95d20"
down_revision = "f08d8d852581"
branch_labels = None
depends_on = None


def upgrade():
    # The derived table lets MySQL delete from the table the subquery reads.
    op.execute(
        "delete from process_model_cycle where id not in ("
        "select id from (select max(id) as id from process_model_cycle group by process_model_identifier) as newest)"
    )
    with op.batch_alter_table("process_model_cycle", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_process_model_cycle_process_model_identifier"))
    op.rename_table("process_model_cycle", "process_model_schedule")
    with op.batch_alter_table("process_model_schedule", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_process_model_schedule_process_model_identifier"), ["process_model_identifier"], unique=True
        )
        batch_op.add_column(sa.Column("bpmn_timer_expression", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("timer_start_at_in_seconds", sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column("next_run_at_in_seconds", sa.BigInteger(), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_process_model_schedule_next_run_at_in_seconds"), ["next_run_at_in_seconds"], unique=False
        )
        batch_op.drop_column("current_cycle")
        batch_op.alter_column("cycle_count", new_column_name="max_runs", existing_type=sa.Integer(), existing_nullable=True)
        batch_op.alter_column(
            "duration_in_seconds", new_column_name="interval_in_seconds", existing_type=sa.Integer(), existing_nullable=True
        )
        # 64-bit, so they work after January 2038.
        batch_op.alter_column("created_at_in_seconds", type_=sa.BigInteger(), existing_type=sa.Integer(), existing_nullable=True)
        batch_op.alter_column("updated_at_in_seconds", type_=sa.BigInteger(), existing_type=sa.Integer(), existing_nullable=True)
    # A timer that repeats forever had cycle_count -1; max_runs is null for it.
    op.execute("update process_model_schedule set max_runs = null where max_runs = -1")


def downgrade():
    op.execute("update process_model_schedule set max_runs = -1 where max_runs is null")
    with op.batch_alter_table("process_model_schedule", schema=None) as batch_op:
        batch_op.alter_column("created_at_in_seconds", type_=sa.Integer(), existing_type=sa.BigInteger(), existing_nullable=True)
        batch_op.alter_column("updated_at_in_seconds", type_=sa.Integer(), existing_type=sa.BigInteger(), existing_nullable=True)
        batch_op.alter_column(
            "interval_in_seconds", new_column_name="duration_in_seconds", existing_type=sa.Integer(), existing_nullable=True
        )
        batch_op.alter_column("max_runs", new_column_name="cycle_count", existing_type=sa.Integer(), existing_nullable=True)
    with op.batch_alter_table("process_model_schedule", schema=None) as batch_op:
        batch_op.add_column(sa.Column("current_cycle", sa.Integer(), nullable=True))
    # The old code compares current_cycle with cycle_count, so it must not be null.
    op.execute("update process_model_schedule set current_cycle = 0")
    with op.batch_alter_table("process_model_schedule", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_process_model_schedule_next_run_at_in_seconds"))
        batch_op.drop_index(batch_op.f("ix_process_model_schedule_process_model_identifier"))
        batch_op.drop_column("next_run_at_in_seconds")
        batch_op.drop_column("timer_start_at_in_seconds")
        batch_op.drop_column("bpmn_timer_expression")
    op.rename_table("process_model_schedule", "process_model_cycle")
    with op.batch_alter_table("process_model_cycle", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_process_model_cycle_process_model_identifier"), ["process_model_identifier"], unique=False
        )
