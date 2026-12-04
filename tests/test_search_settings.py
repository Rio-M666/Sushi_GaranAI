"""検索まわりの設定(環境変数の読み取り・検索期間の制限)のテスト."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import garanai_client
from garanai_client import int_env, make_search_fn


class IntEnvTest(unittest.TestCase):
    def _read(self, value: str | None) -> int:
        env = {} if value is None else {"X_TEST_INT": value}
        with mock.patch.dict(os.environ, env, clear=False):
            if value is None:
                os.environ.pop("X_TEST_INT", None)
            return int_env("X_TEST_INT", 5, lo=1, hi=20)

    def test_unset_uses_default(self) -> None:
        self.assertEqual(self._read(None), 5)

    def test_non_numeric_uses_default(self) -> None:
        self.assertEqual(self._read("abc"), 5)

    def test_clamped_to_range(self) -> None:
        self.assertEqual(self._read("1000"), 20)
        self.assertEqual(self._read("0"), 1)
        self.assertEqual(self._read("7"), 7)


class MakeSearchFnTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(garanai_client, "search_garanai", return_value=[])
        self.search = patcher.start()
        self.addCleanup(patcher.stop)
        self.floor = (date.today() - timedelta(days=365)).isoformat()

    def _date_from_used(self, date_from: str | None) -> str:
        make_search_fn(365)("トヨタ 決算", date_from, 5)
        return self.search.call_args.args[1]

    def test_none_window_returns_plain_search(self) -> None:
        self.assertIs(make_search_fn(None), garanai_client.search_garanai)

    def test_no_date_from_uses_window_start(self) -> None:
        self.assertEqual(self._date_from_used(None), self.floor)

    def test_older_date_from_is_raised_to_window_start(self) -> None:
        self.assertEqual(self._date_from_used("2020-01-01"), self.floor)

    def test_newer_date_from_is_kept(self) -> None:
        newer = (date.today() - timedelta(days=10)).isoformat()
        self.assertEqual(self._date_from_used(newer), newer)

    def test_unparsable_date_from_uses_window_start(self) -> None:
        self.assertEqual(self._date_from_used("きのう"), self.floor)


if __name__ == "__main__":
    unittest.main()
