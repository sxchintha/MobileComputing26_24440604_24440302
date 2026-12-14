"""use protocol command types

Revision ID: 0cf8a703f634
Revises: 906649c40945
Create Date: 2026-12-02 19:09:07.259868

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0cf8a703f634'
down_revision: Union[str, Sequence[str], None] = '906649c40945'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Written by hand: autogenerate does not detect changes to check constraints.
RENAMED_TYPES = {'unlock': 'UNLOCK', 'lock': 'LOCK', 'alarm_on': 'SIREN_ON', 'alarm_off': 'SIREN_OFF'}


def replace_check(column: str, values: list[str]) -> None:
    allowed = ", ".join(f"'{v}'" for v in values)
    op.create_check_constraint(op.f(f'ck_commands_{column}'), 'commands', f'{column} IN ({allowed})')


def rename_types(names: dict[str, str]) -> None:
    for old, new in names.items():
        op.execute(f"UPDATE commands SET type = '{new}' WHERE type = '{old}'")


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_constraint(op.f('ck_commands_type'), 'commands', type_='check')
    op.drop_constraint(op.f('ck_commands_ack_status'), 'commands', type_='check')
    rename_types(RENAMED_TYPES)
    replace_check('type', [*RENAMED_TYPES.values(), 'LOCK_WHEN_STOPPED', 'RELEASE', 'CONFIG_UPDATE'])
    replace_check('ack_status', ['ok', 'expired', 'duplicate', 'bad_sig', 'rejected_frozen', 'rejected'])


def downgrade() -> None:
    """Downgrade schema. Fails, changing nothing, if rows use values the old schema lacks."""
    op.drop_constraint(op.f('ck_commands_type'), 'commands', type_='check')
    op.drop_constraint(op.f('ck_commands_ack_status'), 'commands', type_='check')
    rename_types({new: old for old, new in RENAMED_TYPES.items()})
    replace_check('type', list(RENAMED_TYPES))
    replace_check('ack_status', ['ok', 'expired', 'duplicate', 'bad_sig'])
