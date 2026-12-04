"""agent_turns.feedback_note_ct (decision Q40; wave 3, lane W0).

Revision ID: 0006_agent_turn_feedback_note
Revises: 0005_row_version

The optional "What's missing?" text a user gives with a thumbs down. It is free text, so it
is encrypted like `user_message_ct`: the column holds AES-GCM ciphertext (nullable until
lane W-F's use case writes one). Added in place, so no encrypted byte of an existing turn is
touched. Idempotent: a ledger that `create_all` already gave the column is left alone.
"""

import sqlalchemy as sa
from alembic import op

revision = "0006_agent_turn_feedback_note"
down_revision = "0005_row_version"
branch_labels = None
depends_on = None


def _columns(inspector: sa.Inspector) -> set[str]:
    return {c["name"] for c in inspector.get_columns("agent_turns")}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "agent_turns" in inspector.get_table_names() and "feedback_note_ct" not in _columns(
        inspector
    ):
        op.add_column("agent_turns", sa.Column("feedback_note_ct", sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "agent_turns" in inspector.get_table_names() and "feedback_note_ct" in _columns(inspector):
        op.drop_column("agent_turns", "feedback_note_ct")
