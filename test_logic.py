"""Testes rápidos da lógica (sem Telegram). Corre: python -m unittest test_logic"""

import os
import unittest
from datetime import datetime
from decimal import Decimal

# Configuração de teste antes de importar o bot
os.environ.setdefault("IBAN", "PT00 0000 0000 0000 0000 0000 0")  # IBAN fictício
os.environ.setdefault("MBWAY_NUMBER", "900000000")  # número fictício
os.environ.setdefault("PIX_KEY", "chave-aleatoria-de-teste")

import bot  # noqa: E402


class TestLogic(unittest.TestCase):
    def test_products_load(self):
        products = bot.load_products()
        self.assertGreaterEqual(len(products), 5)
        ids = [p["id"] for p in products]
        self.assertEqual(len(ids), len(set(ids)), "ids de produtos duplicados")

    def test_cart_subtotal(self):
        cart = {"pizza-margherita": 2, "coca-cola-33cl": 1}
        self.assertEqual(bot.cart_subtotal(cart), Decimal("20.8"))

    def test_unknown_product_ignored(self):
        self.assertEqual(bot.cart_subtotal({"nao-existe": 3}), Decimal("0"))

    def test_delivery_fee(self):
        self.assertEqual(bot.delivery_fee(Decimal("10"), "delivery"), Decimal("2.50"))
        self.assertEqual(bot.delivery_fee(Decimal("24.99"), "delivery"), Decimal("2.50"))
        self.assertEqual(bot.delivery_fee(Decimal("25"), "delivery"), Decimal("0"))
        self.assertEqual(bot.delivery_fee(Decimal("10"), "pickup"), Decimal("0"))

    def test_minimum_order(self):
        self.assertEqual(bot.MIN_ORDER_AMOUNT, Decimal("0"))

    def test_locked_delivery_fee(self):
        checkout = {"delivery_fee_locked": "2.50"}
        self.assertEqual(bot.checkout_delivery_fee(checkout, Decimal("10")), Decimal("2.50"))

    def test_payment_methods_configured(self):
        # Demo: tudo visível para toda a gente, nada escondido
        methods = bot.payment_methods(123456)
        self.assertEqual(set(methods), {"iban", "mbway", "pix", "dinheiro"})

    def test_placeholder_not_configured(self):
        self.assertFalse(bot.configured("ALTERA_9XXXXXXXX"))
        self.assertFalse(bot.configured(""))
        self.assertTrue(bot.configured("900000000"))

    def test_payment_instructions_are_demo(self):
        for method in ("iban", "mbway", "pix", "dinheiro"):
            text = bot.payment_instructions(method, Decimal("12.50"), "PED-TESTE")
            self.assertIn("demonstração", text)
            self.assertNotIn("PT50", text)

    def test_slugify(self):
        self.assertEqual(bot.slugify("Hambúrguer Veggie!"), "hamburguer-veggie")
        self.assertEqual(bot.slugify("Coca-Cola 33cl"), "coca-cola-33cl")

    def test_parse_price(self):
        self.assertEqual(bot._parse_price("7,50"), Decimal("7.50"))
        self.assertEqual(bot._parse_price("9€"), Decimal("9"))
        self.assertIsNone(bot._parse_price("abc"))
        self.assertIsNone(bot._parse_price("-5"))

    def test_driver_view_hides_code(self):
        order = {
            "id": "PED-TESTE", "status": "em_preparacao", "fulfilment": "delivery",
            "items": [{"name": "Hambúrguer", "qty": 1, "line_total": "8.50"}],
            "customer_name": "Cliente", "phone": "900000000",
            "address": "Rua X 1", "notes": "", "total": "11.00",
            "delivery_code": "4321", "driver_id": None, "driver_name": "",
        }
        text = bot.format_driver_order(order)
        self.assertIn("Rua X 1", text)
        self.assertNotIn("4321", text, "o código nunca vai para o entregador")
        self.assertIsNotNone(bot.driver_kb(order, 555))
        order["driver_id"] = 555
        self.assertIsNotNone(bot.driver_kb(order, 555))
        self.assertIsNone(bot.driver_kb(order, 999))

    def test_pix_conversion_margin(self):
        original = bot.eur_brl_rate
        bot.eur_brl_rate = lambda: Decimal("6.00")
        try:
            amount, effective = bot.pix_amount_brl(Decimal("70"))
            # 6,00 + 5% = 6,30; 70€ x 6,30 = R$ 441,00
            self.assertEqual(effective, Decimal("6.3000"))
            self.assertEqual(amount, Decimal("441.00"))
            text = bot.payment_instructions("pix", Decimal("70"), "PED-X", amount, effective)
            self.assertIn("demonstração", text)
        finally:
            bot.eur_brl_rate = original

    def test_rename_category(self):
        products = [
            {"id": "a", "category": "Bebidas"},
            {"id": "b", "category": "bebidas"},
            {"id": "c", "category": "Pizzas"},
        ]
        self.assertEqual(bot.rename_category(products, "Bebidas", "Bebidas e Sumos"), 2)
        self.assertEqual(products[0]["category"], "Bebidas e Sumos")
        self.assertEqual(products[2]["category"], "Pizzas")
        self.assertEqual(bot.rename_category(products, "Não Existe", "X"), 0)

    def test_order_id_format(self):
        self.assertTrue(bot.new_order_id().startswith("PED-"))


if __name__ == "__main__":
    unittest.main()
