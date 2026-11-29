from aiogram.fsm.state import State, StatesGroup


class BuyStates(StatesGroup):
    waiting_coupon = State()
    waiting_search = State()
    sham_waiting_receipt = State()
    binance_waiting_ref = State()
    crypto_waiting_ref = State()


class AdminCustomProduct(StatesGroup):
    name = State()
    price = State()
    warranty = State()
    supplier_name = State()
    description = State()
    delivery_type = State()


class AdminStock(StatesGroup):
    waiting_lines = State()


class AdminSettings(StatesGroup):
    sham_account = State()
    sham_qr = State()
    syp_rate = State()
    binance_id = State()
    usdt_address = State()
    trust_channel = State()
    support_username = State()


class AdminEditProduct(StatesGroup):
    price = State()
    warranty = State()
    description = State()
    category = State()
    low_stock = State()


class AdminCoupon(StatesGroup):
    code = State()
    percent = State()
    fixed = State()
    max_uses = State()


class AdminManualDelivery(StatesGroup):
    waiting_credentials = State()


class AdminBroadcast(StatesGroup):
    waiting_text = State()
    confirm = State()


class AdminSearch(StatesGroup):
    waiting_query = State()


class AdminBan(StatesGroup):
    waiting_user = State()
    waiting_unban = State()
