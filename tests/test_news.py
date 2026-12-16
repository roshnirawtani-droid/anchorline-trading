from app.services.alpaca import parse_ts
from app.services.news import parse_sec_feed

FEED = """<?xml version="1.0" encoding="ISO-8859-1" ?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry>
<title>8-K - Apple Inc. (0000320193) (Filer)</title>
<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/320193/000032019326000001-index.htm"/>
<summary type="html"> &lt;b&gt;Filed:&lt;/b&gt; 2026-12-15 &lt;b&gt;AccNo:&lt;/b&gt; 0000320193-26-000001 &lt;br&gt;Item 2.02: Results of Operations and Financial Condition&lt;br&gt;Item 9.01: Financial Statements and Exhibits</summary>
<updated>2026-12-15T16:30:12-05:00</updated>
<id>urn:tag:sec.gov,2008:accession-number=0000320193-26-000001</id>
</entry>
<entry>
<title>8-K - Private Co (0009999999) (Filer)</title>
<link href="https://www.sec.gov/x"/><summary>Item 8.01</summary><updated>2026-12-15T16:30:12-05:00</updated><id>x</id>
</entry>
</feed>"""


def test_sec_feed_maps_cik_to_ticker_and_skips_unlisted():
    items = parse_sec_feed(FEED, {320193: "AAPL"})
    assert len(items) == 1
    it = items[0]
    assert it["symbols"] == ["AAPL"] and "Item 2.02" in it["content"] and it["url"].startswith("https://www.sec.gov/")
    assert it["published_at"].hour == 21  # 16:30 ET -> 21:30 UTC


def test_parse_ts_handles_nanoseconds():
    assert parse_ts("2026-12-15T14:30:01.123456789Z").microsecond == 123456
