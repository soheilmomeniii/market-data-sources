---
name: market-data-sources
description: Pull crypto price history, candles, market cap or supply history, and funding, open interest or liquidations for a study, backtest or script from free sources, CoinGecko last. Use when someone says "get the daily history for…", "what were funding and OI at these entries", "take CoinGecko out of this script", or asks for a Hyperliquid, Solana DEX or Jupiter quote.
---

# Market data for studies and scripts

## When to use it, and when not
- Use it for data series a study, backtest or script needs, for switching a script off CoinGecko, and for venue quotes (Hyperliquid spot or perp, a Solana mint, a Jupiter size quote).
- Not for a single latest price when `scripts/live_price.py` is enough. Not for unlock schedules.

## Steps
1. Write down the series, start and end dates, interval and venue before any call, because free plans cut history short: CoinPaprika and CoinGecko return only the last 365 days of daily data, and a window you did not plan becomes a silent gap.
2. Pick the source from the table below. Fetch one sample and print its keys before a bulk pull, because the field you expect may not be there (CoinPaprika's bulk `/v1/tickers` has no `circulating_supply`).
3. Fetch with a 10 to 30 s timeout per request, at most 1 request per second per host, backoff 2 s then 5 s on 429 or 5xx, then the next source, because one stuck host otherwise stalls the whole job. Write a cache file only after a good response, because an empty file from a failed request is later read as data. Run any pull longer than about 2 minutes in the background with a progress file, because a tool call stops at 300 s.
4. Use the venue that was traded. If you use another venue's data, say so next to the number, because Binance funding is not Hyperliquid funding.
5. Coinalyze needs `COINALYZE_API_KEY` in the environment of that one command, because a key in a file or a log is a leak. Find exact market ids with `python3 scripts/market_data.py coinalyze markets BTC` first; at most 20 ids per call, 40 calls per minute. Skip Coinalyze when there is no key, and use the public exchange endpoints instead.
6. To take CoinGecko out of a script: grep for `api.coingecko.com`, switch each call to the table order, run the script once with CoinGecko unreachable, and report which source now serves each number.

| Need | 1st | 2nd | 3rd | Last |
|---|---|---|---|---|
| Daily or intraday price history, any length | Binance spot or perp klines (1000 bars per call, page by `startTime`) | Bybit, OKX or Hyperliquid candles | Coinbase candles; blockchain.info for BTC before 2017 | CoinGecko |
| Market cap or supply history | CoinPaprika `/v1/tickers/<id>/historical` (last 365 days only) | price × supply from DefiLlama emissions data | none | CoinGecko `market_chart` (also 365 days). Say the window. |
| Market cap and supply now, many coins | DefiLlama `POST coins.llama.fi/mcaps` | CoinPaprika `/v1/tickers` (market_cap; supply = market_cap / price) | Coinlore tickers (`csupply`; suspect, was 29% off BTC on 6 Dec) | CoinGecko |
| 24h volume | Binance `/ticker/24hr` | CoinPaprika `/v1/tickers` `volume_24h` | Coinlore | CoinGecko |
| Funding, open interest, liquidations | Coinalyze: `scripts/market_data.py coinalyze ...` (liquidations: last 168 h only). Needs a key. | Binance, Bybit, OKX or Hyperliquid public endpoints | none | none |
| Liquidation clusters by price level, past dates | No free source. Write "no data". | | | |
| Venue quote now | `scripts/live_price.py --market hl-spot HYPE/USDC`, `--market hl-perp BTC`, `solana:<mint>` | `scripts/market_data.py jupiter <in> <out> <amount> --input-decimals N --output-decimals N` (size quote, no wallet) | | |

Scripts need no packages. They live in `scripts/`. In zsh, pass `--market` and its value as separate words.

## Before you finish
- Every number or series names its source, venue, interval and UTC date range.
- The window delivered matches the window asked. Missing coins, dates and empty hourly bars are listed, and data you could not get says "no data".
- If CoinGecko served anything, the answer says which series and why the free sources failed.
- For a changed script: `grep -n "api.coingecko.com"` finds nothing outside the last fallback, labels such as "(CoinGecko)" match the real source, and one run with CoinGecko blocked passed.
- No 0-byte cache files, and no API key in any file, log or answer.

## Mistakes already seen
- 25 Nov: CoinPaprika's bulk `/v1/tickers` was assumed to have `circulating_supply` (0 of 2,000 rows had it), and volume columns still said "(CoinGecko)" after the switch.
- 25 Nov: a script was reported as off CoinGecko while two lines still called it.
- 28 Nov: CoinPaprika refused history older than 365 days, so market-cap history covered 12 months.
- 5 Dec: nine slow pulls ran in the foreground past the 300 s limit. `open(p,'wb')` ran before the request, so 0-byte files were left that a skip-if-exists check would reuse.
- 5 Dec: a DEX quote used one thin pool instead of the deepest pool. The scripts now take the deepest pool with liquidity.
- 6 Dec: liquidation clusters within a price band at past entries have no free source. The hourly liquidation series can also come back empty. Saying "no data", and naming which venue the number is from, was the right result.
