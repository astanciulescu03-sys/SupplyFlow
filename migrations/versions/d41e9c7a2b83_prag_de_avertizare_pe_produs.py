"""prag de avertizare pe produs

Revision ID: d41e9c7a2b83
Revises: c3f8a1b6d502
Create Date: 2026-12-01 20:00:00

"""
from alembic import op
import sqlalchemy as sa


revision = 'd41e9c7a2b83'
down_revision = 'c3f8a1b6d502'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('products', sa.Column('min_stock', sa.Numeric(precision=12, scale=3), nullable=True))
    op.create_check_constraint(op.f('ck_products_min_stock'), 'products', 'min_stock >= 0')


def downgrade():
    op.drop_constraint(op.f('ck_products_min_stock'), 'products', type_='check')
    op.drop_column('products', 'min_stock')
