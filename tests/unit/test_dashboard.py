from decimal import Decimal

import pytest

from cryptointel import dashboard
from cryptointel.config import Settings
from cryptointel.storage import Storage
from cryptointel.trading.ledger import Ledger

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402


def test_dashboard_shows_the_servers_account(tmp_path, monkeypatch):
    monkeypatch.setenv("CRYPTOINTEL_DATA_DIR", str(tmp_path))
    storage = Storage(Settings().database_path)
    ledger = Ledger(storage, 1234.5)
    ledger.mark_equity(Decimal("1234.5"))
    storage.close()
    page = AppTest.from_file(dashboard.__file__, default_timeout=30).run()
    assert not page.exception
    assert page.metric[0].value == "$1,234.50" and page.metric[1].value == "$0.00"
