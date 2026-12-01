"""consum din stoc

Revision ID: c3f8a1b6d502
Revises: b7c1d9e4a210
Create Date: 2026-12-01 18:00:00

"""
from alembic import op
import sqlalchemy as sa


revision = 'c3f8a1b6d502'
down_revision = 'b7c1d9e4a210'
branch_labels = None
depends_on = None

TYPES = "type IN ('receipt','receipt_cancel','consumption','consumption_cancel')"


def upgrade():
    op.create_table(
        'consumptions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('product_id', sa.Integer(), nullable=False),
        sa.Column('quantity', sa.Numeric(precision=12, scale=3), nullable=False),
        sa.Column('reason', sa.String(length=255), nullable=False),
        sa.Column('submit_token', sa.String(length=32), nullable=False),
        sa.Column('created_by_id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('cancelled_at', sa.DateTime(), nullable=True),
        sa.Column('cancelled_by_id', sa.Integer(), nullable=True),
        sa.Column('cancel_reason', sa.String(length=255), nullable=True),
        sa.CheckConstraint('quantity > 0', name=op.f('ck_consumptions_quantity')),
        sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_consumptions_product_id_products')),
        sa.ForeignKeyConstraint(['created_by_id'], ['users.id'], name=op.f('fk_consumptions_created_by_id_users')),
        sa.ForeignKeyConstraint(['cancelled_by_id'], ['users.id'], name=op.f('fk_consumptions_cancelled_by_id_users')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_consumptions')),
        sa.UniqueConstraint('submit_token', name=op.f('uq_consumptions_submit_token')),
    )
    op.create_index(op.f('ix_consumptions_product_id'), 'consumptions', ['product_id'])

    op.add_column('stock_movements', sa.Column('consumption_id', sa.Integer(), nullable=True))
    op.alter_column('stock_movements', 'receipt_line_id', existing_type=sa.Integer(), nullable=True)
    op.create_foreign_key(op.f('fk_stock_movements_consumption_id_consumptions'), 'stock_movements',
                          'consumptions', ['consumption_id'], ['id'])
    op.create_unique_constraint(op.f('uq_stock_movements_consumption_id'), 'stock_movements',
                                ['consumption_id', 'type'])
    op.drop_constraint(op.f('ck_stock_movements_type'), 'stock_movements', type_='check')
    op.create_check_constraint(op.f('ck_stock_movements_type'), 'stock_movements', TYPES)
    op.create_check_constraint(op.f('ck_stock_movements_source'), 'stock_movements',
                               '(receipt_line_id IS NULL) <> (consumption_id IS NULL)')


def downgrade():
    # Atenție: consumurile se pierd.
    op.execute('DELETE FROM stock_movements WHERE consumption_id IS NOT NULL')
    op.drop_constraint(op.f('ck_stock_movements_source'), 'stock_movements', type_='check')
    op.drop_constraint(op.f('ck_stock_movements_type'), 'stock_movements', type_='check')
    op.create_check_constraint(op.f('ck_stock_movements_type'), 'stock_movements',
                               "type IN ('receipt','receipt_cancel')")
    op.drop_constraint(op.f('fk_stock_movements_consumption_id_consumptions'), 'stock_movements',
                       type_='foreignkey')
    op.drop_constraint(op.f('uq_stock_movements_consumption_id'), 'stock_movements', type_='unique')
    op.drop_column('stock_movements', 'consumption_id')
    op.alter_column('stock_movements', 'receipt_line_id', existing_type=sa.Integer(), nullable=False)
    op.drop_table('consumptions')
