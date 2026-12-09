# BTC 15-minute Polymarket prediction bot (alert-only)

About 60 seconds **before each Polymarket "Bitcoin Up or Down" 15-minute window starts**, this bot sends you an **UP or DOWN call** for that next window. It builds the call from:

1. Binance: order book imbalance, buy/sell (taker) flow, 5-minute momentum, funding rate, big trades.
2. Polymarket: the next market's Up/Down prices, big trades in that market, and any wallets you track.
3. News headlines (low weight).

It then compares its probability with the Polymarket price. The message says **BET** (it sees an edge) or **NO EDGE, skip**, but you always get the UP/DOWN call. Every call and its real result are logged, so you can see whether it actually works.

**It never places bets.** You bet manually. It needs no API keys except Telegram, and it costs nothing to run beyond your VPS. It uses no AI model at runtime.

## Read this first (honest status)

- **A call made before the window starts is the hardest version of this problem.** There is no strike price yet, so the bot starts from a 50/50 coin flip and only the factors can tilt it. Expect most calls to be 52 to 60 percent at best, and many windows will say NO EDGE. The strong signal in this kind of market, price versus strike late in the window, does not exist yet at that moment. An optional in-window mode that uses it is in the code and off by default (see `config.yaml`, `checkpoints_seconds_left`).
- **Not tested against the live APIs.** It was built in a sandbox that could not reach Binance or Polymarket. It was tested against a fake local server that mimics them, plus 32 unit and integration tests. Step 2 below (`python -m bot.check`) is how you find out if anything differs in real life. Send me the output if anything fails.
- **15-minute BTC is close to a coin flip.** Fees and spread eat small edges. The factor weights in `config.yaml` are starting guesses, not tuned values. Treat every alert as paper trading until the scorecard says otherwise.
- **Strike proxy (in-window mode only).** Polymarket resolves from a Chainlink price. The bot uses the Binance 1-minute open at window start as the "price to beat". It can differ by a few dollars, which matters when BTC is close to the strike. Always compare with the "Price to beat" on the Polymarket page before betting.
- **Assumptions to verify with `bot.check`:** the next window's market already exists on Polymarket about 60 seconds before it starts (if it does not, the call still arrives but says no price is available), market slug format `btc-updown-15m-<window start unix time>`, and the field names used by the Polymarket Gamma, CLOB and data APIs.
- **Fees:** `fee_buffer` in `config.yaml` is a guess. Check Polymarket's current fee schedule for these markets and adjust it.
- Not included: liquidation stream, paid on-chain whale data, auto-trading.

## 1. Put it on GitHub (from your computer)

```bash
cd btc15-bot
git init
git add .
git commit -m "BTC 15m prediction bot"
# create an empty PRIVATE repo on github.com first, then:
git remote add origin https://github.com/YOUR_USER/btc15-bot.git
git branch -M main
git push -u origin main
```

`.env` and the database are in `.gitignore`, so secrets are never pushed.

## 2. Set up on the VPS

```bash
ssh root@YOUR_VPS_IP
apt update && apt install -y python3-venv git
git clone https://github.com/YOUR_USER/btc15-bot.git
cd btc15-bot
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
cp .env.example .env
nano .env          # paste TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_IDS, save with Ctrl+O, Enter, Ctrl+X
./venv/bin/python -m bot.check
```

`bot.check` tests every data source from your VPS and shows what the model thinks right now. What to look for:

- Binance shows `HTTP 451`: that server region is blocked. Change `hosts.spot` in `config.yaml` to `https://data-api.binance.vision`, or create the VPS in another region. Futures has no alternative, so futures factors would be skipped.
- Polymarket market lookup fails: send me the output, the slug or API format may have changed.
- Compare the printed strike with "Price to beat" on the current Polymarket market.

To tag your own Polymarket whales, put wallet addresses under `whales.tracked_wallets` in `config.yaml`. You can also add scheduled macro events (FOMC, CPI) under `decision.macro_events_utc`.

## 3. Run it as a service

```bash
cp deploy/btc15-bot.service /etc/systemd/system/
# if you cloned somewhere other than /root/btc15-bot, edit the two paths in that file first
systemctl daemon-reload
systemctl enable --now btc15-bot
systemctl status btc15-bot
journalctl -u btc15-bot -f        # live logs, Ctrl+C to leave
```

Stop / restart: `systemctl stop btc15-bot`, `systemctl restart btc15-bot`.

**Updating after code or config changes:**

```bash
cd /root/btc15-bot && git pull && systemctl restart btc15-bot
```

## 4. Read the scorecard

```bash
./venv/bin/python -m bot.report --hours 168      # last 7 days
```

It also arrives on Telegram every day at 7:00 am Trinidad time. It shows:

- **Brier score** for the plain baseline vs the full model (0.250 = coin flip, lower is better). If the full model is not beating the baseline, the extra factors are not helping.
- Paper profit after fees for the verdicts that said BET. (If you turn on the in-window mode it is split per timing, such as 4:00 left.)
- Results of the alerts it actually sent, and a verdict that stays cautious until there are 100+ scored alerts.

Do not use real money on the signals until you have 300+ scored BET verdicts, positive results after fees, and the result holds across several different days.

## 5. Comparing with another AI's bot

Run both in paper mode for the same period, with separate Telegram bots or chats (the `bot_name` setting in `config.yaml` tags each message). Compare on:

- number of alerts and how many were scored
- Brier score (calibration)
- paper ROI after the **same** fee assumption
- how often the data feeds failed

Judge them over at least a week and a few hundred windows. A few days of wins or losses means nothing here.

## Files

- `config.yaml`: every setting and weight
- `bot/main.py`: main loop, alerts, result tracking, daily summary, health warnings
- `bot/engine.py`: features, baseline probability, adjustment, bet decision and filters
- `bot/binance.py`, `bot/polymarket.py`, `bot/whales.py`, `bot/news.py`: data collectors
- `bot/store.py`, `bot/report.py`: logging and scorecard
- `bot/check.py`: connectivity and live-view check
- `tests/`: unit tests and a fake-API integration test (`pip install pytest` then `pytest`)
