"""notificari activabile pe cont si trimitere la cateva ore

Revision ID: b7c1d9e4a210
Revises: 142253315702
Create Date: 2026-12-01 12:00:00

"""
from alembic import op
import sqlalchemy as sa


revision = 'b7c1d9e4a210'
down_revision = '142253315702'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('users', sa.Column('email_notifications', sa.Boolean(), nullable=False,
                                     server_default=sa.false()))
    op.add_column('notification_log', sa.Column('slot', sa.Integer(), nullable=False, server_default='0'))
    # Întâi cea nouă: cheia externă pe user_id are mereu nevoie de un index.
    op.create_unique_constraint('uq_notification_log_user_slot', 'notification_log',
                                ['user_id', 'digest_date', 'slot'])
    op.drop_constraint('uq_notification_log_user_id', 'notification_log', type_='unique')


def downgrade():
    # Rămâne un singur rând pe utilizator și zi, cel mai nou.
    op.execute(
        'DELETE older FROM notification_log AS older JOIN notification_log AS newer '
        'ON older.user_id = newer.user_id AND older.digest_date = newer.digest_date AND older.id < newer.id'
    )
    op.create_unique_constraint('uq_notification_log_user_id', 'notification_log',
                                ['user_id', 'digest_date'])
    op.drop_constraint('uq_notification_log_user_slot', 'notification_log', type_='unique')
    op.drop_column('notification_log', 'slot')
    op.drop_column('users', 'email_notifications')
