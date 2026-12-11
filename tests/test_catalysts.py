from bot import catalysts


class FakeApi:
    intraday_delay = 16
    intraday_feed = "sip"

    def __init__(self):
        self.bar_syms = None

    def news(self, symbols, start=None, limit=500):
        return [{"created_at": "2026-12-11T12:00:00Z", "headline": "Acme to acquire Widget in $2 billion deal",
                 "summary": "", "source": "x", "symbols": ["ACME", "2914", "BRK.B", "ABC.TO"]}]

    def bars(self, syms, *a, **k):
        self.bar_syms = list(syms)
        return {}

    def snapshots(self, syms):
        return {}


def test_scan_skips_foreign_and_numeric_tickers():
    api = FakeApi()
    catalysts.scan(api, 18)
    assert api.bar_syms is not None and "2914" not in api.bar_syms and "ABC.TO" not in api.bar_syms
    assert "ACME" in api.bar_syms and "BRK.B" in api.bar_syms
