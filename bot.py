"""
Bot de vendas para Telegram.

Fluxo:
  /start -> categorias -> produtos -> carrinho -> checkout
  -> nome -> telemóvel -> morada de entrega (sem recolha na loja)
  -> observações -> pagamento (IBAN / MB WAY / Pix) -> confirmar
  -> pedido guardado em orders.json e enviado ao(s) gestor(es)

O gestor confirma o pagamento e muda o estado do pedido com botões.
O cliente recebe aviso a cada mudança de estado e pode enviar o
comprovativo (foto/documento) depois de confirmar o pedido.

Configuração: ficheiro .env (ver .env.example)
Produtos:     ficheiro products.json (podes editar sem mexer no código)
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import string
import unicodedata
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BASE_DIR = Path(__file__).resolve().parent
PRODUCTS_FILE = BASE_DIR / "products.json"
ORDERS_FILE = BASE_DIR / "orders.json"

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
)
logger = logging.getLogger("bot-vendas")
# O httpx regista os URLs da API do Telegram, que contêm o token do bot.
# Nunca deixar esses registos em INFO: o token não pode ir para logs.
logging.getLogger("httpx").setLevel(logging.WARNING)


# ---------------------------------------------------------------------------
# Configuração (.env simples, sem dependências extra)
# ---------------------------------------------------------------------------

def load_env() -> None:
    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env()


def cfg(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def cfg_decimal(name: str, default: str = "0") -> Decimal:
    try:
        return Decimal(cfg(name, default).replace(",", "."))
    except InvalidOperation:
        return Decimal(default)


STORE_NAME = cfg("STORE_NAME", "Pizzaria Demo do Pedro")
DEMO_MODE = cfg("DEMO_MODE", "1").strip().lower() in ("1", "true", "sim", "yes")
CURRENCY = cfg("CURRENCY_SYMBOL", "€")
# Regras normais de uma loja de demonstração: sem pedido mínimo alto,
# levantamento ou entrega, taxa simples e entrega grátis acima de 25€.
MIN_ORDER_AMOUNT = cfg_decimal("MIN_ORDER_AMOUNT", "0")
DELIVERY_FEE_AMOUNT = cfg_decimal("DELIVERY_FEE", "2.50")
FREE_DELIVERY_ABOVE = cfg_decimal("FREE_DELIVERY_ABOVE", "25")
# Pix: cotação EUR->BRL automática + margem da loja (5%)
PIX_MARGIN_PERCENT = cfg_decimal("PIX_MARGIN_PERCENT", "5")
LISBON_TZ = ZoneInfo("Europe/Lisbon")

ADMIN_IDS = {
    int(x) for x in cfg("ADMIN_CHAT_IDS").replace(";", ",").split(",") if x.strip().isdigit()
}


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def driver_ids() -> set[int]:
    """IDs dos entregadores. Lê o .env de cada vez: dá para adicionar um
    entregador novo sem reiniciar o bot."""
    raw = ""
    env_file = BASE_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("DRIVER_CHAT_IDS="):
                raw = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not raw:
        raw = cfg("DRIVER_CHAT_IDS")
    return {int(x) for x in raw.replace(";", ",").split(",") if x.strip().isdigit()}


def is_driver(user_id: int) -> bool:
    return user_id in driver_ids()


def configured(value: str) -> bool:
    """Um valor está configurado se existir e não for o exemplo por alterar."""
    return bool(value) and "ALTERA" not in value.upper() and "XXXX" not in value.upper()


PAYMENT_LABELS = {
    "iban": "🏦 Transferência (IBAN)",
    "mbway": "📱 MB WAY",
    "pix": "🇧🇷 Pix",
    "dinheiro": "💵 Dinheiro",
}


def payment_methods(user_id: int | None = None) -> dict[str, str]:
    """Métodos de pagamento disponíveis para este utilizador."""
    methods: dict[str, str] = {}
    if DEMO_MODE:
        return dict(PAYMENT_LABELS)
    if configured(cfg("IBAN")):
        methods["iban"] = PAYMENT_LABELS["iban"]
    if configured(cfg("MBWAY_NUMBER")):
        methods["mbway"] = PAYMENT_LABELS["mbway"]
    if configured(cfg("PIX_KEY")):
        methods["pix"] = PAYMENT_LABELS["pix"]
    methods["dinheiro"] = PAYMENT_LABELS["dinheiro"]
    return methods


_pix_rate_cache: tuple[float, Decimal] | None = None


def eur_brl_rate() -> Decimal | None:
    """Cotação EUR->BRL (AwesomeAPI), com cache de 10 minutos.
    Devolve None se não conseguir buscar — aí o valor é a combinar."""
    global _pix_rate_cache
    import time

    now = time.time()
    if _pix_rate_cache and now - _pix_rate_cache[0] < 600:
        return _pix_rate_cache[1]
    try:
        req = urllib.request.Request(
            "https://economia.awesomeapi.com.br/json/last/EUR-BRL",
            headers={"User-Agent": "telegram-bot-vendas"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        rate = Decimal(str(data["EURBRL"]["bid"]))
        if rate <= 0:
            return None
        _pix_rate_cache = (now, rate)
        return rate
    except Exception as exc:
        logger.warning("Não consegui buscar cotação EUR-BRL: %s", exc)
        return _pix_rate_cache[1] if _pix_rate_cache else None


def pix_amount_brl(total_eur: Decimal) -> tuple[Decimal, Decimal] | None:
    """(valor em R$, cotação com margem) ou None sem cotação."""
    rate = eur_brl_rate()
    if rate is None:
        return None
    effective = rate * (Decimal("1") + PIX_MARGIN_PERCENT / Decimal("100"))
    amount = (total_eur * effective).quantize(Decimal("0.01"))
    return amount, effective


def brl(value: Decimal) -> str:
    return f"R$ {value:.2f}".replace(".", ",")


def payment_instructions(
    method: str,
    total: Decimal,
    order_id: str,
    pix_brl: Decimal | None = None,
    pix_rate: Decimal | None = None,
) -> str:
    amount = money(total)
    if DEMO_MODE:
        return (
            f"{PAYMENT_LABELS.get(method, method)} — *modo demonstração*\n"
            f"Valor de teste: *{amount}*\n"
            "🧪 Loja fictícia: não faças nenhum pagamento real. "
            "É só para veres como o fluxo funciona."
        )
    if method == "iban":
        lines = [
            "🏦 *Transferência bancária*",
            f"IBAN: `{cfg('IBAN')}`",
        ]
        if configured(cfg("IBAN_NAME")):
            lines.append(f"Nome: {cfg('IBAN_NAME')}")
        lines += [f"Valor: *{amount}*", f"Referência/descrição: `{order_id}`"]
        return "\n".join(lines)
    if method == "mbway":
        return (
            "📱 *MB WAY*\n"
            f"Número: `{cfg('MBWAY_NUMBER')}`\n"
            f"Valor: *{amount}*\n"
            f"Descrição: `{order_id}`"
        )
    if method == "pix":
        lines = ["🇧🇷 *Pix*", f"Chave Pix: `{cfg('PIX_KEY')}`"]
        if configured(cfg("PIX_NAME")):
            lines.append(f"Nome: {cfg('PIX_NAME')}")
        lines.append(f"Valor do pedido: *{amount}*")
        if pix_brl is not None and pix_rate is not None:
            lines += [
                f"💱 Conversão automática: 1€ = R$ {pix_rate:.4f}".replace(".", ","),
                f"👉 Paga exatamente: *{brl(pix_brl)}*",
            ]
        else:
            lines.append(
                "⚠️ Não consegui buscar a cotação agora. "
                "Confirma o valor em reais com a loja antes de pagar."
            )
        lines.append(f"Descrição: `{order_id}`")
        return "\n".join(lines)
    if method == "dinheiro":
        return (
            "💵 *Pagamento em dinheiro*\n"
            f"Valor: *{amount}*\n"
            "Paga na entrega ou no levantamento, de preferência com o valor certo. 🙏"
        )
    return "Pagamento a combinar com a loja."


# ---------------------------------------------------------------------------
# Produtos, carrinho e pedidos
# ---------------------------------------------------------------------------

def load_all_products() -> list[dict]:
    try:
        return json.loads(PRODUCTS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("Erro a ler products.json: %s", exc)
        return []


def load_products() -> list[dict]:
    """Lê products.json de cada vez: podes editar produtos sem reiniciar."""
    return [p for p in load_all_products() if p.get("active", True)]


def save_products(products: list[dict]) -> None:
    tmp = PRODUCTS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(products, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(PRODUCTS_FILE)


def slugify(name: str) -> str:
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "produto"


def product_by_id(product_id: str) -> dict | None:
    for product in load_products():
        if product.get("id") == product_id:
            return product
    return None


def price_of(product: dict) -> Decimal:
    try:
        return Decimal(str(product.get("price", "0")).replace(",", "."))
    except InvalidOperation:
        return Decimal("0")


def money(value: Decimal) -> str:
    return f"{value:.2f}{CURRENCY}".replace(".", ",")


def cart_of(context: ContextTypes.DEFAULT_TYPE) -> dict[str, int]:
    return context.user_data.setdefault("cart", {})


def cart_lines(cart: dict[str, int]) -> list[tuple[dict, int, Decimal]]:
    lines = []
    for product_id, qty in cart.items():
        product = product_by_id(product_id)
        if product and qty > 0:
            lines.append((product, qty, price_of(product) * qty))
    return lines


def cart_subtotal(cart: dict[str, int]) -> Decimal:
    return sum((line_total for _, _, line_total in cart_lines(cart)), Decimal("0"))


def delivery_fee(
    subtotal: Decimal, fulfilment: str, at: datetime | None = None
) -> Decimal:
    """Taxa de entrega simples da loja demo: 2,50€, grátis a partir de 25€."""
    if fulfilment != "delivery" or subtotal <= 0:
        return Decimal("0")
    if subtotal >= FREE_DELIVERY_ABOVE:
        return Decimal("0")
    return DELIVERY_FEE_AMOUNT


def checkout_delivery_fee(checkout: dict, subtotal: Decimal) -> Decimal:
    """Taxa fixada quando o cliente escreve a morada."""
    locked = checkout.get("delivery_fee_locked")
    if locked not in (None, ""):
        try:
            return Decimal(str(locked))
        except InvalidOperation:
            pass
    return delivery_fee(subtotal, "delivery")


def below_minimum_message(subtotal: Decimal) -> str:
    missing = MIN_ORDER_AMOUNT - subtotal
    return (
        f"⚠️ O pedido mínimo é {money(MIN_ORDER_AMOUNT)} em produtos.\n"
        f"O teu carrinho tem {money(subtotal)} — faltam {money(missing)}.\n"
        "Adiciona mais produtos para finalizar."
    )


def format_cart(cart: dict[str, int], fulfilment: str | None = None) -> str:
    lines = cart_lines(cart)
    if not lines:
        return "🛒 O teu carrinho está vazio."
    text = ["🛒 *O teu carrinho*", ""]
    for product, qty, line_total in lines:
        text.append(f"• {product['name']} × {qty} — {money(line_total)}")
    subtotal = cart_subtotal(cart)
    text += ["", f"Subtotal: {money(subtotal)}"]
    if subtotal < MIN_ORDER_AMOUNT:
        text.append(
            f"⚠️ Pedido mínimo: {money(MIN_ORDER_AMOUNT)} "
            f"(faltam {money(MIN_ORDER_AMOUNT - subtotal)})"
        )
    if fulfilment:
        fee = delivery_fee(subtotal, fulfilment)
        text.append(f"Entrega: {money(fee) if fee else 'grátis 🎉'}")
        text.append(f"*Total: {money(subtotal + fee)}*")
    return "\n".join(text)


def load_orders() -> list[dict]:
    if not ORDERS_FILE.exists():
        return []
    try:
        return json.loads(ORDERS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []


def save_orders(orders: list[dict]) -> None:
    tmp = ORDERS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(orders, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(ORDERS_FILE)


def new_order_id() -> str:
    suffix = "".join(random.choices(string.ascii_uppercase + string.digits, k=4))
    return f"PED-{datetime.now():%d%m%H%M}-{suffix}"


STATUS_LABELS = {
    "aguarda_pagamento": "⏳ A aguardar pagamento",
    "pagamento_confirmado": "✅ Pagamento confirmado",
    "em_preparacao": "👨‍🍳 Em preparação",
    "saiu_entrega": "🛵 Saiu para entrega",
    "pronto_levantar": "🛍️ Pronto para levantar",
    "concluido": "🎉 Concluído",
    "cancelado": "❌ Cancelado",
}


def format_order(order: dict, for_admin: bool = False) -> str:
    lines = [f"🧾 *Pedido {order['id']}*", f"Estado: {STATUS_LABELS.get(order['status'], order['status'])}", ""]
    for item in order["items"]:
        lines.append(f"• {item['name']} × {item['qty']} — {money(Decimal(item['line_total']))}")
    lines += ["", f"Subtotal: {money(Decimal(order['subtotal']))}"]
    fee = Decimal(order["delivery_fee"])
    lines.append(f"Entrega: {money(fee) if fee else 'grátis 🎉'}")
    lines.append(f"*Total: {money(Decimal(order['total']))}*")
    lines += [
        "",
        f"👤 {order['customer_name']}",
        f"📞 {order['phone']}",
    ]
    if order["fulfilment"] == "delivery":
        lines.append(f"📍 Entrega: {order['address']}")
    else:
        lines.append("🛍️ Levantamento na loja")
    if order.get("notes"):
        lines.append(f"📝 Obs.: {order['notes']}")
    lines.append(f"💳 Pagamento: {PAYMENT_LABELS.get(order['payment_method'], order['payment_method'])}")
    if order.get("pix_amount_brl"):
        lines.append(f"🇧🇷 Valor Pix: {brl(Decimal(order['pix_amount_brl']))}")
    if order.get("driver_name"):
        lines.append(f"🛵 Entregador: {order['driver_name']}")
    if for_admin and order.get("delivery_code"):
        lines.append(f"🔑 Código de entrega: {order['delivery_code']}")
    if for_admin:
        user = order.get("telegram_username")
        lines.append(f"Telegram: @{user}" if user else f"Telegram ID: {order['telegram_user_id']}")
        lines.append(f"🕐 {order['created_at']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Teclados
# ---------------------------------------------------------------------------

def kb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(text, callback_data=data) for text, data in row] for row in rows]
    )


def main_menu_kb() -> InlineKeyboardMarkup:
    return kb([
        [("🍔 Ver produtos", "cats")],
        [("🛒 Carrinho", "cart"), ("🧾 Meus pedidos", "myorders")],
    ])


def categories_kb() -> InlineKeyboardMarkup:
    categories: list[str] = []
    for product in load_products():
        category = product.get("category", "Outros")
        if category not in categories:
            categories.append(category)
    rows = [[(f"• {c}", f"cat:{c}")] for c in categories]
    rows.append([("🛒 Carrinho", "cart"), ("🏠 Menu", "menu")])
    return kb(rows)


def products_kb(category: str, cart: dict[str, int]) -> InlineKeyboardMarkup:
    rows = []
    for product in load_products():
        if product.get("category", "Outros") != category:
            continue
        qty = cart.get(product["id"], 0)
        label = f"{product['name']} — {money(price_of(product))}"
        if qty:
            label += f"  (no carrinho: {qty})"
        rows.append([(label, f"prod:{product['id']}")])
    rows.append([("⬅️ Categorias", "cats"), ("🛒 Carrinho", "cart")])
    return kb(rows)


def product_kb(product_id: str, qty: int) -> InlineKeyboardMarkup:
    rows = [[("➕ Adicionar ao carrinho", f"add:{product_id}")]]
    if qty:
        rows.append([
            ("➖", f"dec:{product_id}"),
            (f"{qty} no carrinho", "cart"),
            ("➕", f"add:{product_id}"),
        ])
    rows.append([("⬅️ Voltar", "cats"), ("🛒 Carrinho", "cart")])
    return kb(rows)


def cart_kb(cart: dict[str, int]) -> InlineKeyboardMarkup:
    rows = []
    for product, qty, _ in cart_lines(cart):
        rows.append([
            (f"➖ {product['name']}", f"dec:{product['id']}"),
            (f"{qty}", "cart"),
            ("➕", f"add:{product['id']}"),
        ])
    if cart:
        rows.append([("✅ Finalizar pedido", "checkout")])
        rows.append([("🗑️ Esvaziar", "clear"), ("🍔 Continuar a comprar", "cats")])
    else:
        rows.append([("🍔 Ver produtos", "cats")])
    rows.append([("🏠 Menu", "menu")])
    return kb(rows)


def admin_order_kb(order: dict) -> InlineKeyboardMarkup:
    oid = order["id"]
    rows = [
        [("✅ Confirmar pagamento", f"status:{oid}:pagamento_confirmado")],
        [("👨‍🍳 Em preparação", f"status:{oid}:em_preparacao")],
    ]
    if order["fulfilment"] == "delivery":
        rows.append([("🛵 Saiu para entrega", f"status:{oid}:saiu_entrega")])
    else:
        rows.append([("🛍️ Pronto para levantar", f"status:{oid}:pronto_levantar")])
    rows.append([
        ("🎉 Concluir", f"status:{oid}:concluido"),
        ("❌ Cancelar", f"status:{oid}:cancelado"),
    ])
    return kb(rows)


def format_driver_order(order: dict) -> str:
    lines = [f"🛵 *Entrega {order['id']}*", f"Estado: {STATUS_LABELS.get(order['status'], order['status'])}", ""]
    for item in order["items"]:
        lines.append(f"• {item['name']} × {item['qty']}")
    lines += [
        "",
        f"👤 {order['customer_name']}",
        f"📞 {order['phone']}",
        f"📍 {order['address']}",
    ]
    if order.get("notes"):
        lines.append(f"📝 Obs.: {order['notes']}")
    lines += [
        f"💳 Pagamento confirmado — total {money(Decimal(order['total']))}",
        "",
        "🔑 Ao entregar, pede o código de 4 dígitos ao cliente e toca em Entregue.",
    ]
    if order.get("driver_name"):
        lines.append(f"Entregador: {order['driver_name']}")
    return "\n".join(lines)


def driver_kb(order: dict, user_id: int) -> InlineKeyboardMarkup | None:
    oid = order["id"]
    if order["status"] in ("concluido", "cancelado"):
        return None
    if not order.get("driver_id"):
        return kb([[("🛵 Aceitar entrega", f"driver_accept:{oid}")]])
    if order["driver_id"] != user_id:
        return None
    rows = []
    if order["status"] != "saiu_entrega":
        rows.append([("🛵 Saí para entrega", f"driver_out:{oid}")])
    rows.append([("✅ Entregue (pedir código)", f"driver_done:{oid}")])
    rows.append([("⚠️ Tive um problema", f"driver_problem:{oid}")])
    return kb(rows)


async def notify_drivers(context: ContextTypes.DEFAULT_TYPE, order: dict) -> None:
    """Avisa os entregadores quando o pedido entra em preparação.
    Só então é que morada/telefone do cliente são partilhados com eles."""
    if order["fulfilment"] != "delivery" or order.get("driver_notified"):
        return
    drivers = driver_ids()
    if not drivers:
        return
    if not order.get("delivery_code"):
        order["delivery_code"] = f"{random.randint(0, 9999):04d}"
    message_ids: dict[str, int] = {}
    for driver_id in drivers:
        try:
            sent = await context.bot.send_message(
                driver_id,
                "🔔 *NOVA ENTREGA DISPONÍVEL*\n\n" + format_driver_order(order),
                reply_markup=driver_kb(order, driver_id),
                parse_mode="Markdown",
            )
            message_ids[str(driver_id)] = sent.message_id
        except Exception as exc:
            logger.warning("Não consegui avisar o entregador %s: %s", driver_id, exc)
    if message_ids:
        orders = load_orders()
        for saved in orders:
            if saved["id"] == order["id"]:
                saved["driver_notified"] = True
                saved["delivery_code"] = order["delivery_code"]
                saved["driver_message_ids"] = message_ids
        save_orders(orders)
        order["driver_notified"] = True
        order["driver_message_ids"] = message_ids


# ---------------------------------------------------------------------------
# Ajudantes de envio
# ---------------------------------------------------------------------------

async def show(update: Update, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    """Edita a mensagem do botão premido; se não der, envia uma nova."""
    query = update.callback_query
    if query and query.message:
        try:
            await query.edit_message_text(text, reply_markup=markup, parse_mode="Markdown")
            return
        except BadRequest:
            pass
    chat = update.effective_chat
    if chat:
        await chat.send_message(text, reply_markup=markup, parse_mode="Markdown")


# ---------------------------------------------------------------------------
# Comandos
# ---------------------------------------------------------------------------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("step", None)
    name = update.effective_user.first_name if update.effective_user else ""
    await update.effective_chat.send_message(
        f"Olá, {name}! 👋\nBem-vindo(a) à *{STORE_NAME}*.\n\n"
        "🧪 Loja fictícia de demonstração, feita para mostrar como um bot "
        "de vendas funciona. Nenhum pagamento real é pedido.\n\n"
        "Escolhe os produtos, confirma o pedido e vê as opções de "
        "pagamento: dinheiro, IBAN, MB WAY ou Pix.",
        reply_markup=main_menu_kb(),
        parse_mode="Markdown",
    )


async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_chat.send_message(
        f"O teu ID do Telegram é: `{update.effective_user.id}`\n\n"
        "É este número que vai em ADMIN_CHAT_IDS no ficheiro .env.",
        parse_mode="Markdown",
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("step", None)
    context.user_data.pop("checkout", None)
    await update.effective_chat.send_message(
        "Pedido cancelado. O carrinho ficou guardado.", reply_markup=main_menu_kb()
    )


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.effective_chat.send_message("Sem permissão.")
        return
    orders = load_orders()
    pending = [o for o in orders if o["status"] not in ("concluido", "cancelado")]
    await update.effective_chat.send_message(
        f"👑 Gestão — {STORE_NAME}\n\n"
        f"Pedidos por tratar: {len(pending)}\n"
        f"Total de pedidos: {len(orders)}\n\n"
        "Comandos:\n/pedidos — últimos pedidos\n"
        "/produtos_admin — ver/alterar produtos e preços\n"
        "/novo_produto Nome | preço | Categoria | Descrição\n"
        "/categorias — ver categorias e quantos produtos têm\n"
        "/renomear_categoria Antiga | Nova\n"
        "Os pedidos novos chegam aqui automaticamente, com botões para mudar o estado."
    )


async def cmd_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.effective_chat.send_message("Sem permissão.")
        return
    orders = load_orders()[-10:]
    if not orders:
        await update.effective_chat.send_message("Ainda não há pedidos.")
        return
    for order in reversed(orders):
        await update.effective_chat.send_message(
            format_order(order, for_admin=True),
            reply_markup=admin_order_kb(order),
            parse_mode="Markdown",
        )



def rename_category(products: list[dict], old: str, new: str) -> int:
    """Renomeia uma categoria em todos os produtos. Devolve quantos mudaram."""
    changed = 0
    for product in products:
        if product.get("category", "Outros").strip().lower() == old.strip().lower():
            product["category"] = new.strip()
            changed += 1
    return changed


async def cmd_categories(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.effective_chat.send_message("Sem permissão.")
        return
    counts: dict[str, int] = {}
    for product in load_all_products():
        cat = product.get("category", "Outros")
        counts[cat] = counts.get(cat, 0) + 1
    lines = ["🗂️ Categorias", ""]
    lines += [f"• {cat} — {n} produto(s)" for cat, n in counts.items()]
    lines += [
        "",
        "Categoria nova: adiciona um produto com esse nome em /novo_produto.",
        "Renomear: /renomear_categoria Antiga | Nova",
    ]
    await update.effective_chat.send_message("\n".join(lines))


async def cmd_rename_category(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.effective_chat.send_message("Sem permissão.")
        return
    raw = " ".join(context.args or [])
    parts = [x.strip() for x in raw.split("|")]
    if len(parts) != 2 or not parts[0] or not parts[1]:
        await update.effective_chat.send_message(
            "Formato:\n`/renomear_categoria Antiga | Nova`\n\n"
            "Exemplo:\n`/renomear_categoria Bebidas | Bebidas e Sumos`",
            parse_mode="Markdown",
        )
        return
    products = load_all_products()
    changed = rename_category(products, parts[0], parts[1])
    if not changed:
        await update.effective_chat.send_message(
            f"Categoria '{parts[0]}' não encontrada. Vê as atuais com /categorias."
        )
        return
    save_products(products)
    await update.effective_chat.send_message(
        f"✅ Categoria '{parts[0]}' passou a '{parts[1]}' em {changed} produto(s)."
    )


async def cmd_admin_products(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Lista todos os produtos (incl. inativos) com o id para editar."""
    if not is_admin(update.effective_user.id):
        await update.effective_chat.send_message("Sem permissão.")
        return
    products = load_all_products()
    if not products:
        await update.effective_chat.send_message("Sem produtos. Usa /novo_produto.")
        return
    lines = ["🍔 *Produtos* (id — nome — preço)", ""]
    for p in products:
        estado = "" if p.get("active", True) else "  ⏸️ inativo"
        lines.append(f"`{p['id']}` — {p['name']} — {money(price_of(p))} [{p.get('category', 'Outros')}]{estado}")
    lines += [
        "",
        "Alterar preço: `/preco ID NOVO_PRECO`",
        "Adicionar: `/novo_produto Nome | preço | Categoria | Descrição`",
        "Esconder/mostrar: `/desativar ID` · `/ativar ID`",
        "Apagar: `/apagar_produto ID`",
        "Categorias: `/categorias` · renomear: `/renomear_categoria Antiga | Nova`",
        "Uma categoria nova nasce sozinha ao adicionares um produto com esse nome.",
    ]
    await update.effective_chat.send_message("\n".join(lines), parse_mode="Markdown")


