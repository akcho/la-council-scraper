"""Run with: python -m unittest test_get_transcripts"""
import unittest

from get_transcripts import parse_vtt

HEADER = "WEBVTT\nKind: captions\nLanguage: en\n\n"


def cues(*texts):
    return HEADER + "\n\n".join(
        f"00:00:0{i}.000 --> 00:00:0{i + 1}.000 align:start position:0%\n{t}" for i, t in enumerate(texts)) + "\n"


class ParseVttTest(unittest.TestCase):
    def test_scrolling_captions_keep_each_line_once(self):
        vtt = cues(" \ntabulate<00:00:00.500><c> the vote.</c>", "tabulate the vote.\n ",
                   "tabulate the vote.\n14<00:00:02.500><c> ayes.</c>", "14 ayes.\n ",
                   "14 ayes.\nNext item.")
        self.assertEqual(parse_vtt(vtt), "tabulate the vote. 14 ayes. Next item.")

    def test_keeps_lines_really_said_twice(self):
        vtt = cues("Aye.\n ", "Aye.\nAye.", "Aye.\n ", "Aye.\nNo.")
        self.assertEqual(parse_vtt(vtt), "Aye. Aye. No.")

    def test_keeps_numbers_and_times(self):
        self.assertEqual(parse_vtt(cues("14", "10:00 a.m. on item", "118")), "14 10:00 a.m. on item 118")

    def test_plain_captions(self):
        self.assertEqual(parse_vtt(cues("Good morning.", "Please call\nthe roll.")),
                         "Good morning. Please call the roll.")


if __name__ == "__main__":
    unittest.main()
