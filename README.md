# uni-feed

Daily feed of university announcements (NTUA central, ΣΜΜΜ, Chemical, ECE, Mechanical, Naval, ΕΚΠΑ, Πάντειο).

- `feed.py` runs every morning on GitHub Actions (`.github/workflows/feed.yml`, ~05:30 Athens).
- Each announcement is recorded once, on the run where it first appears (`state/seen.json` remembers 90 days).
- `feed.json` holds the announcements first seen in the last 3 days, plus a per-site status. The 08:00 briefing reads it.
- Run it by hand: Actions tab → feed → Run workflow.
