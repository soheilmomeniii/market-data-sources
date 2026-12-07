# market-data-sources

An agent skill that pulls crypto prices and history from free APIs.

Spot prices try Binance, then Hyperliquid, DefiLlama, and CoinPaprika. The same scripts cover Hyperliquid perps and spot, a Solana token by mint address, candles, and a Jupiter quote for a given trade size. Funding, open interest, and liquidations can come from Coinalyze when you set `COINALYZE_API_KEY` for that command. The base price does not need a key.

Every quote names its source and time. A delayed quote is labelled. Quotes are reused for up to 20 seconds.

## Install

```
npx skills add soheilmomeniii/market-data-sources
```

## Usage

```
python3 skills/market-data-sources/scripts/live_price.py BTC ETH HYPE
python3 skills/market-data-sources/scripts/live_price.py --market hl-perp BTC
```

Python 3, standard library only. No packages to install.

## What is in it

```
skills/market-data-sources/
  SKILL.md
  scripts/live_price.py
  scripts/market_data.py
```
