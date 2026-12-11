# mf-data

Public mutual fund data for the Mutual Fund Scheme Explorer page, refreshed by GitHub Actions.

| File | Contents | Updated | Script |
|---|---|---|---|
| `fund-data.json`, `fund-data/` | AUM, expense ratio, riskometer, benchmark, manager | daily | `fetch_fund_data.py` |
| `fund-ratings.json` | calculated 1-5 ratings | Sundays | `compute_ratings.py` |
| `stock-fundamentals.json`, `symbol-map.json` | P/E, P/B, dividend yield per stock | weekdays | `fetch_stock_fundamentals.py` |
| `amfi-fundamentals.json` | AUM and expense ratio from AMFI (not read by the current page) | Mondays | `fetch_amfi_fundamentals.py` |

Before publishing, `scripts/validate.py` rejects a file that is unreadable or much smaller than the last one.

Everything here is public. Never add passwords, API keys or personal data.

Not investment advice.
