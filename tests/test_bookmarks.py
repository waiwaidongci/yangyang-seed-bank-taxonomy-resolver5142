"""Bookmarked name-search results are paged under each day's loan controls.

A bookmark freezes the ranking of the initial search.  Turning a new page
skips holdings that the day's controls no longer allow and backfills from
below; it stops at the end of the frozen ranking.  Opening the same bookmark
concurrently and retrying a dropped connection both count as one page.
Re-reading a turned page blanks closed positions in place and never pulls
later holdings forward.
"""
from concurrent.futures import ThreadPoolExecutor

from tests.business_support import RoutedCase

OPEN, STATUS, TURN, READ = 22, 23, 24, 25


class BookmarkedPaging(RoutedCase):
    records = {
        "SOURCE-D": ("Solanum lycopersicum", 86),
        "SOURCE-A": ("Solanum lycopersicum", 84),
        "SOURCE-E": ("Lycopersicon esculentum", 83),
        "SOURCE-B": ("Lycopersicon esculentum", 82),
        "SOURCE-C": ("Lycopersicon lycopersicum", 81),
    }

    def rank_population(self):
        self.set_policy()
        for index, (key, (name, viability)) in enumerate(self.records.items()):
            self.submit(1, key=key, record=self.spec["record"] | {
                "name": name, "accession": f"TOM-{index}", "viability": viability,
            })
            self.approve(1, key=key, begins="2026-10-02")

    def open_bookmark(self, page_size=2, client_ref="bm-1", **criteria):
        data = self.query(criteria=self.spec["criteria"] | criteria)
        return self.call(OPEN, data | {"page_size": page_size, "client": "lab",
                                       "client_ref": client_ref})

    def turn(self, bookmark, page, day=None):
        return self.call(TURN, {"bookmark": self.identifier(bookmark), "page": page,
                                "day": day or self.day})

    def read(self, bookmark, page, day=None):
        return self.call(READ, {"bookmark": self.identifier(bookmark), "page": page,
                                "day": day or self.day})

    @staticmethod
    def identifier(bookmark):
        return bookmark["bookmark"] if isinstance(bookmark, dict) else bookmark

    def block(self, key, version=2, begins=None):
        self.approve(version, key=key, config=self.spec["block"],
                     begins=begins or self.day)

    def test_open_freezes_the_initial_ranking_and_replays(self):
        self.rank_population()
        bookmark = self.open_bookmark()
        self.assertEqual(bookmark["total"], 5)
        self.assertEqual((bookmark["cursor"], bookmark["next_page"]), (0, 1))
        self.assertFalse(bookmark["done"])
        again = self.open_bookmark()
        self.assertEqual(again["bookmark"], bookmark["bookmark"])
        self.assertTrue(again["replayed"])

    def test_only_holdings_from_the_initial_search_are_paged(self):
        self.rank_population()
        bookmark = self.open_bookmark(page_size=5)
        self.submit(1, key="SOURCE-F", record=self.spec["record"] | {
            "name": "Solanum lycopersicum", "accession": "TOM-9", "viability": 99,
        })
        self.approve(1, key="SOURCE-F", begins="2026-10-02")
        page = self.turn(bookmark["bookmark"], 1)
        keys = [slot["key"] for slot in page["slots"]]
        self.assertNotIn("SOURCE-F", keys)
        self.assertEqual(len(keys), 5)

    def test_rank_order_follows_the_score_at_open_time(self):
        self.rank_population()
        bookmark = self.open_bookmark(page_size=5)
        page = self.turn(bookmark["bookmark"], 1)
        self.assertEqual([slot["rank"] for slot in page["slots"]], [1, 2, 3, 4, 5])
        self.assertEqual([slot["key"] for slot in page["slots"]], list(self.records))
        self.assertEqual(page["skipped"], 0)

    def test_turn_skips_holdings_that_cannot_be_borrowed_and_backfills(self):
        self.rank_population()
        bookmark = self.open_bookmark(page_size=2)
        self.block("SOURCE-A")
        page = self.turn(bookmark["bookmark"], 1)
        self.assertEqual([slot["key"] for slot in page["slots"]],
                         ["SOURCE-D", "SOURCE-E"])
        self.assertEqual(page["ranks"], [1, 3])
        self.assertEqual(page["skipped"], 1)
        self.assertEqual(page["count"], 2)

    def test_rereading_a_page_blanks_a_closed_slot_without_backfilling(self):
        self.rank_population()
        bookmark = self.open_bookmark(page_size=2)
        first = self.turn(bookmark["bookmark"], 1)
        self.assertEqual([slot["key"] for slot in first["slots"]],
                         ["SOURCE-D", "SOURCE-A"])
        self.block("SOURCE-D")
        reread = self.read(bookmark["bookmark"], 1)
        self.assertEqual([slot and slot["key"] for slot in reread["slots"]],
                         [None, "SOURCE-A"])
        self.assertEqual(reread["blanked"], 1)
        self.assertEqual(reread["next_page"], 2)
        self.assertEqual(reread["cursor"], 2)
        self.assertEqual(reread["turned_on"], self.day)

    def test_rereading_never_pulls_later_holdings_forward(self):
        self.rank_population()
        bookmark = self.open_bookmark(page_size=2)
        first = self.turn(bookmark["bookmark"], 1)
        second = self.turn(bookmark["bookmark"], 2)
        later = second["slots"][0]["key"]
        for key in (first["slots"][0]["key"], first["slots"][1]["key"]):
            self.block(key)
        reread = self.read(bookmark["bookmark"], 1)
        self.assertEqual(reread["slots"], [None, None])
        self.assertEqual(reread["blanked"], 2)
        self.assertNotIn(later, [slot and slot["key"] for slot in reread["slots"]])
        self.assertEqual(reread["next_page"], 3)

    def test_next_page_continues_from_the_frozen_cursor(self):
        self.rank_population()
        bookmark = self.open_bookmark(page_size=2)
        first = self.turn(bookmark["bookmark"], 1)
        for key in (first["slots"][0]["key"], first["slots"][1]["key"]):
            self.block(key)
        second = self.turn(bookmark["bookmark"], 2)
        self.assertEqual(second["ranks"], [3, 4])
        self.assertEqual([slot["key"] for slot in second["slots"]],
                         ["SOURCE-E", "SOURCE-B"])
        self.assertEqual(second["skipped"], 0)

    def test_turn_under_a_later_day_reevaluates_the_same_holdings(self):
        self.rank_population()
        bookmark = self.open_bookmark(page_size=5)
        self.approve(2, key="SOURCE-D", config=self.spec["block"],
                     begins="2026-10-10")
        page = self.turn(bookmark["bookmark"], 1, day="2026-10-10")
        self.assertEqual(page["skipped"], 1)
        self.assertEqual(page["count"], 4)
        self.assertEqual([slot["key"] for slot in page["slots"]],
                         ["SOURCE-A", "SOURCE-E", "SOURCE-B", "SOURCE-C"])
        self.assertTrue(page["end"])

    def test_same_bookmark_opened_at_once_counts_one_page(self):
        self.rank_population()
        bookmark = self.open_bookmark(page_size=1)
        data = {"bookmark": bookmark["bookmark"], "page": 1, "day": self.day}
        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(
                lambda _: self.app.dispatch("turn-loan-bookmark-page", data),
                range(10),
            ))
        results = [result for result, _ in outcomes]
        self.assertEqual(sum(result["replayed"] for result in results), 9)
        self.assertEqual(len({tuple(slot["key"] for slot in result["slots"])
                              for result in results}), 1)
        self.assertEqual(len({result["cursor"] for result in results}), 1)
        status = self.call(STATUS, {"bookmark": bookmark["bookmark"]})
        self.assertEqual((status["last_page"], status["cursor"]), (1, 1))

    def test_concurrent_open_of_one_bookmark_yields_one_record(self):
        self.rank_population()
        data = self.query(criteria=self.spec["criteria"]) | {
            "page_size": 2, "client": "lab", "client_ref": "same-ref",
        }
        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(
                lambda _: self.app.dispatch("open-loan-bookmark", data), range(10),
            ))
        self.assertEqual(len({result["bookmark"] for result, _ in outcomes}), 1)
        self.assertEqual(sum(result["replayed"] for result, _ in outcomes), 9)

    def test_dropped_connection_retry_does_not_turn_another_page(self):
        self.rank_population()
        bookmark = self.open_bookmark(page_size=3)
        page = self.turn(bookmark["bookmark"], 1)
        retry = self.turn(bookmark["bookmark"], 1)
        self.assertEqual(retry["slots"], page["slots"])
        self.assertEqual(retry["ranks"], page["ranks"])
        self.assertEqual(retry["skipped"], page["skipped"])
        self.assertEqual(retry["blanked"], page["blanked"])
        self.assertTrue(retry["replayed"])
        status = self.call(STATUS, {"bookmark": bookmark["bookmark"]})
        self.assertEqual((status["last_page"], status["cursor"]), (1, 3))
        second = self.turn(bookmark["bookmark"], 2)
        self.assertEqual(second["ranks"], [4, 5])

    def test_paging_stops_at_the_end_of_the_frozen_ranking(self):
        self.rank_population()
        bookmark = self.open_bookmark(page_size=4)
        first = self.turn(bookmark["bookmark"], 1)
        self.assertEqual(first["ranks"], [1, 2, 3, 4])
        self.assertFalse(first["end"])
        last = self.turn(bookmark["bookmark"], 2)
        self.assertEqual(last["count"], 1)
        self.assertTrue(last["end"])
        self.assertIsNone(last["next_page"])
        beyond = self.turn(bookmark["bookmark"], 3)
        self.assertEqual(beyond["slots"], [])
        self.assertTrue(beyond["done"])
        self.assertIsNone(beyond["next_page"])
        status = self.call(STATUS, {"bookmark": bookmark["bookmark"]})
        self.assertEqual((status["done"], status["next_page"]), (True, None))

    def test_pages_must_be_turned_in_sequence(self):
        self.rank_population()
        bookmark = self.open_bookmark()
        code = self.rejects(409, TURN, {"bookmark": bookmark["bookmark"],
                                        "page": 2, "day": self.day})
        self.assertEqual(code, "page_out_of_order")

    def test_customer_reference_cannot_describe_two_bookmarks(self):
        self.rank_population()
        self.open_bookmark()
        changed = self.query(criteria=self.spec["criteria"] | {"quantity": 13})
        code = self.rejects(409, OPEN, changed | {"page_size": 2, "client": "lab",
                                                  "client_ref": "bm-1"})
        self.assertEqual(code, "bookmark_conflict")

    def test_bookmark_is_channel_scoped(self):
        self.rank_population()
        bookmark = self.open_bookmark()
        code = self.rejects(404, TURN, {"bookmark": bookmark["bookmark"],
                                        "page": 1, "day": self.day,
                                        "channel": "east"})
        self.assertEqual(code, "bookmark_unknown")

    def test_read_requires_a_turned_page(self):
        self.rank_population()
        bookmark = self.open_bookmark()
        code = self.rejects(404, READ, {"bookmark": bookmark["bookmark"],
                                        "page": 1, "day": self.day})
        self.assertEqual(code, "page_unknown")

    def test_turn_is_volatile_while_open_is_replayable(self):
        self.rank_population()
        bookmark = self.open_bookmark(page_size=1)
        first = self.app.dispatch("turn-loan-bookmark-page",
                                  {"bookmark": bookmark["bookmark"], "page": 1,
                                   "day": self.day}, "shared")[0]
        # The same Idempotency-Key on page 2 must still run: turns are volatile.
        second = self.app.dispatch("turn-loan-bookmark-page",
                                   {"bookmark": bookmark["bookmark"], "page": 2,
                                    "day": self.day}, "shared")
        self.assertFalse(second[1])
        self.assertEqual(first["page"], 1)
        self.assertEqual(second[0]["page"], 2)

    def test_open_rejects_an_unknown_taxonomy_day(self):
        self.rank_population()
        data = self.query(criteria=self.spec["criteria"], day="2026-09-30")
        code = self.rejects(409, OPEN, data | {"page_size": 2, "client": "lab",
                                               "client_ref": "early"})
        self.assertEqual(code, "policy_inactive")

    def test_retired_synonym_closes_the_query_positions(self):
        self.rank_population()
        bookmark = self.open_bookmark(page_size=5)
        self.turn(bookmark["bookmark"], 1)
        retired = {"accepted": ["Solanum lycopersicum", "Capsicum annuum"],
                   "synonyms": {}}
        self.set_policy(retired, "v3", "2026-10-11")
        # The frozen query name itself can no longer reach an accepted name.
        reread = self.read(bookmark["bookmark"], 1, day="2026-10-11")
        self.assertEqual(reread["slots"], [None] * 5)
        self.assertEqual(reread["blanked"], 5)
        self.assertTrue(reread["done"])
