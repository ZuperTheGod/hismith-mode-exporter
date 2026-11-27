import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from hsdecode import decode  # noqa: E402


class DecodeTests(unittest.TestCase):
    def test_header_interval(self):
        self.assertEqual(decode("V01T64**0A1")[0], 100)
        self.assertEqual(decode("V01T32**0A1")[0], 50)

    def test_plain_runs(self):
        # 0x0A x3, 0x14 x2
        self.assertEqual(decode("V01T64**0A3G142")[1], [10, 10, 10, 20, 20])

    def test_hex_counts(self):
        self.assertEqual(len(decode("V01T64**0010")[1]), 16)

    def test_dictionary_refs(self):
        # phrase0 = [10,10,20], phrase1 = [5,5]
        _, v = decode("V01T64*0A2G141$052*H0,2GH1,1G003")
        self.assertEqual(v, [10, 10, 20, 10, 10, 20, 5, 5, 0, 0, 0])

    def test_nested_phrase(self):
        # phrase1 references phrase0
        _, v = decode("V01T64*0A1$H0,3G051*H1,1")
        self.assertEqual(v, [10, 10, 10, 5])

    def test_missing_separator_glitch(self):
        # "0H1,1": stray digit glued to an H-reference (seen in real data)
        _, v = decode("V01T64*0A1$052*141G0H1,1")
        self.assertEqual(v, [20, 0, 5, 5])

    def test_missing_repeat_glitch(self):
        _, v = decode("V01T64*0A2*H0,G051")
        self.assertEqual(v, [10, 10, 5])

    def test_bad_ref_is_ignored(self):
        self.assertEqual(decode("V01T64*0A1*H9,1G051")[1], [5])


if __name__ == "__main__":
    unittest.main()