def _parse_price(text: str) -> Decimal | None:
    try:
        value = Decimal(text.strip().replace("€", "").replace(",", "."))
    except InvalidOperation:
        return None
    return value if value >= 0 else None


async def cmd_new_product(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.effective_chat.send_message("Sem permissão.")
        return
    raw = " ".join(context.args or [])
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) < 3 or not parts[0]:
        await update.effective_chat.send_message(
            "Formato:\n`/novo_produto Nome | preço | Categoria | Descrição`\n\n"
            "Exemplo:\n`/novo_produto Hambúrguer Veggie | 7,50 | Hambúrgueres | Grão-de-bico, alface e tomate`",
            parse_mode="Markdown",
        )
        return
    price = _parse_price(parts[1])
    if price is None:
        await update.effective_chat.send_message("Preço inválido. Exemplo: 7,50")
        return
    products = load_all_products()
    base_id = slugify(parts[0])
    product_id, n = base_id, 2
    while any(p.get("id") == product_id for p in products):
        product_id = f"{base_id}-{n}"
        n += 1
    products.append({
        "id": product_id,
        "name": parts[0],
        "description": parts[3] if len(parts) > 3 else "",
        "price": float(price),
        "category": parts[2] or "Outros",
        "active": True,
    })
    save_products(products)
    await update.effective_chat.send_message(
        f"✅ Produto adicionado: *{parts[0]}* — {money(price)} (id: `{product_id}`)\n"
        "Já aparece no menu dos clientes.",
        parse_mode="Markdown",
    )


