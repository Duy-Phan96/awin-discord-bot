# Awin Affiliate Bot

A standalone Discord bot that posts current offers and vouchers of joined Awin partners by category.

The first version runs on one Discord server.

## Use

`/awin` opens a private menu for members with the **Manage Server** permission. It connects the Awin account, refreshes the offers and shows a preview of each post. The bot refreshes the offers every six hours by itself.

### Categories

A category posts offers of chosen partners in one channel.

1. Open **Categories**, press **New category** and choose the partners.
2. Choose the channel. **Use this channel** takes the one in which the menu is open. 🔒 marks channels in which the bot may not post yet.
3. Adjust the **Rules** if needed: hours between posts, posts in 24 hours, regions, vouchers only, and international or German shops.
4. Open the **Preview** and press **Start**. **Pause** and **Pause all** stop it again.

A voucher post says what the voucher applies to: the whole shop or all orders when the shop's own text says so without exceptions, otherwise a neutral pointer to the shop's terms. Awin has no product field.

Each post has a picture that the bot draws itself: the shop's logo, which Awin supplies, and the benefit on a background in the colour of the logo. The logo is only scaled, because partners do not allow edited logos. Without a logo, or with a black and white one, the picture uses the bot's own colour. Without the **Attach Files** permission the post goes out without the picture. The font is Montserrat (`awin_bot/fonts/OFL.txt`).

The bot never posts an expired offer. It does not repeat an offer in a category or in a channel. The same title and code under a new id counts as a repeat for 90 days. If Discord does not confirm a post, the offer is skipped instead of sent again. After a restart the bot continues where it stopped.

**Partners > Add new partners automatically** adds every partner that joins later. Partners you remove stay out.

**Set up coupon channel** creates a category for vouchers of all partners and, if the bot has the **Manage Channels** permission, the channel `random-coupons`. If a channel with this name exists, also with an emoji such as `🎟・random-coupons`, it is used instead. `AWIN_EXCLUDED_PARTNERS` lists partners that it leaves out. Press **Start** in the preview to begin.

**Export file** saves the partners and rules as JSON. An imported category is paused.

## Run

The bot needs Python 3.12 or newer and a Discord application of its own. It needs no privileged intent and no open port.

```sh
python -m pip install -e .
python -m awin_bot
```

The settings come from environment variables. [.env.example](.env.example) lists them. The bot does not read an `.env` file by itself.

On the server the bot runs in Docker. [docs/SERVER.md](docs/SERVER.md) explains the setup in German.

## Develop

See [AGENTS.md](AGENTS.md).
