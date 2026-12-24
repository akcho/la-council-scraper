"""Run with: python -m unittest test_vote_check"""
import unittest

import vote_check as vc

ROW = """<tr class="evenclass">
<td width="16"><a href="votedetails.cfm?voteid={id}&rnd=0.2"><img src="x.gif"></a></td>
<td class="info">12/15/2026</td><td class="info">{item}</td>
<td class="info">24-1347 Citywide</td><td class="info">{ayes}</td>
<td class="info">{noes}</td><td class="info">1</td><td class="info"></td>
<td align="center"><a href="javascript:opendesc('1');"></a></td></tr>"""


def page(total, *rows):
    body = "".join(ROW.format(id=i, item=t, ayes=a, noes=n) for i, t, a, n in rows)
    return f"Your query returned {total} record(s)<table>{body}</table>"


VOTES = vc.parse_results(page(3, (1, "7", 13, 1), (2, "33", 13, 1), (3, "8SP", 14, 0)))[1]


class VoteCheckTest(unittest.TestCase):
    def tallies(self, text):
        return [t[:3] for t in vc.find_tallies([text])]

    def test_parse(self):
        self.assertEqual(VOTES[0]["ayes"], 13)
        self.assertEqual(VOTES[0]["file"], "24-1347")
        with self.assertRaises(vc.CityDataError):
            vc.parse_results("<html>Access denied</html>")

    def test_finds_council_counts_only(self):
        self.assertEqual(self.tallies("It passed 13-1 after a 3-0 committee vote."), [(13, 1, None)])
        self.assertEqual(self.tallies("Call 9-1-1. Open 10-4 p.m. for 8-5 days, $10-2, 26-1378."), [])
        self.assertEqual(self.tallies("**Item 33:** Passed 13–1 separately."), [(13, 1, "33")])
        self.assertEqual(self.tallies("Items 9, 10 and 12 through 29 passed 13-0."), [(13, 0, None)])

    def test_ignores_item_ranges(self):
        self.assertEqual(self.tallies("It approved items 1–3 (11-0) and 6–8 (14-0)."),
                         [(11, 0, None), (14, 0, None)])
        self.assertEqual(self.tallies("Items 6-8 passed 13-0."), [(13, 0, None)])

    def test_compare(self):
        def bad(text):
            return [p["ours"] for p in vc.compare(vc.find_tallies([text]), VOTES)]
        self.assertEqual(bad("Rejected 13-1. Item 33 passed 13-1. Item 8 passed 14-0."), [])
        self.assertEqual(bad("It passed 12-2."), ["12-2"])
        self.assertEqual(bad("Item 33 passed 14-0."), ["14-0"])
        self.assertEqual(bad("Item 99 passed 14-0."), [])

    def test_follows_pages(self):
        city = vc.CityVotes.__new__(vc.CityVotes)
        city.dates = {"2026-12-15": "x"}
        pages = {None: page(2, (1, "1", 14, 0)), 2: page(2, (2, "2", 11, 3))}
        city._request = lambda m, u, data, params: pages[params and params["page"]]
        vc.PAUSE_SECONDS = 0
        self.assertEqual([r["noes"] for r in city.votes("2026-12-15")], [0, 3])


if __name__ == "__main__":
    unittest.main()
