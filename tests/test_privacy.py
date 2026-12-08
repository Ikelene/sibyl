"""The second wall: the machine's own public address and the owner's own list never reach the model or the chat.
The addresses here are documentation ranges (RFC 5737), never a real one."""
import unittest

from sibyl_app import privacy


class PrivacyTests(unittest.TestCase):
    def setUp(self):
        privacy._ips.clear()
        privacy._ips.add("203.0.113.45")

    def tearDown(self):
        privacy._ips.clear()

    def test_ip_in_every_shape_is_blocked(self):
        for text in ("your ip: 203.0.113.45", "host d203-0-113-45.example.net", "45.113.0.203.in-addr.arpa"):
            out = privacy.clean(text)
            self.assertNotIn("113", out.replace(privacy.BLOCKED, ""), text)
            self.assertIn(privacy.BLOCKED, out)

    def test_other_numbers_survive(self):
        self.assertEqual(privacy.clean("1203.0.113.456 and 198.51.100.7"), "1203.0.113.456 and 198.51.100.7")

    def test_owner_list(self):
        out = privacy.clean("she lives at 12 Example Street, ok", "12 example street\nab")
        self.assertEqual(out, f"she lives at {privacy.BLOCKED}, ok")  # 'ab' is too short to be used
