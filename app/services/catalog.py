from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import DeliveryType, Product, ProductSource, StockItem
from app.services.crypto_box import encrypt_text
from app.storebat import StoreBatClient


async def get_product(session: AsyncSession, product_id: int) -> Optional[Product]:
    result = await session.execute(
        select(Product)
        .where(Product.id == product_id)
        .options(selectinload(Product.bulk_prices), selectinload(Product.stock_items))
    )
    return result.scalar_one_or_none()


async def list_visible_products(
    session: AsyncSession,
    *,
    category: str | None = None,
    search: str | None = None,
    hide_out_of_stock: bool | None = None,
) -> list[Product]:
    from app.config import get_settings

    stmt = (
        select(Product)
        .where(Product.visible.is_(True))
        .options(selectinload(Product.bulk_prices), selectinload(Product.stock_items))
        .order_by(Product.id.desc())
    )
    if category:
        stmt = stmt.where(Product.category == category)
    if search:
        stmt = stmt.where(Product.name.like(f"%{search}%"))
    result = await session.execute(stmt)
    products = list(result.scalars().all())
    hide = (
        hide_out_of_stock
        if hide_out_of_stock is not None
        else get_settings().hide_out_of_stock
    )
    if hide:
        filtered: list[Product] = []
        for p in products:
            if await available_stock(p) > 0:
                filtered.append(p)
        return filtered
    return products


async def list_categories(session: AsyncSession) -> list[str]:
    result = await session.execute(
        select(Product.category)
        .where(Product.visible.is_(True), Product.category.is_not(None))
        .distinct()
    )
    return sorted({c for (c,) in result.all() if c})


async def available_stock(product: Product) -> int:
    if product.source == ProductSource.STOREBAT:
        return max(0, product.stock)
    if product.delivery_type == DeliveryType.MANUAL:
        return max(product.stock, 999) if product.stock <= 0 else product.stock
    unused = [s for s in (product.stock_items or []) if not s.used]
    if unused:
        return len(unused)
    return max(0, product.stock)


async def sync_storebat_products(
    session: AsyncSession,
    client: StoreBatClient,
) -> tuple[int, int]:
    """Upsert StoreBat catalog. Returns (created, updated). Keeps admin price/warranty/desc."""
    remote = await client.list_products()
    created = updated = 0
    for item in remote:
        result = await session.execute(
            select(Product).where(Product.storebat_id == item.id)
        )
        product = result.scalar_one_or_none()
        if product is None:
            session.add(
                Product(
                    storebat_id=item.id,
                    name=item.name,
                    description=item.description,
                    price=item.price,
                    warranty=item.warranty or "As provided by supplier",
                    stock=item.stock,
                    source=ProductSource.STOREBAT,
                    delivery_type=DeliveryType.API,
                    visible=True,
                )
            )
            created += 1
        else:
            product.name = item.name
            product.stock = item.stock
            if not product.description and item.description:
                product.description = item.description
            if not product.warranty and item.warranty:
                product.warranty = item.warranty
            updated += 1
    await session.flush()
    return created, updated


async def add_stock_lines(
    session: AsyncSession,
    product_id: int,
    lines: list[str],
) -> int:
    product = await get_product(session, product_id)
    if product is None:
        raise ValueError("Product not found")
    added = 0
    for line in lines:
        content = line.strip()
        if not content:
            continue
        session.add(
            StockItem(
                product_id=product_id,
                content=encrypt_text(content),
                used=False,
            )
        )
        added += 1
    product.stock = (product.stock or 0) + added
    await session.flush()
    return added
