"""Index due-monitor selection and cursor-based history lookups."""
from alembic import op

revision = "0003_query_indexes"
down_revision = "0002_incidents"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_monitors_next_check", "monitors", ["next_check"])
    # The leading monitor_id column also supports monitor-only lookups.
    op.create_index("ix_checks_monitor_id_id", "checks", ["monitor_id", "id"])
    op.create_index("ix_incidents_monitor_id_id", "incidents", ["monitor_id", "id"])
    op.drop_index("ix_checks_monitor_id", table_name="checks")
    op.drop_index("ix_incidents_monitor_id", table_name="incidents")


def downgrade():
    op.create_index("ix_checks_monitor_id", "checks", ["monitor_id"])
    op.create_index("ix_incidents_monitor_id", "incidents", ["monitor_id"])
    op.drop_index("ix_checks_monitor_id_id", table_name="checks")
    op.drop_index("ix_incidents_monitor_id_id", table_name="incidents")
    op.drop_index("ix_monitors_next_check", table_name="monitors")
