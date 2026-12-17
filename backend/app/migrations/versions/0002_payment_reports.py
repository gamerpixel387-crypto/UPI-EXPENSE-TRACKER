"""payment reports"""

import sqlalchemy as sa
from alembic import op

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('payment_reports',
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('client_id', sa.String(length=64), nullable=False),
    sa.Column('transaction_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['transaction_id'], ['transactions.id'], name=op.f('fk_payment_reports_transaction_id'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_payment_reports_user_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', 'client_id', name=op.f('pk_payment_reports'))
    )
    with op.batch_alter_table('payment_reports', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_payment_reports_transaction_id'), ['transaction_id'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('payment_reports', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_payment_reports_transaction_id'))

    op.drop_table('payment_reports')
