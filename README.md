# Telegram Ordering Bot — Demo

A complete food-ordering flow inside Telegram — catalog, cart, checkout, manager and driver — built as a personal portfolio project with a fictional pizzeria.

Um fluxo completo de pedidos dentro do Telegram — catálogo, carrinho, checkout, gestor e entregador — construído como projeto pessoal de portfólio, com uma pizzaria fictícia.

> 🧪 **Demo mode:** the store ("Pizzaria Demo do Pedro") is fictional and no real payment is ever requested or processed. All payment options are shown only to demonstrate the flow.

## What it does

**Customer**
- Browse a catalog organized by category (pizzas, pasta, starters, drinks, desserts)
- Add items to a cart, review quantities and subtotal
- Checkout with name, phone, notes and delivery-or-pickup choice
- Delivery fee logic (flat fee, free above a configurable threshold)
- Choose a payment method (cash, bank transfer/IBAN, MB WAY, Pix) — in demo mode these only display test instructions
- Receive a status update at every step, plus a 4-digit delivery code to hand to the driver
- Send a payment receipt (photo/document), forwarded to the manager

**Manager (admin)**
- New orders arrive instantly with inline buttons to move them through states: received → in preparation → out for delivery / ready for pickup → completed or cancelled
- Edit the catalog from inside Telegram: add products, change prices, activate/deactivate, delete, list and rename categories — changes apply immediately, no restart
- Catalog can also be edited directly in `products.json` (see `COMO-ALTERAR-PRODUTOS.md`)

**Driver**
- Sees available deliveries, accepts one, and confirms hand-over by entering the customer's delivery code (the code is never shown to the driver)

## Tech stack

- **Python 3.12**
- **python-telegram-bot** (async, inline keyboards, callback handlers)
- JSON files for products and orders (atomic writes via temp-file replace)
- Configuration via `.env` (no secrets in code)
- **Docker** (`Dockerfile`) and **systemd** deployment (`deploy/` — install script + service unit with auto-restart)

## How it flows

```text
Customer                Bot                    Manager               Driver
   |  /start              |                        |                     |
   |--------------------->|  categories/products   |                     |
   |  cart + checkout     |                        |                     |
   |--------------------->|  new order + buttons   |                     |
   |                      |----------------------->|                     |
   |  status + code       |  "in preparation"      |                     |
   |<---------------------|                        |  delivery available |
   |                      |--------------------------------------------->|
   |                      |                        |      accepts        |
   |                      |<---------------------------------------------|
   |  tells driver code   |                        |                     |
   |---------------------------------------------->|  enters code        |
   |  "delivered"         |<---------------------------------------------|
   |<---------------------|  order completed       |                     |
```

## Run it locally

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy the token it gives you.
2. Clone this repository and install dependencies:

   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```

3. Copy `.env.example` to `.env` and fill in your values:

   ```bash
   cp .env.example .env
   ```

   - `BOT_TOKEN` — your BotFather token. It lives only in `.env`, which is git-ignored — **never commit it**.
   - `DEMO_MODE=1` — keep this on: payment options are displayed as test instructions and no real payment details are shown.
   - `ADMIN_CHAT_IDS` / `DRIVER_CHAT_IDS` — Telegram user IDs for the manager/driver flows (send `/id` to your bot to find yours).

4. Start the bot:

   ```bash
   python bot.py
   ```

   Or with Docker:

   ```bash
   docker build -t telegram-ordering-bot-demo .
   docker run --env-file .env telegram-ordering-bot-demo
   ```

   For a 24/7 Linux server, `deploy/install.sh` installs it as a systemd service (see the script header).

## Tests

Logic tests (cart totals, delivery-fee rules, payment-method visibility, category renaming, driver view hiding the delivery code, Pix conversion margin, etc.) run without Telegram:

```bash
python -m unittest test_logic
```

## Project notes

- Personal/portfolio project built to practise Python automation, API integration and end-to-end product flow. The store, menu and prices are fictional; it is not in production use and has no clients or sales.
- Secrets are kept out of code and logs: the bot token comes from `.env`, and HTTP client logging is raised to WARNING so API URLs containing the token never reach the logs.

## Author

Pedro Silva — IT Support Júnior, Oeiras/Lisboa
LinkedIn: https://www.linkedin.com/in/pedro-silva-908450353/

## License

MIT — see [LICENSE](LICENSE).
