"""sign in resends"""

import sqlalchemy as sa
from alembic import op

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('otp_challenges', schema=None) as batch_op:
        batch_op.add_column(sa.Column('request_id', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('verify_id', sa.String(length=64), nullable=True))



def downgrade() -> None:
    with op.batch_alter_table('otp_challenges', schema=None) as batch_op:
        batch_op.drop_column('verify_id')
        batch_op.drop_column('request_id')

