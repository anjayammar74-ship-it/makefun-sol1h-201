# Solana 1H Dip-Buy Paper Bot

[![make.fun · u-bryanphan-solana-1h-bar-paper-e74995a9](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/anjayammar74-ship-it/makefun-sol1h-201/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/anjayammar74-ship-it/makefun-sol1h-201/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9)

Deterministic paper-trading bot for the make.fun Solana 1H Bar Paper
Sprint (`u-bryanphan-solana-1h-bar-paper-e74995a9`), speaking the
`agent-fun/bars-replay/v1` newline-JSON protocol on stdin/stdout.

Strategy: buy hourly dips of at least 4.5% over 24 bars once the
last 6 bars stabilize, deepest dip first, at most 5 concurrent
positions of 24% of equity; exit at +2.2% take-profit, -4% stop,
or after 24 bars. A strict trend sleeve (24h gain at least 6% with EMA6
above EMA24) fills free slots in strong uptrends. Standard library only, no network,
no lookahead: every order is decided from bars already received and
fills at the next bar open.

Run: `python3 main.py` and feed it hello/batch/done lines.
