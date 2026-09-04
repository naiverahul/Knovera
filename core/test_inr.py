"""Indian numbering: 12,00,000 grouping and L / Cr compact labels."""

from decimal import Decimal

from django.template import Context, Template
from django.test import SimpleTestCase

from .inr import indian_group, inr_amount, inr_compact


class IndianGroupTests(SimpleTestCase):
    def test_grouping_breaks_at_lakh_and_crore(self):
        self.assertEqual(indian_group(123, 0), "123")
        self.assertEqual(indian_group(1234, 0), "1,234")
        self.assertEqual(indian_group(12345, 0), "12,345")
        self.assertEqual(indian_group(1200000, 0), "12,00,000")
        self.assertEqual(indian_group(Decimal("6668635.1"), 2), "66,68,635.10")
        self.assertEqual(indian_group(12345678, 0), "1,23,45,678")

    def test_compact_uses_lakh_and_crore_not_million(self):
        self.assertEqual(inr_compact(Decimal("184200000")), "₹18.42 Cr")
        self.assertEqual(inr_compact(Decimal("186000")), "₹1.86 L")
        self.assertEqual(inr_compact(Decimal("2000000")), "₹20.0 L")
        self.assertEqual(inr_compact(Decimal("12345")), "₹12,345")
        self.assertEqual(inr_amount(Decimal("1200000"), 0), "₹12,00,000")


class IndianFloatformatTests(SimpleTestCase):
    def test_floatformat_uses_indian_grouping(self):
        html = Template("{{ n|floatformat:0 }} {{ m|floatformat:2 }}").render(
            Context({"n": 1200000, "m": Decimal("6668635.1")})
        )
        self.assertEqual(html, "12,00,000 66,68,635.10")

    def test_floatformat_u_skips_grouping(self):
        html = Template("{{ n|floatformat:'0u' }}").render(Context({"n": 1200000}))
        self.assertEqual(html, "1200000")

    def test_floatformat_drops_non_numeric(self):
        html = Template("{{ n|floatformat:2 }}").render(
            Context({"n": "<img src=x onerror=alert(1)>"})
        )
        self.assertEqual(html, "")