async def cmd_set_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.effective_chat.send_message("Sem permissão.")
        return
    args = context.args or []
    if len(args) != 2:
        await update.effective_chat.send_message(
            "Formato: `/preco ID NOVO_PRECO`\nExemplo: `/preco hamburguer-classico 9,00`\n"
            "Vê os ids com /produtos_admin",
            parse_mode="Markdown",
        )
        return
    price = _parse_price(args[1])
    if price is None:
        await update.effective_chat.send_message("Preço inválido. Exemplo: 9,00")
        return
    products = load_all_products()
    for p in products:
        if p.get("id") == args[0]:
            p["price"] = float(price)
            save_products(products)
            await update.effective_chat.send_message(
                f"✅ *{p['name']}* agora custa {money(price)}.", parse_mode="Markdown"
            )
            return
    await update.effective_chat.send_message("Produto não encontrado. Vê os ids com /produtos_admin")


async def _set_active(update: Update, context: ContextTypes.DEFAULT_TYPE, active: bool) -> None:
    if not is_admin(update.effective_user.id):
        await update.effective_chat.send_message("Sem permissão.")
        return
    args = context.args or []
    if len(args) != 1:
        await update.effective_chat.send_message("Formato: `/ativar ID` ou `/desativar ID`", parse_mode="Markdown")
        return
    products = load_all_products()
    for p in products:
        if p.get("id") == args[0]:
            p["active"] = active
            save_products(products)
            estado = "visível no menu ✅" if active else "escondido do menu ⏸️"
            await update.effective_chat.send_message(f"*{p['name']}* está agora {estado}.", parse_mode="Markdown")
            return
    await update.effective_chat.send_message("Produto não encontrado. Vê os ids com /produtos_admin")


