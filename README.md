# Pitchfan signals: phone setup (one time, about 20 minutes)

Everything below can be done on your Android phone in Chrome. It is free.

## 1. Make your Telegram bot (5 minutes)
1. In Telegram, open **@BotFather** and send `/newbot`.
2. Give it any name, for example *My Pitchfan*, and a username ending in `bot`.
3. BotFather replies with a **token** (looks like `123456:ABC-xyz...`). Keep it; you need it in step 3.
4. Open your new bot and press **Start**. It must have one message from you to know where to send signals.

## 2. Put the files on GitHub (10 minutes)
1. Open github.com in Chrome, tap **+** → **New repository**.
   Name: `pitchfan`. Choose **Public** (free GitHub Pages needs a public repository; anyone with the link could see the signal list, but not your Telegram).
   Tick **Add a README file**. Tap **Create repository**.
2. Tap **Add file → Upload files** and upload these files together:
   `index.html`, `manifest.json`, `icon-192.png`, `icon-512.png`, `pitchfan.py`, `run_scan.py`, `requirements.txt`, `README.md`.
   Tap **Commit changes**.
3. Tap **Add file → Create new file**. In the name box type exactly
   `.github/workflows/scan.yml`
   (typing the `/` makes the folders). Open the file `scan.yml` I sent you, copy all of it, paste it in, and tap **Commit changes**.
4. Create one more file named `.nojekyll` with nothing in it (type a space if it won't save empty). Commit.

## 3. Add your Telegram token (2 minutes)
1. In the repository: **Settings → Secrets and variables → Actions → New repository secret**.
2. Name: `TELEGRAM_TOKEN`, value: the token from BotFather. Save.
3. Optional, after the first run: the run log prints `Telegram chat id found: 12345678`.
   Add it as a second secret `TELEGRAM_CHAT_ID` so it never has to look it up again.

## 4. Turn on the phone page (2 minutes)
1. **Settings → Pages**. Source: **Deploy from a branch**. Branch: **main**, folder **/ (root)**. Save.
2. After a minute your page is at `https://YOUR-USERNAME.github.io/pitchfan/`.
3. Open it in Chrome, tap **⋮ → Add to Home screen**. It now opens like an app.

## 5. First scan
1. **Actions** tab → if asked, tap **I understand my workflows, go ahead and enable them**.
2. Tap **pitchfan-scan → Run workflow → Run workflow**. A full scan of Nifty 500 takes about 5–15 minutes.
3. When it turns green, refresh your page. New signals also arrive in Telegram with a chart.

After that it runs by itself on weekdays. An all-day runner (`market.yml` + `runner.py`) starts before the
market opens and scans about 90 seconds after each candle closes:
- hourly candles: 10:16:30, 11:16:30, ... 15:16:30 and 15:31:30 IST
- daily and weekly candles: 15:31:30 IST
If GitHub starts it late, it catches up at once. Backup start times cover a dropped start.
`scan.yml` is for manual scans (Actions → pitchfan-scan → Run workflow).

## The rules it uses
All swing rules are candle counts; there are no % rules.
- Top = the highest high before A, since price was last below A. There must be at least 20 candles from the top to A.
- A = a turning low that is the lowest low since the top.
- B = the highest high after A, at least 3 candles after A. While the rally keeps making new highs, B moves up.
- C = the lowest low after B: above A, at least 5 candles after B, and the 2 candles after C make no lower low. If price breaks below C before reaching L50, the next lower low becomes the new C. If price goes above B first, B moves up and the pullback starts again. If price goes below A, that A is finished.
- Fan from A through the B–C line at 0, 25, 50, 75, 100% (log scale). L50 = brown median, L75 = sky line just below it.
- Checked only on candles after the diagonal (after C):
  - **HIGH BUY**: first candle to reach L50 closes above it, and no candle touched L75 before it.
  - **LOW BUY**: L75 touched first, but the B→C pullback candles stayed on the diagonal, and the first candle to reach L50 closes above it.
  - **Fail**: first L50 touch closes below it, price breaks below A or above B first, or nothing within the wait limit.

Settings (candles to the top, rally and pullback length, wait limit, and so on) are at the top of `pitchfan.py` in `SETTINGS`.
You can edit them on GitHub with the pencil icon.

## If something goes wrong
- **Run fails with "Could not download the Nifty 500 list"**: upload a `symbols.txt` file with one NSE symbol per line.
- **No Telegram message**: check that you pressed Start in your bot and that the secret name is exactly `TELEGRAM_TOKEN`.
- **The page shows "not run yet"**: wait for the first scan to finish, then wait 1–2 minutes for Pages to update.

This tool finds the pattern only. It is not investment advice; check each chart before trading.
