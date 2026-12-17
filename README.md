# Confessions Bot

An anonymous confessions bot for Discord. Members use **`/confess`** or a button to open a pop-up form, and the bot posts what they write anonymously.

## How it works for members
- **Confess:** use **`/confess`** or press **Submit a confession** under any confession. A form pops up where you type your confession, and it's posted as "Anonymous Confession (#12)". Text only: no images or files.
- **Reply:** press **Reply** under a confession, or use **`/reply number:12`**. A form pops up, and your reply is posted anonymously in a thread under the confession. Press **Reply** under a reply to answer that reply ("↪ Replying to reply 2").
- Replies are numbered per confession (Reply 1, Reply 2, ...) and **do not use up confession numbers**.
- Bans and cooldowns are checked before the form opens, so nobody types for nothing. If a post is rejected (too long, blocked word), the member sees why, along with their text so it isn't lost.
- `/confess` has no options: type it, press Enter, and the form pops up. If a server has several confession channels, the confession goes to the channel where `/confess` was used (or the only one, if there's just one).

**Tip:** the thread is for anonymous replies. To stop people typing in it under their own names, edit the confession channel's permissions and turn **Send Messages in Threads** off for @everyone. The bot can still post replies there.

## Settings panel
Run **`/confessions setup`**. Only you can see the panel it opens:
- **Dropdowns** listing your server's channels: confession channel(s), mod log channel (shows who posted), review channel
- **🛡️ Log in other server:** keep the mod log in a channel of a different server (see below)
- **On/off buttons:** Review, Replies, Review DMs (tell members when their confession is approved or denied), Report button
- **⏱️ Cooldowns & limits:** confession cooldown, reply cooldown, max length
- **🎨 Appearance:** confession title, reply title, footer text, confession colour, reply colour
- **🚫 Blocked words:** edit the whole list at once
- The panel also warns about missing permissions or deleted channels.

## Commands (all under `/confessions`)
| Command | What it does |
|---|---|
| `setup` | The settings panel |
| `panel` | Post a "Submit a confession" button in the current channel |
| `settings` | Show all settings |
| `add-channel` / `remove-channel` | Confession channels (you can have several) |
| `log-channel [channel] [channel_id]` | Channel where mods see who posted every confession and reply. Use `channel_id` for a channel in another server |
| `review enabled channel` | Mods approve or deny confessions before they go public |
| `replies` / `review-dms` / `report-button` | Turn each feature on or off |
| `limits cooldown reply_cooldown max_length` | Cooldowns (seconds) and length limit |
| `appearance confession_title reply_title footer color reply_color` | How posts look. Use `footer:none` to remove the footer |
| `block-word` / `unblock-word` | Blocked words or phrases |
| `reveal number [reply]` | Privately see who wrote a confession or reply. The lookup is logged |
| `delete number [reply]` | Delete a confession (and its thread) or a single reply |
| `ban number [reply] [reason]` | Ban the author without revealing them to anyone else |
| `unban number [reply]` / `unban-user user` | Lift a ban |
| `bans` | List banned members |
| `reset [clear_bans]` | Reset every setting after a confirm button. Past confessions and numbering are kept |

Use the `reply` option to target a reply. For example, `/confessions reveal number:12 reply:3` looks up Reply 3 on confession #12.

Replies don't go through review. They're posted straight away and still logged for mods.

## Setup

### 1. Create the bot
1. Go to https://discord.com/developers/applications and click **New Application**.
2. Open **Bot**, click **Reset Token** and copy the token.
3. No privileged intents are needed. You can turn **Message Content Intent** back off if you turned it on for the previous version.

### 2. Invite it
Replace `YOUR_APP_ID` with the Application ID from **General Information**:
```
https://discord.com/oauth2/authorize?client_id=YOUR_APP_ID&scope=bot+applications.commands&permissions=326417599488
```
This gives the bot: View Channels, Send Messages, Embed Links, Read Message History, Create Public Threads, Send Messages in Threads, and Manage Threads (used by `/confessions delete` to remove a confession's thread).

If the bot is already in your server, open the link again to add the new permissions. You don't need to kick it first.

### 3. Run it
You need Python 3.10 or newer.
```bash
pip install -r requirements.txt
cp .env.example .env        # on Windows: copy .env.example .env
# put your token (and optionally your server ID) in .env
python bot.py
```
The bot registers its slash commands for every server it's in each time it starts. If you see an old version of a command (for example `/confess` with message and image options), restart the bot, then press **Ctrl+R** in Discord (or fully close and reopen the app) to refresh its command list.

`DEV_GUILD_ID` is only used to remove duplicate commands left by older versions in that one server. You can leave it empty.

### 4. Configure
Run `/confessions setup` and pick your channels. Optionally run `/confessions panel` in the confession channel to post a Submit button.

## Mod log in a different server
You can keep the mod log in a separate server, for example a private staff server.
1. Invite the bot to the staff server too, with the same invite link as above. It only needs View Channels, Send Messages and Embed Links there.
2. In the staff server, make a text channel only your mods can see, and make sure the bot can see and post in it.
3. Copy the channel's ID: turn on **Developer Mode** (User Settings → Advanced), then right-click the channel → **Copy Channel ID**. Copying the channel's link works too.
4. In your confessions server, run `/confessions setup`, press **🛡️ Log in other server** and paste the ID. Or run `/confessions log-channel channel_id:<the ID>`.
5. The bot posts a short "this channel is now the mod log" message there. From then on every confession, reply, reveal, delete, ban and report is logged there, with the server name in the footer.

You need **Manage Server** in both servers to do this. To move the log back, pick a channel in the dropdown, or clear the field to turn logging off. Several servers can share one log channel; the footer tells them apart. Commands like `/confessions reveal` still have to be run in the confessions server.

## Who can use the mod commands
By default only members with **Manage Server** see `/confessions`. To let moderators use it, go to **Server Settings → Integrations → (your bot)** and allow their role. The Approve/Deny buttons need **Manage Messages**.

## Privacy note
When a log channel is set, the confirmation members see after posting tells them that moderators can see who posted. Keep the log channel mods-only, and mention it in your server rules.

## Hosting
The Developer Portal only registers the bot. It has to run on something you control (your PC for testing, a VPS such as EC2 or Lightsail, or a Raspberry Pi). All data lives in `confessions.db`, so back it up. Updating from an earlier version keeps your settings, bans and numbering.
