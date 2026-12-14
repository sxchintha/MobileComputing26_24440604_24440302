"""commands.alert_id: the alert a SIREN_OFF or RELEASE belongs to

Revision ID: c7d2e4a91b05
Revises: b1f8115138e4
Create Date: 2026-12-15 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'c7d2e4a91b05'
down_revision: Union[str, Sequence[str], None] = 'b1f8115138e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('commands', sa.Column('alert_id', sa.Integer(), nullable=True))
    op.create_foreign_key(op.f('fk_commands_alert_id_alerts'), 'commands', 'alerts', ['alert_id'], ['id'])


def downgrade() -> None:
    op.drop_constraint(op.f('fk_commands_alert_id_alerts'), 'commands', type_='foreignkey')
    op.drop_column('commands', 'alert_id')
