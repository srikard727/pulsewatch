"""Create the outage incident table."""
from alembic import op
import sqlalchemy as sa

revision = "0002_incidents"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "incidents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "monitor_id", sa.Integer(),
            sa.ForeignKey("monitors.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.String(200), nullable=False),
        sa.CheckConstraint("resolved_at IS NULL OR resolved_at >= started_at"),
    )
    op.create_index("ix_incidents_monitor_id", "incidents", ["monitor_id"])
    active = sa.text("resolved_at IS NULL")
    op.create_index(
        "uq_active_incident", "incidents", ["monitor_id"], unique=True,
        postgresql_where=active, sqlite_where=active,
    )


def downgrade():
    op.drop_index("uq_active_incident", table_name="incidents")
    op.drop_index("ix_incidents_monitor_id", table_name="incidents")
    op.drop_table("incidents")
