from aiogram import Dispatcher

from app.filters.admin import AdminFilter
from app.handlers import admin, orders, payment, referrals, shop, start


def setup_routers(dp: Dispatcher) -> None:
    dp.include_router(start.router)
    dp.include_router(shop.router)
    dp.include_router(orders.router)
    dp.include_router(referrals.router)
    dp.include_router(payment.router)
    # Router-level admin gate (defense in depth; handlers still call _guard)
    admin.router.message.filter(AdminFilter())
    admin.router.callback_query.filter(AdminFilter())
    dp.include_router(admin.router)
