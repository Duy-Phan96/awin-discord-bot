# Instructions for coding agents

This repository is public. Never commit tokens, server names, addresses, e-mail addresses, account data, partner lists or judgements about partners. Local settings belong in the `.env` files and `local.conf` on the server.

## Rules

- Everything the bot shows in Discord is in English.
- Every public post starts with `Anzeige · Ad` and says that a purchase earns a commission. This label is the only German text in posts.
- Show only prices, discounts and codes that Awin supplies. No scraping, nothing invented.
- Never post an expired offer, and never repeat an offer after an unclear send.
- The Awin and Discord tokens come from the environment. Never put them in code, logs, tests, URLs or Discord.
- The Awin token goes into the `Authorization` header only.
- Tests run offline and use fake data.
- Keep pull requests small. Merging, releasing and going live need the owner's approval.

## Structure

- `awin_api.py`, `http.py`: Awin requests.
- `offers.py`, `rendering.py`: normalized offer and its Discord post.
- `database.py`: SQLite. Append migrations, never edit released ones.
- `offer_service.py`: account, partners and offer refresh.
- `scheduler.py`: background work, driven by times in the database.
- `categories.py`: category settings and the JSON file format.
- `presets.py`: the ready-made coupon category. The partner lists for it come from the environment.
- `selection.py`: which offer comes next. `posting.py`: start, pause and posting without repeats.
- `channels.py`: permission check and sending. `panels.py`: base of the private menus.
- `home.py`, `category_panels.py`: the menus. `bot.py`: connection and the `/awin` command.

Data is stored per Discord server ID, although the bot currently serves one server.

## Checks

```sh
python -m pip install -e ".[dev]"
ruff check . && ruff format --check . && python -m pytest
```

The tests click through the menus with the stand-ins in `tests/discord_fakes.py`. They do not replace a test on a real Discord server.

## Roadmap

- English note in posts of German shops, later with a flag.
- Banners and banner campaigns.
- Several Discord servers. Each owner needs an Awin account of their own, and the tokens must be stored encrypted.