async def cmd_activate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _set_active(update, context, True)


async def cmd_deactivate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _set_active(update, context, False)


async def cmd_delete_product(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.effective_chat.send_message("Sem permissão.")
        return
    args = context.args or []
    if len(args) != 1:
        await update.effective_chat.send_message("Formato: `/apagar_produto ID`", parse_mode="Markdown")
        return
    products = load_all_products()
    remaining = [p for p in products if p.get("id") != args[0]]
    if len(remaining) == len(products):
        await update.effective_chat.send_message("Produto não encontrado. Vê os ids com /produtos_admin")
        return
    save_products(remaining)
    await update.effective_chat.send_message(f"🗑️ Produto `{args[0]}` apagado.", parse_mode="Markdown")


# ---------------------------------------------------------------------------
# Botões
# ---------------------------------------------------------------------------

async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    data = query.data or ""
    cart = cart_of(context)

    if data == "menu":
        context.user_data.pop("step", None)
        await show(update, f"*{STORE_NAME}* — o que queres fazer?", main_menu_kb())

    elif data == "cats":
        if not load_products():
            await show(update, "⚠️ Ainda não há produtos. Edita o ficheiro products.json.", main_menu_kb())
        else:
            await show(update, "🍔 *Categorias*\nEscolhe uma:", categories_kb())

    elif data.startswith("cat:"):
        category = data[4:]
        await show(update, f"*{category}*\nToca num produto para ver detalhes:", products_kb(category, cart))

    elif data.startswith("prod:"):
        product = product_by_id(data[5:])
        if not product:
            await show(update, "Produto não encontrado.", categories_kb())
            return
        qty = cart.get(product["id"], 0)
        text = f"*{product['name']}*\n{product.get('description', '')}\n\nPreço: *{money(price_of(product))}*"
        await show(update, text, product_kb(product["id"], qty))

    elif data.startswith("add:"):
        product_id = data[4:]
        if product_by_id(product_id):
            cart[product_id] = cart.get(product_id, 0) + 1
        await show(update, format_cart(cart), cart_kb(cart))

    elif data.startswith("dec:"):
        product_id = data[4:]
        if cart.get(product_id, 0) > 1:
            cart[product_id] -= 1
        else:
            cart.pop(product_id, None)
        await show(update, format_cart(cart), cart_kb(cart))

    elif data == "cart":
        await show(update, format_cart(cart), cart_kb(cart))

    elif data == "clear":
        cart.clear()
        await show(update, "🗑️ Carrinho esvaziado.", main_menu_kb())

    elif data == "myorders":
        mine = [o for o in load_orders() if o["telegram_user_id"] == update.effective_user.id][-5:]
        if not mine:
            await show(update, "Ainda não tens pedidos.", main_menu_kb())
        else:
            text = "\n\n— — —\n\n".join(format_order(o) for o in reversed(mine))
            await show(update, text, main_menu_kb())

    elif data == "checkout":
        if not cart_lines(cart):
            await show(update, "O carrinho está vazio.", categories_kb())
            return
        subtotal = cart_subtotal(cart)
        if subtotal < MIN_ORDER_AMOUNT:
            await show(update, below_minimum_message(subtotal), cart_kb(cart))
            return
        if not payment_methods(update.effective_user.id):
            await show(
                update,
                "⚠️ A loja ainda não configurou métodos de pagamento no ficheiro .env.",
                main_menu_kb(),
            )
            return
        context.user_data["checkout"] = {}
        context.user_data["step"] = "name"
        await show(update, "📝 *Finalizar pedido*\n\nQual é o teu nome completo?")

    elif data.startswith("fulfil:"):
        checkout = context.user_data.setdefault("checkout", {})
        choice = data.split(":", 1)[1]
        if choice == "pickup":
            checkout["fulfilment"] = "pickup"
            checkout["address"] = ""
            checkout["delivery_fee_locked"] = "0"
            await ask_notes(update, context)
        else:
            checkout["fulfilment"] = "delivery"
            context.user_data["step"] = "address"
            await show(
                update,
                "🛵 Entrega ao domicílio.\n\n"
                "📍 Escreve a morada completa de entrega\n"
                "(rua, número, código postal, localidade):",
            )

    elif data == "skip_notes":
        context.user_data.setdefault("checkout", {})["notes"] = ""
        await ask_payment(update, context)

    elif data.startswith("pay:"):
        context.user_data.setdefault("checkout", {})["payment_method"] = data.split(":", 1)[1]
        context.user_data.pop("step", None)
        await show_summary(update, context)

    elif data == "confirm_order":
        await confirm_order(update, context)

    elif data == "cancel_order":
        context.user_data.pop("step", None)
        context.user_data.pop("checkout", None)
        await show(update, "Pedido cancelado. O carrinho ficou guardado.", main_menu_kb())

    elif data.startswith("driver_"):
        await driver_action(update, context, data)

    elif data.startswith("status:"):
        await change_status(update, context, data)


async def ask_notes(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["step"] = "notes"
    await show(
        update,
        "📝 Alguma observação? (ex.: sem cebola, tocar à campainha)\n"
        "Escreve ou toca em saltar:",
        kb([[("⏭️ Sem observações", "skip_notes")]]),
    )


async def ask_payment(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("step", None)
    checkout = context.user_data.get("checkout", {})
    subtotal = cart_subtotal(cart_of(context))
    total = subtotal + checkout_delivery_fee(checkout, subtotal)
    rows = [[(label, f"pay:{key}")] for key, label in payment_methods(update.effective_user.id).items()]
    rows.append([("❌ Cancelar", "cancel_order")])
    await show(
        update,
        f"💳 *Pagamento*\nTotal: *{money(total)}*\n\nComo queres pagar?",
        kb(rows),
    )


async def show_summary(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    checkout = context.user_data.get("checkout", {})
    cart = cart_of(context)
    subtotal = cart_subtotal(cart)
    fee = checkout_delivery_fee(checkout, subtotal)
    lines = ["🧾 *Confirma o teu pedido*", ""]
    for product, qty, line_total in cart_lines(cart):
        lines.append(f"• {product['name']} × {qty} — {money(line_total)}")
    lines += [
        "",
        f"Subtotal: {money(subtotal)}",
        f"Entrega: {money(fee) if fee else 'grátis 🎉'}",
        f"*Total: {money(subtotal + fee)}*",
        "",
        f"👤 {checkout.get('name', '')}",
        f"📞 {checkout.get('phone', '')}",
        f"📍 {checkout.get('address', '')}",
    ]
    if checkout.get("notes"):
        lines.append(f"📝 {checkout['notes']}")
    method = checkout.get("payment_method", "")
    lines.append(f"💳 {PAYMENT_LABELS.get(method, method)}")
    await show(
        update,
        "\n".join(lines),
        kb([
            [("✅ Confirmar pedido", "confirm_order")],
            [("❌ Cancelar", "cancel_order")],
        ]),
    )


async def confirm_order(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cart = cart_of(context)
    checkout = context.user_data.get("checkout", {})
    lines = cart_lines(cart)
    if not lines or not checkout.get("payment_method"):
        await show(update, "Algo correu mal. Volta ao menu e tenta outra vez.", main_menu_kb())
        return
    if checkout["payment_method"] not in payment_methods(update.effective_user.id):
        await show(update, "Esse método de pagamento não está disponível para ti.", main_menu_kb())
        return

    subtotal = cart_subtotal(cart)
    if subtotal < MIN_ORDER_AMOUNT:
        await show(update, below_minimum_message(subtotal), cart_kb(cart))
        return
    fee = checkout_delivery_fee(checkout, subtotal)
    total = subtotal + fee
    pix = pix_amount_brl(total) if checkout["payment_method"] == "pix" else None
    user = update.effective_user
    order = {
        "id": new_order_id(),
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "status": "aguarda_pagamento",
        "telegram_user_id": user.id,
        "telegram_username": user.username or "",
        "customer_name": checkout.get("name", ""),
        "phone": checkout.get("phone", ""),
        "fulfilment": "delivery",
        "address": checkout.get("address", ""),
        "notes": checkout.get("notes", ""),
        "payment_method": checkout["payment_method"],
        "pix_amount_brl": str(pix[0]) if pix else "",
        "pix_rate_brl": str(pix[1]) if pix else "",
        "items": [
            {
                "id": product["id"],
                "name": product["name"],
                "qty": qty,
                "unit_price": str(price_of(product)),
                "line_total": str(line_total),
            }
            for product, qty, line_total in lines
        ],
        "subtotal": str(subtotal),
        "delivery_fee": str(fee),
        "total": str(total),
        "delivery_code": f"{random.randint(0, 9999):04d}",
        "driver_id": None,
        "driver_name": "",
        "driver_notified": False,
        "driver_message_ids": {},
    }
    orders = load_orders()
    orders.append(order)
    save_orders(orders)

    context.user_data["last_order_id"] = order["id"]
    cart.clear()
    context.user_data.pop("checkout", None)
    context.user_data.pop("step", None)

    await show(
        update,
        f"🎉 *Pedido {order['id']} recebido!*\n\n"
        f"{payment_instructions(order['payment_method'], total, order['id'], pix[0] if pix else None, pix[1] if pix else None)}\n\n"
        "Depois de pagares, envia aqui a foto do comprovativo. "
        "Assim que a loja confirmar, avisamos-te neste chat. 🙏",
        main_menu_kb(),
    )

    # Avisar o(s) gestor(es)
    if not ADMIN_IDS:
        logger.warning("ADMIN_CHAT_IDS vazio: ninguém foi avisado do pedido %s", order["id"])
    for admin_id in ADMIN_IDS:
        try:
            await context.bot.send_message(
                admin_id,
                "🔔 *NOVO PEDIDO*\n\n" + format_order(order, for_admin=True),
                reply_markup=admin_order_kb(order),
                parse_mode="Markdown",
            )
        except Exception as exc:  # gestor ainda não falou com o bot, etc.
            logger.warning("Não consegui avisar o gestor %s: %s", admin_id, exc)


async def cmd_deliveries(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_driver(update.effective_user.id):
        await update.effective_chat.send_message("Sem permissão. Pede ao gestor para adicionar o teu ID.")
        return
    user_id = update.effective_user.id
    relevant = [
        o for o in load_orders()
        if o["fulfilment"] == "delivery"
        and o["status"] in ("em_preparacao", "saiu_entrega")
        and (not o.get("driver_id") or o.get("driver_id") == user_id)
    ][-10:]
    if not relevant:
        await update.effective_chat.send_message("🛵 Sem entregas disponíveis agora.")
        return
    for order in reversed(relevant):
        await update.effective_chat.send_message(
            format_driver_order(order),
            reply_markup=driver_kb(order, user_id),
            parse_mode="Markdown",
        )


async def _notify_admins(context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    for admin_id in ADMIN_IDS:
        try:
            await context.bot.send_message(admin_id, text, parse_mode="Markdown")
        except Exception as exc:
            logger.warning("Não consegui avisar o gestor %s: %s", admin_id, exc)


async def _notify_customer(context: ContextTypes.DEFAULT_TYPE, order: dict, text: str) -> None:
    try:
        await context.bot.send_message(
            order["telegram_user_id"],
            f"🧾 *Pedido {order['id']}*\n{text}",
            parse_mode="Markdown",
        )
    except Exception as exc:
        logger.warning("Não consegui avisar o cliente: %s", exc)


async def driver_action(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str) -> None:
    user = update.effective_user
    if not is_driver(user.id):
        await show(update, "Sem permissão.")
        return
    action, order_id = data.split(":", 1)
    orders = load_orders()
    order = next((o for o in orders if o["id"] == order_id), None)
    if not order or order["fulfilment"] != "delivery":
        await show(update, "Entrega não encontrada.")
        return

    if action == "driver_accept":
        if order.get("driver_id") and order["driver_id"] != user.id:
            await show(update, f"Esta entrega já foi aceite por {order.get('driver_name', 'outro entregador')}.")
            return
        if order["status"] in ("concluido", "cancelado"):
            await show(update, "Esta entrega já terminou.")
            return
        order["driver_id"] = user.id
        order["driver_name"] = user.full_name
        save_orders(orders)
        await show(update, "✅ Entrega aceite!\n\n" + format_driver_order(order), driver_kb(order, user.id))
        # Avisar os outros entregadores que já foi aceite
        for other_id, message_id in (order.get("driver_message_ids") or {}).items():
            if int(other_id) != user.id:
                try:
                    await context.bot.edit_message_text(
                        f"🛵 Entrega {order_id} já foi aceite por {user.full_name}.",
                        chat_id=int(other_id),
                        message_id=message_id,
                    )
                except Exception:
                    pass
        await _notify_admins(context, f"🛵 *{user.full_name}* aceitou a entrega do pedido {order_id}.")
        await _notify_customer(context, order, "🛵 O entregador aceitou o teu pedido e vai a caminho assim que estiver pronto.")

    elif action in ("driver_out", "driver_done", "driver_problem"):
        if order.get("driver_id") != user.id:
            await show(update, "Esta entrega não está atribuída a ti.")
            return
        if action == "driver_out":
            order["status"] = "saiu_entrega"
            save_orders(orders)
            await show(update, format_driver_order(order), driver_kb(order, user.id))
            await _notify_customer(context, order, "🛵 O teu pedido saiu para entrega! Prepara o código de entrega.")
            await _notify_admins(context, f"🛵 Pedido {order_id} saiu para entrega com {user.full_name}.")
        elif action == "driver_done":
            context.user_data["step"] = "delivery_code"
            context.user_data["delivery_order_id"] = order_id
            await show(
                update,
                "🔑 Pede o código de 4 dígitos ao cliente e escreve-o aqui para confirmar a entrega.\n"
                "(/cancelar para desistir)",
            )
        else:  # driver_problem
            await show(update, "⚠️ Gestor avisado. Ele vai falar contigo.", driver_kb(order, user.id))
            await _notify_admins(
                context,
                f"⚠️ *Problema na entrega {order_id}*\nEntregador: {user.full_name}"
                + (f" (@{user.username})" if user.username else ""),
            )


async def change_status(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str) -> None:
    if not is_admin(update.effective_user.id):
        await show(update, "Sem permissão.")
        return
    _, order_id, new_status = data.split(":", 2)
    orders = load_orders()
    order = next((o for o in orders if o["id"] == order_id), None)
    if not order:
        await show(update, "Pedido não encontrado.")
        return
    order["status"] = new_status
    save_orders(orders)
    await show(update, format_order(order, for_admin=True), admin_order_kb(order))

    code_note = ""
    if order["fulfilment"] == "delivery" and order.get("delivery_code"):
        code_note = f"\n🔑 O teu código de entrega é *{order['delivery_code']}* — diz-o ao entregador quando receberes."
    messages = {
        "pagamento_confirmado": "✅ Pagamento confirmado! O teu pedido vai entrar em preparação." + code_note,
        "em_preparacao": "👨‍🍳 O teu pedido está em preparação." + code_note,
        "saiu_entrega": "🛵 O teu pedido saiu para entrega!" + code_note,
        "pronto_levantar": "🛍️ O teu pedido está pronto para levantar!",
        "concluido": "🎉 Pedido concluído. Obrigado pela preferência!",
        "cancelado": "❌ O teu pedido foi cancelado. Fala connosco se tiveres dúvidas.",
    }
    if new_status in ("em_preparacao", "saiu_entrega"):
        await notify_drivers(context, order)
    if new_status in messages:
        try:
            await context.bot.send_message(
                order["telegram_user_id"],
                f"🧾 *Pedido {order_id}*\n{messages[new_status]}",
                parse_mode="Markdown",
            )
        except Exception as exc:
            logger.warning("Não consegui avisar o cliente: %s", exc)


# ---------------------------------------------------------------------------
# Texto livre (passos do checkout) e comprovativos
# ---------------------------------------------------------------------------

async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    step = context.user_data.get("step")
    text = (update.message.text or "").strip()
    checkout = context.user_data.setdefault("checkout", {})

    if step == "delivery_code":
        order_id = context.user_data.get("delivery_order_id", "")
        orders = load_orders()
        order = next((o for o in orders if o["id"] == order_id), None)
        if not order or order.get("driver_id") != update.effective_user.id:
            context.user_data.pop("step", None)
            await update.message.reply_text("Entrega não encontrada ou não atribuída a ti.")
            return
        if text != str(order.get("delivery_code", "")):
            await update.message.reply_text("❌ Código errado. Confirma com o cliente e tenta outra vez.")
            return
        order["status"] = "concluido"
        order["delivered_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        save_orders(orders)
        context.user_data.pop("step", None)
        context.user_data.pop("delivery_order_id", None)
        await update.message.reply_text(f"🎉 Entrega {order_id} concluída. Bom trabalho!")
        await _notify_customer(context, order, "🎉 Pedido entregue. Obrigado pela preferência!")
        await _notify_admins(
            context,
            f"🎉 Pedido {order_id} entregue por {update.effective_user.full_name} (código confirmado).",
        )

    elif step == "name":
        if len(text) < 2:
            await update.message.reply_text("Escreve o teu nome completo, por favor.")
            return
        checkout["name"] = text
        context.user_data["step"] = "phone"
        await update.message.reply_text("📞 Qual é o teu número de telemóvel (para a entrega)?")

    elif step == "phone":
        digits = "".join(c for c in text if c.isdigit() or c == "+")
        if len(digits.replace("+", "")) < 9:
            await update.message.reply_text("Esse número parece incompleto. Escreve outra vez, por favor.")
            return
        checkout["phone"] = text
        context.user_data.pop("step", None)
        fee_now = delivery_fee(cart_subtotal(cart_of(context)), "delivery")
        await update.message.reply_text(
            "Como queres receber o pedido?\n\n"
            f"🛵 Entrega ao domicílio: taxa de {money(fee_now)} "
            f"(grátis em pedidos a partir de {money(FREE_DELIVERY_ABOVE)})\n"
            "🛍️ Levantamento na loja: sem taxa",
            reply_markup=kb([
                [("🛵 Entrega ao domicílio", "fulfil:delivery")],
                [("🛍️ Levantar na loja", "fulfil:pickup")],
            ]),
        )

    elif step == "address":
        if len(text) < 10:
            await update.message.reply_text(
                "Morada muito curta. Inclui rua, número, código postal e localidade."
            )
            return
        checkout["address"] = text
        checkout["fulfilment"] = "delivery"
        subtotal = cart_subtotal(cart_of(context))
        fee = delivery_fee(subtotal, "delivery")
        checkout["delivery_fee_locked"] = str(fee)
        await update.message.reply_text(
            f"✅ Morada registada.\n"
            f"Subtotal: {money(subtotal)}\n"
            f"Entrega: {money(fee) if fee else 'grátis 🎉'}\n"
            f"*Total: {money(subtotal + fee)}*",
            parse_mode="Markdown",
        )
        await ask_notes(update, context)

    elif step == "notes":
        checkout["notes"] = text
        await ask_payment(update, context)

    else:
        await update.message.reply_text(
            "Usa os botões ou /start para ver os produtos. 🍔",
            reply_markup=main_menu_kb(),
        )


async def on_proof(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Foto/documento do cliente = comprovativo do último pedido."""
    order_id = context.user_data.get("last_order_id", "sem pedido recente")
    user = update.effective_user
    caption = f"🧾 Comprovativo do pedido {order_id}\n👤 {user.full_name}" + (
        f" (@{user.username})" if user.username else ""
    )
    sent = 0
    for admin_id in ADMIN_IDS:
        try:
            if update.message.photo:
                await context.bot.send_photo(
                    admin_id, update.message.photo[-1].file_id, caption=caption
                )
            elif update.message.document:
                await context.bot.send_document(
                    admin_id, update.message.document.file_id, caption=caption
                )
            sent += 1
        except Exception as exc:
            logger.warning("Não consegui reencaminhar comprovativo: %s", exc)
    if sent:
        await update.message.reply_text(
            "✅ Comprovativo recebido! A loja vai confirmar e avisar-te aqui."
        )
    else:
        await update.message.reply_text(
            "Recebi, mas a loja ainda não configurou o gestor no bot. "
            "Guarda o comprovativo, por favor."
        )


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.exception("Erro no bot", exc_info=context.error)


# ---------------------------------------------------------------------------

def main() -> None:
    token = cfg("BOT_TOKEN")
    if not configured(token):
        raise SystemExit(
            "Falta o BOT_TOKEN no ficheiro .env.\n"
            "Copia .env.example para .env e cola lá o token que o @BotFather te deu.\n"
            "Nunca partilhes o token em chats ou capturas de ecrã."
        )
    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("cancelar", cmd_cancel))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("pedidos", cmd_orders))
    app.add_handler(CommandHandler("entregas", cmd_deliveries))
    app.add_handler(CommandHandler("produtos_admin", cmd_admin_products))
    app.add_handler(CommandHandler("categorias", cmd_categories))
    app.add_handler(CommandHandler("renomear_categoria", cmd_rename_category))
    app.add_handler(CommandHandler("novo_produto", cmd_new_product))
    app.add_handler(CommandHandler("preco", cmd_set_price))
    app.add_handler(CommandHandler("ativar", cmd_activate))
    app.add_handler(CommandHandler("desativar", cmd_deactivate))
    app.add_handler(CommandHandler("apagar_produto", cmd_delete_product))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL, on_proof))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)
    logger.info("Bot %s a arrancar (polling)...", STORE_NAME)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
