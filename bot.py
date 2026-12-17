"""Confessions bot.

Members use /confess (or the "Submit a confession" button) to open a pop-up form. What they write is
posted anonymously. Replies are made with the Reply button or /reply, also through a pop-up form, and go into
a thread under the confession. Replies are numbered per confession and never use up a confession number.
Text only: no images or files.

Run:  python bot.py   (needs DISCORD_TOKEN in .env)
"""
from __future__ import annotations

import logging
import os
import re
import time
from typing import Any, Optional

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from db import Database

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
DEV_GUILD_ID = (os.getenv("DEV_GUILD_ID") or "").strip()  # optional: commands appear instantly in this server
DB_PATH = os.getenv("DB_PATH", "confessions.db")

NO_MENTIONS = discord.AllowedMentions.none()
GREEN, RED, ORANGE = 0x57F287, 0xED4245, 0xFEE75C

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("confessions")


class ConfessionsBot(commands.Bot):
    def __init__(self) -> None:
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default(),
                         help_command=None)
        self.db = Database(DB_PATH)
        self.last_post: dict[tuple[int, int, str], float] = {}
        self.failed_connects = 0

    async def setup_hook(self) -> None:
        await self.db.connect()
        # Persistent views: buttons keep working after the bot restarts.
        self.add_view(ConfessionView())
        self.add_view(PanelView())
        self.add_view(ReviewView())
        try:
            # Register the commands for every server the bot is in. This also replaces any old versions
            # (for example an older /confess with message and image options).
            synced = await self.tree.sync()
            log.info("Synced %d slash commands for all servers.", len(synced))
            if DEV_GUILD_ID:
                # Older versions put a second copy of the commands in this server only. Remove it so
                # members don't see /confess twice. Leave DEV_GUILD_ID set once so this runs, then it
                # does no harm to keep it.
                guild = discord.Object(id=int(DEV_GUILD_ID))
                self.tree.clear_commands(guild=guild)
                await self.tree.sync(guild=guild)
                log.info("Removed old server-only command copies from server %s.", DEV_GUILD_ID)
        except discord.Forbidden:
            log.error("Couldn't register slash commands in server %s. Re-invite the bot with the "
                      "'applications.commands' scope (see README), then restart.", DEV_GUILD_ID)
        except ValueError:
            log.error("DEV_GUILD_ID in .env must be the numeric server ID, got %r.", DEV_GUILD_ID)
        try:
            _, _, limit = await self.http.get_bot_gateway()
            log.info("Discord logins left today: %s of %s (resets in %d min).", limit["remaining"], limit["total"],
                     limit["reset_after"] // 60000)
            if limit["remaining"] < 50:
                log.warning("Very few logins left. If they run out, Discord may reset your bot token.")
        except Exception:
            pass

    async def on_ready(self) -> None:
        self.failed_connects = 0
        log.info("Logged in as %s (%s) in %d servers", self.user, self.user.id, len(self.guilds))

    async def on_resumed(self) -> None:
        self.failed_connects = 0

    async def on_disconnect(self) -> None:
        # Stop instead of looping if Discord keeps rejecting the login. Every retry uses up one of the
        # bot's daily logins, and running out can get the token reset.
        self.failed_connects += 1
        if self.failed_connects >= 5:
            log.error("Discord rejected the connection %d times in a row, so I'm stopping. The usual cause is "
                      "another copy of this bot running with the same token (another terminal, your PC, or "
                      "a server like EC2). Stop the other copies or reset the token in the Developer Portal, "
                      "wait a minute, then start ONE copy.", self.failed_connects)
            await self.close()

    async def close(self) -> None:
        await self.db.close()
        await super().close()


bot = ConfessionsBot()


# ======================================================================
# Helpers
# ======================================================================
async def say(interaction: discord.Interaction, text: str) -> None:
    """Send an ephemeral message whether or not the interaction was already answered."""
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


async def dm(user: discord.abc.User, text: str) -> None:
    try:
        await user.send(text[:2000], allowed_mentions=NO_MENTIONS)
    except discord.HTTPException:
        pass  # DMs closed


def quote_back(content: str) -> str:
    """Return the member's own text so a rejected post isn't lost."""
    return f"\n\nHere's what you wrote, so you don't lose it:\n>>> {content[:1500]}" if content else ""


def find_blocked_word(content: str, words: list[str]) -> Optional[str]:
    for word in words:
        if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", content, re.IGNORECASE):
            return word
    return None


def parse_color(text: str) -> Optional[int]:
    match = re.fullmatch(r"#?([0-9a-fA-F]{6})", text.strip())
    return int(match.group(1), 16) if match else None


async def resolve_channel(guild: discord.Guild, channel_id: Optional[int]):
    if not channel_id:
        return None
    channel = guild.get_channel_or_thread(channel_id)
    if channel is None:
        try:
            channel = await guild.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden):
            return None
    return channel


async def resolve_log_channel(guild: discord.Guild, cfg: dict[str, Any]):
    """The mod log channel. It can be in this server or in another server the bot is in."""
    channel_id = cfg["log_channel_id"]
    if not channel_id:
        return None
    channel = guild.get_channel_or_thread(channel_id) or bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None
    return channel if isinstance(channel, (discord.TextChannel, discord.Thread)) else None


def describe_log_channel(guild: discord.Guild, channel_id: Optional[int]) -> str:
    """How the settings show the log channel: a mention here, or name and server if it's elsewhere."""
    if not channel_id:
        return "Off"
    if guild.get_channel_or_thread(channel_id):
        return f"<#{channel_id}>"
    channel = bot.get_channel(channel_id)
    if isinstance(channel, (discord.TextChannel, discord.Thread)):
        return f"#{channel.name} in **{channel.guild.name}** (another server)"
    return f"`{channel_id}` (I can't see this channel)"


CHANNEL_LINK = re.compile(r"discord(?:app)?\.com/channels/\d+/(\d+)")


async def set_log_channel_by_id(interaction: discord.Interaction, text: str) -> Optional[str]:
    """Check and save a log channel given as an ID or link. Returns an error message, or None if saved."""
    text = text.strip()
    match = CHANNEL_LINK.search(text)
    raw = match.group(1) if match else text.strip("<#>")
    if not raw.isdigit():
        return ("That isn't a channel ID. Turn on Developer Mode (User Settings → Advanced), right-click the "
                "channel and choose **Copy Channel ID**, or paste the channel's link.")
    channel_id = int(raw)
    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            channel = None
    if channel is None or not hasattr(channel, "guild"):
        return ("I can't find that channel. Make sure I've been invited to that server and can see the channel, "
                "then try again.")
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        return "That channel isn't a text channel. Pick a normal text channel."
    target = channel.guild
    if target.id != interaction.guild_id:
        # Only someone who manages the other server can send this server's logs there.
        member = target.get_member(interaction.user.id)
        if member is None:
            try:
                member = await target.fetch_member(interaction.user.id)
            except discord.HTTPException:
                member = None
        if member is None:
            return f"You need to be a member of **{target.name}** to send logs there."
        if not member.guild_permissions.manage_guild:
            return f"You need the **Manage Server** permission in **{target.name}** to send logs there."
    perms = channel.permissions_for(target.me)
    missing = [name for name, ok in (("View Channel", perms.view_channel), ("Send Messages", perms.send_messages),
                                     ("Embed Links", perms.embed_links)) if not ok]
    if missing:
        return f"I can't post in {channel.mention} in **{target.name}**. I'm missing: {', '.join(missing)}."
    await bot.db.update_config(interaction.guild_id, log_channel_id=channel.id)
    try:
        await channel.send(embed=discord.Embed(
            description=f"🛡️ This channel is now the confessions mod log for **{interaction.guild.name}**. "
                        f"Set by {interaction.user.mention}. Keep it visible to moderators only.",
            color=GREEN, timestamp=discord.utils.utcnow()), allowed_mentions=NO_MENTIONS)
    except discord.HTTPException:
        pass
    return None


def log_footer(embed: discord.Embed, guild: discord.Guild) -> discord.Embed:
    """Name the server on every log entry, so a shared log channel stays readable."""
    embed.set_footer(text=f"Server: {guild.name}", icon_url=guild.icon.url if guild.icon else None)
    return embed


def confession_embed(cfg: dict[str, Any], record: dict[str, Any], *, for_review: bool = False) -> discord.Embed:
    embed = discord.Embed(title=f"{cfg['confession_title']} (#{record['number']})",
                          description=record["content"], color=cfg["embed_color"],
                          timestamp=discord.utils.utcnow())
    footer = "Awaiting moderator review" if for_review else cfg["footer_text"]
    if footer:
        embed.set_footer(text=footer)
    return embed


def reply_embed(cfg: dict[str, Any], reply: dict[str, Any]) -> discord.Embed:
    embed = discord.Embed(title=cfg["reply_title"], description=reply["content"],
                          color=cfg["reply_color"], timestamp=discord.utils.utcnow())
    if reply["reply_to"]:
        embed.set_author(name=f"↪ Replying to reply {reply['reply_to']}")
    embed.set_footer(text=f"Reply {reply['reply_number']} · Use the Reply button to answer anonymously")
    return embed


def post_view(cfg: dict[str, Any]) -> "ConfessionView":
    return ConfessionView(replies=cfg["allow_replies"], report=cfg["report_button"])


async def get_reply_thread(guild: discord.Guild, confession: dict[str, Any]) -> discord.Thread:
    """Return the replies thread under a confession, creating it on the first reply."""
    existing = await resolve_channel(guild, confession["message_id"])  # a thread shares its starter message's id
    if isinstance(existing, discord.Thread):
        return existing
    channel = await resolve_channel(guild, confession["channel_id"])
    if channel is None:
        raise LookupError("The channel of that confession no longer exists.")
    try:
        message = await channel.fetch_message(confession["message_id"])
    except discord.NotFound:
        raise LookupError("That confession was deleted.")
    return await message.create_thread(name=f"Replies · Confession #{confession['number']}",
                                       auto_archive_duration=10080)


async def post_confession(guild: discord.Guild, cfg: dict[str, Any], record: dict[str, Any]) -> discord.Message:
    """Post a confession publicly and mark it as posted."""
    channel = await resolve_channel(guild, record["channel_id"])
    if channel is None:
        raise LookupError("That confession channel no longer exists.")
    message = await channel.send(embed=confession_embed(cfg, record), view=post_view(cfg),
                                 allowed_mentions=NO_MENTIONS)
    await bot.db.update_confession(guild.id, record["number"], status="posted", message_id=message.id)
    return message


async def send_mod_log(guild: discord.Guild, cfg: dict[str, Any], *, title: str, content: str,
                       author: discord.abc.User, jump_url: Optional[str]) -> None:
    """Tell moderators who sent each confession or reply."""
    channel = await resolve_log_channel(guild, cfg)
    if channel is None:
        return
    embed = discord.Embed(title=title, description=content, color=cfg["embed_color"],
                          timestamp=discord.utils.utcnow())
    embed.add_field(name="Author", value=f"{author.mention}\n`{author}` · `{author.id}`")
    if jump_url:
        embed.add_field(name="Message", value=f"[Jump to it]({jump_url})")
    embed.set_thumbnail(url=author.display_avatar.url)
    log_footer(embed, guild)
    try:
        await channel.send(embed=embed, allowed_mentions=NO_MENTIONS)
    except discord.HTTPException as exc:
        log.warning("Could not write to log channel in %s: %s", guild.id, exc)


async def send_action_log(guild: discord.Guild, cfg: dict[str, Any], text: str, color: int = ORANGE) -> None:
    channel = await resolve_log_channel(guild, cfg)
    if channel is None:
        return
    try:
        await channel.send(embed=log_footer(discord.Embed(description=text, color=color,
                                                          timestamp=discord.utils.utcnow()), guild),
                           allowed_mentions=NO_MENTIONS)
    except discord.HTTPException:
        pass


async def precheck(interaction: discord.Interaction, cfg: dict[str, Any], kind: str) -> Optional[str]:
    """Ban and cooldown checks, done before the form opens so nobody types for nothing."""
    if await bot.db.is_banned(interaction.guild_id, interaction.user.id):
        return "🚫 You've been banned from sending confessions and replies in this server."
    cooldown = cfg["cooldown"] if kind == "confession" else cfg["reply_cooldown"]
    last = bot.last_post.get((interaction.guild_id, interaction.user.id, kind), -1e9)
    remaining = cooldown - (time.monotonic() - last)
    if remaining > 0:
        return f"⏳ Slow down! You can send another {kind} in **{int(remaining) + 1}s**."
    return None


def check_text(content: str, cfg: dict[str, Any], kind: str) -> Optional[str]:
    if not content:
        return f"Your {kind} is empty."
    if len(content) > cfg["max_length"]:
        return f"Your {kind} is too long ({len(content)}/{cfg['max_length']} characters)."
    if find_blocked_word(content, cfg["blocked_words"]):
        return f"❌ Your {kind} contains a word that isn't allowed in this server."
    return None


# ======================================================================
# Confessions
# ======================================================================
async def pick_channel(interaction: discord.Interaction, channel: Optional[discord.abc.GuildChannel]):
    """Return (channel_id, error)."""
    channel_ids = await bot.db.list_channels(interaction.guild_id)
    if not channel_ids:
        return None, "Confessions aren't set up here yet. An admin can run `/confessions setup`."
    if channel is not None:
        if channel.id in channel_ids:
            return channel.id, None
        return None, f"{channel.mention} isn't a confession channel."
    here = interaction.channel
    if isinstance(here, discord.Thread):
        here = here.parent
    if here is not None and here.id in channel_ids:
        return here.id, None
    if len(channel_ids) == 1:
        return channel_ids[0], None
    listed = ", ".join(f"<#{c}>" for c in channel_ids)
    return None, (f"This server has several confession channels ({listed}). Use `/confess` inside the one "
                  "you want to post in.")


async def open_confess_form(interaction: discord.Interaction,
                            channel: Optional[discord.abc.GuildChannel] = None) -> None:
    if interaction.guild is None:
        return await say(interaction, "Confessions only work inside a server.")
    cfg = await bot.db.get_config(interaction.guild_id)
    channel_id, error = await pick_channel(interaction, channel)
    if error is None:
        error = await precheck(interaction, cfg, "confession")
    if error:
        return await say(interaction, error)
    await interaction.response.send_modal(ConfessModal(channel_id, cfg["max_length"]))


class ConfessModal(discord.ui.Modal, title="Submit an anonymous confession"):
    def __init__(self, channel_id: int, max_length: int) -> None:
        super().__init__()
        self.channel_id = channel_id
        self.body = discord.ui.TextInput(label="Your confession", style=discord.TextStyle.paragraph,
                                         placeholder="Nobody in the server will see your name.",
                                         min_length=1, max_length=max(1, min(max_length, 4000)))
        self.add_item(self.body)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await submit_confession(interaction, self.channel_id, self.body.value.strip())


async def submit_confession(interaction: discord.Interaction, channel_id: int, content: str) -> None:
    guild, user, db = interaction.guild, interaction.user, bot.db
    await interaction.response.defer(ephemeral=True, thinking=True)
    cfg = await db.get_config(guild.id)
    problem = await precheck(interaction, cfg, "confession") or check_text(content, cfg, "confession")
    if problem:
        return await say(interaction, problem + quote_back(content))

    number = await db.next_number(guild.id)
    record = await db.create_confession(guild_id=guild.id, number=number, author_id=user.id,
                                        channel_id=channel_id, content=content)
    review_channel = await resolve_channel(guild, cfg["review_channel_id"]) if cfg["review_mode"] else None
    try:
        if review_channel is not None:
            review_msg = await review_channel.send(embed=confession_embed(cfg, record, for_review=True),
                                                   view=ReviewView(), allowed_mentions=NO_MENTIONS)
            await db.update_confession(guild.id, number, review_message_id=review_msg.id)
            status, jump = "Pending review", review_msg.jump_url
            reply_text = f"📝 Your confession (#{number}) was sent to the moderators for review."
        else:
            posted = await post_confession(guild, cfg, record)
            status, jump = "Posted", posted.jump_url
            reply_text = f"✅ Your confession was posted anonymously as **#{number}**: {posted.jump_url}"
    except (LookupError, discord.HTTPException) as exc:
        await db.update_confession(guild.id, number, status="deleted")
        log.warning("Couldn't post confession in %s: %s", guild.id, exc)
        await send_action_log(guild, cfg, f"⚠️ Couldn't post confession #{number}: {exc}", RED)
        return await say(interaction, "❌ I couldn't post that. Ask an admin to check my permissions with "
                                      "`/confessions settings`." + quote_back(content))

    bot.last_post[(guild.id, user.id, "confession")] = time.monotonic()
    await send_mod_log(guild, cfg, title=f"Confession #{number} · {status}", content=content, author=user,
                       jump_url=jump)
    if cfg["log_channel_id"]:
        reply_text += "\n-# Other members can't see who you are, but this server's moderators can."
    await say(interaction, reply_text)


# ======================================================================
# Replies
# ======================================================================
async def open_reply_form(interaction: discord.Interaction, number: int, reply_to: Optional[int] = None) -> None:
    if interaction.guild is None:
        return await say(interaction, "Replies only work inside a server.")
    cfg = await bot.db.get_config(interaction.guild_id)
    if not cfg["allow_replies"]:
        return await say(interaction, "💬 Anonymous replies are turned off in this server.")
    confession = await bot.db.get_confession(interaction.guild_id, number)
    if confession is None or confession["kind"] != "confession" or confession["status"] != "posted":
        return await say(interaction, f"Couldn't find a posted confession #{number}.")
    error = await precheck(interaction, cfg, "reply")
    if error:
        return await say(interaction, error)
    await interaction.response.send_modal(ReplyModal(number, reply_to, cfg["max_length"]))


class ReplyModal(discord.ui.Modal, title="Reply anonymously"):
    def __init__(self, number: int, reply_to: Optional[int], max_length: int) -> None:
        label = f"Reply to reply {reply_to} on #{number}" if reply_to else f"Reply to confession #{number}"
        super().__init__(title=f"Anonymous {label[0].lower()}{label[1:]}"[:45])
        self.number, self.reply_to = number, reply_to
        self.body = discord.ui.TextInput(label="Your reply", style=discord.TextStyle.paragraph,
                                         placeholder="Nobody in the server will see your name.",
                                         min_length=1, max_length=max(1, min(max_length, 4000)))
        self.add_item(self.body)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await submit_reply(interaction, self.number, self.reply_to, self.body.value.strip())


async def submit_reply(interaction: discord.Interaction, number: int, reply_to: Optional[int], content: str) -> None:
    guild, user, db = interaction.guild, interaction.user, bot.db
    await interaction.response.defer(ephemeral=True, thinking=True)
    cfg = await db.get_config(guild.id)
    confession = await db.get_confession(guild.id, number)
    problem = None
    if not cfg["allow_replies"]:
        problem = "💬 Anonymous replies are turned off in this server."
    elif confession is None or confession["status"] != "posted":
        problem = "That confession is no longer available for replies."
    problem = problem or await precheck(interaction, cfg, "reply") or check_text(content, cfg, "reply")
    if problem:
        return await say(interaction, problem + quote_back(content))
    try:
        thread = await get_reply_thread(guild, confession)
        reply = await db.create_reply(guild_id=guild.id, confession_number=number, author_id=user.id,
                                      thread_id=thread.id, reply_to=reply_to, content=content)
        posted = await thread.send(embed=reply_embed(cfg, reply), view=post_view(cfg), allowed_mentions=NO_MENTIONS)
    except (LookupError, discord.HTTPException) as exc:
        log.warning("Couldn't post reply in %s: %s", guild.id, exc)
        return await say(interaction, f"❌ Couldn't post your reply: {exc}" + quote_back(content))
    await db.update_reply(guild.id, number, reply["reply_number"], message_id=posted.id, status="posted")
    bot.last_post[(guild.id, user.id, "reply")] = time.monotonic()
    await send_mod_log(guild, cfg, title=f"Reply {reply['reply_number']} on confession #{number}",
                       content=content, author=user, jump_url=posted.jump_url)
    await say(interaction, f"✅ Your anonymous reply was posted: {posted.jump_url}")


# ======================================================================
# Buttons
# ======================================================================
class ReportModal(discord.ui.Modal, title="Report this post"):
    reason = discord.ui.TextInput(label="Why are you reporting it?", style=discord.TextStyle.paragraph,
                                  max_length=1000)

    def __init__(self, label: str, jump_url: str, hint: str) -> None:
        super().__init__(title=f"Report {label}"[:45])
        self.label, self.jump_url, self.hint = label, jump_url, hint

    async def on_submit(self, interaction: discord.Interaction) -> None:
        cfg = await bot.db.get_config(interaction.guild_id)
        channel = (await resolve_log_channel(interaction.guild, cfg)
                   or await resolve_channel(interaction.guild, cfg["review_channel_id"]))
        if channel is None:
            return await say(interaction, "This server has no moderator log channel set up, "
                                          "so please contact a moderator directly.")
        embed = discord.Embed(title=f"🚩 Report: {self.label}", color=RED,
                              description=self.reason.value, timestamp=discord.utils.utcnow())
        embed.add_field(name="Reported by", value=f"{interaction.user.mention} (`{interaction.user.id}`)")
        embed.add_field(name="Message", value=f"[Jump to it]({self.jump_url})")
        embed.set_footer(text=f"{self.hint} · Server: {interaction.guild.name}")
        await channel.send(embed=embed, allowed_mentions=NO_MENTIONS)
        await say(interaction, "Thanks, the moderators have been notified.")


class ConfessionView(discord.ui.View):
    """Buttons under every confession and reply."""

    def __init__(self, *, replies: bool = True, report: bool = True) -> None:
        super().__init__(timeout=None)
        if not replies:
            self.remove_item(self.reply)
        if not report:
            self.remove_item(self.report)

    @discord.ui.button(label="Submit a confession", style=discord.ButtonStyle.blurple,
                       custom_id="confessions:submit", emoji="✍️")
    async def submit(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await open_confess_form(interaction)

    @discord.ui.button(label="Reply", style=discord.ButtonStyle.gray, custom_id="confessions:reply", emoji="💬")
    async def reply(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        gid, mid = interaction.guild_id, interaction.message.id
        confession = await bot.db.get_by_message(gid, mid)
        if confession is not None:
            return await open_reply_form(interaction, confession["number"])
        reply = await bot.db.get_reply_by_message(gid, mid)
        if reply is None:
            return await say(interaction, "I couldn't find that post anymore.")
        await open_reply_form(interaction, reply["confession_number"], reply["reply_number"])

    @discord.ui.button(label="Report", style=discord.ButtonStyle.gray, custom_id="confessions:report", emoji="🚩")
    async def report(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        gid, mid = interaction.guild_id, interaction.message.id
        confession = await bot.db.get_by_message(gid, mid)
        if confession is not None:
            n = confession["number"]
            modal = ReportModal(f"confession #{n}", interaction.message.jump_url,
                                f"Use /confessions reveal, delete or ban with number:{n}")
        else:
            reply = await bot.db.get_reply_by_message(gid, mid)
            if reply is None:
                return await say(interaction, "I couldn't find that post anymore.")
            n, r = reply["confession_number"], reply["reply_number"]
            modal = ReportModal(f"reply {r} on #{n}", interaction.message.jump_url,
                                f"Use /confessions reveal, delete or ban with number:{n} reply:{r}")
        await interaction.response.send_modal(modal)


class PanelView(discord.ui.View):
    """A standalone 'Submit a confession' button posted by /confessions panel."""

    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(label="Submit a confession", style=discord.ButtonStyle.blurple,
                       custom_id="confessions:panel_submit", emoji="✍️")
    async def submit(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await open_confess_form(interaction)


class ReviewView(discord.ui.View):
    """Approve / Deny buttons in the review channel."""

    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.green, custom_id="confessions:approve", emoji="✅")
    async def approve(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.decide(interaction, approve=True)

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.red, custom_id="confessions:deny", emoji="✖️")
    async def deny(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.decide(interaction, approve=False)

    async def decide(self, interaction: discord.Interaction, *, approve: bool) -> None:
        if not interaction.user.guild_permissions.manage_messages:
            return await say(interaction, "You need the **Manage Messages** permission to review confessions.")
        guild = interaction.guild
        record = await bot.db.get_by_review_message(guild.id, interaction.message.id)
        if record is None or record["status"] != "pending":
            return await say(interaction, "This one has already been handled.")
        cfg = await bot.db.get_config(guild.id)
        embed = interaction.message.embeds[0].copy() if interaction.message.embeds else discord.Embed()
        n = record["number"]
        author = guild.get_member(record["author_id"])

        if approve:
            await interaction.response.defer()
            try:
                posted = await post_confession(guild, cfg, record)
            except (LookupError, discord.HTTPException) as exc:
                return await say(interaction, f"❌ Couldn't post it: {exc}")
            embed.color = GREEN
            embed.set_footer(text=f"Approved by {interaction.user}")
            await interaction.message.edit(embed=embed, view=None)
            await send_action_log(guild, cfg, f"✅ Confession #{n} approved by {interaction.user.mention} · "
                                              f"[jump]({posted.jump_url})", GREEN)
            if author and cfg["dm_receipts"]:
                await dm(author, f"✅ Your confession #{n} in **{guild.name}** was approved: {posted.jump_url}")
        else:
            await bot.db.update_confession(guild.id, n, status="denied")
            embed.color = RED
            embed.set_footer(text=f"Denied by {interaction.user}")
            await interaction.response.edit_message(embed=embed, view=None)
            await send_action_log(guild, cfg, f"✖️ Confession #{n} denied by {interaction.user.mention}", RED)
            if author and cfg["dm_receipts"]:
                await dm(author, f"Your confession #{n} in **{guild.name}** wasn't approved by the moderators."
                                 f"{quote_back(record['content'] or '')}")


# ======================================================================
# Member commands
# ======================================================================
@bot.tree.command(name="confess", description="Post an anonymous confession (opens a form)")
@app_commands.guild_only()
async def confess(interaction: discord.Interaction) -> None:
    await open_confess_form(interaction)


@bot.tree.command(name="reply", description="Reply anonymously to a confession (opens a form)")
@app_commands.guild_only()
@app_commands.describe(number="The confession number, e.g. 12")
async def reply_cmd(interaction: discord.Interaction, number: app_commands.Range[int, 1]) -> None:
    await open_reply_form(interaction, number)


# ======================================================================
# Settings panel (/confessions setup)
# ======================================================================
def onoff(value: bool) -> str:
    return "✅ On" if value else "❌ Off"


async def build_settings_embed(guild: discord.Guild) -> discord.Embed:
    cfg = await bot.db.get_config(guild.id)
    channels = await bot.db.list_channels(guild.id)
    embed = discord.Embed(title=f"Confession settings · {guild.name}", color=cfg["embed_color"])
    embed.add_field(name="📢 Confession channels",
                    value=", ".join(f"<#{c}>" for c in channels) or "None yet", inline=False)
    embed.add_field(name="🛡️ Mod log (shows authors)",
                    value=describe_log_channel(guild, cfg["log_channel_id"]))
    embed.add_field(name="📝 Review channel",
                    value=f"<#{cfg['review_channel_id']}>" if cfg["review_channel_id"] else "Not set")
    embed.add_field(name="Review mode", value=onoff(cfg["review_mode"]))
    embed.add_field(name="Anonymous replies", value=onoff(cfg["allow_replies"]))
    embed.add_field(name="Review result DMs", value=onoff(cfg["dm_receipts"]))
    embed.add_field(name="Report button", value=onoff(cfg["report_button"]))
    embed.add_field(name="Confession cooldown", value=f"{cfg['cooldown']}s")
    embed.add_field(name="Reply cooldown", value=f"{cfg['reply_cooldown']}s")
    embed.add_field(name="Max length", value=f"{cfg['max_length']} characters")
    embed.add_field(name="Confession title / colour",
                    value=f"{cfg['confession_title']}\n`#{cfg['embed_color']:06x}`")
    embed.add_field(name="Reply title / colour", value=f"{cfg['reply_title']}\n`#{cfg['reply_color']:06x}`")
    embed.add_field(name="Confessions so far", value=str(cfg["counter"]))
    embed.add_field(name="Footer text", value=cfg["footer_text"] or "*(none)*", inline=False)
    embed.add_field(name="Blocked words", value=(", ".join(f"`{w}`" for w in cfg["blocked_words"]) or "None")[:1024],
                    inline=False)
    embed.add_field(name="Banned members", value=str(await bot.db.count_bans(guild.id)))

    problems = []
    for channel_id in channels:
        channel = guild.get_channel(channel_id)
        if channel is None:
            problems.append(f"A confession channel (`{channel_id}`) no longer exists.")
            continue
        perms = channel.permissions_for(guild.me)
        needed = [("View Channel", perms.view_channel), ("Send Messages", perms.send_messages),
                  ("Embed Links", perms.embed_links), ("Read Message History", perms.read_message_history)]
        if cfg["allow_replies"]:
            needed += [("Create Public Threads", perms.create_public_threads),
                       ("Send Messages in Threads", perms.send_messages_in_threads)]
        missing = [name for name, ok in needed if not ok]
        if missing:
            problems.append(f"In {channel.mention} I'm missing: {', '.join(missing)}.")
    if cfg["log_channel_id"]:
        log_channel = await resolve_log_channel(guild, cfg)
        if log_channel is None:
            problems.append("I can't find the log channel. It was deleted, or I was removed from its server.")
        elif not log_channel.permissions_for(log_channel.guild.me).send_messages:
            problems.append(f"I can't post in the log channel {log_channel.mention}.")
    for label, channel_id in (("review", cfg["review_channel_id"]),):
        if channel_id:
            channel = guild.get_channel(channel_id)
            if channel is None:
                problems.append(f"The {label} channel no longer exists.")
            elif not channel.permissions_for(guild.me).send_messages:
                problems.append(f"I can't post in the {label} channel {channel.mention}.")
    if cfg["review_mode"] and not cfg["review_channel_id"]:
        problems.append("Review mode is on but no review channel is set.")
    if problems:
        embed.add_field(name="⚠️ Problems", value="\n".join(problems)[:1024], inline=False)
    return embed


class LimitsModal(discord.ui.Modal, title="Cooldowns & limits"):
    cooldown = discord.ui.TextInput(label="Confession cooldown (seconds, 0 = none)", max_length=6)
    reply_cooldown = discord.ui.TextInput(label="Reply cooldown (seconds, 0 = none)", max_length=6)
    max_length = discord.ui.TextInput(label="Max length (1 to 4000 characters)", max_length=4)

    def __init__(self, panel: "SetupView") -> None:
        super().__init__()
        self.panel = panel
        self.cooldown.default = str(panel.cfg["cooldown"])
        self.reply_cooldown.default = str(panel.cfg["reply_cooldown"])
        self.max_length.default = str(panel.cfg["max_length"])

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            cooldown, reply_cooldown, max_length = (int(self.cooldown.value), int(self.reply_cooldown.value),
                                                    int(self.max_length.value))
        except ValueError:
            return await say(interaction, "Please enter whole numbers only.")
        if not (0 <= cooldown <= 86400 and 0 <= reply_cooldown <= 86400):
            return await say(interaction, "Cooldowns must be between 0 and 86400 seconds (24 hours).")
        if not 1 <= max_length <= 4000:
            return await say(interaction, "Max length must be between 1 and 4000.")
        await bot.db.update_config(interaction.guild_id, cooldown=cooldown, reply_cooldown=reply_cooldown,
                                   max_length=max_length)
        await self.panel.refresh(interaction)


class AppearanceModal(discord.ui.Modal, title="Appearance"):
    confession_title = discord.ui.TextInput(label="Confession title", max_length=200)
    reply_title = discord.ui.TextInput(label="Reply title", max_length=200)
    footer = discord.ui.TextInput(label="Footer text (leave empty for none)", max_length=1000, required=False,
                                  style=discord.TextStyle.paragraph)
    color = discord.ui.TextInput(label="Confession colour (hex, e.g. #5865f2)", max_length=7)
    reply_color = discord.ui.TextInput(label="Reply colour (hex, e.g. #99aab5)", max_length=7)

    def __init__(self, panel: "SetupView") -> None:
        super().__init__()
        self.panel = panel
        cfg = panel.cfg
        self.confession_title.default = cfg["confession_title"]
        self.reply_title.default = cfg["reply_title"]
        self.footer.default = cfg["footer_text"]
        self.color.default = f"#{cfg['embed_color']:06x}"
        self.reply_color.default = f"#{cfg['reply_color']:06x}"

    async def on_submit(self, interaction: discord.Interaction) -> None:
        color, reply_color = parse_color(self.color.value), parse_color(self.reply_color.value)
        if color is None or reply_color is None:
            return await say(interaction, "Colours must be hex codes like `#ff66aa`.")
        await bot.db.update_config(interaction.guild_id, confession_title=self.confession_title.value.strip(),
                                   reply_title=self.reply_title.value.strip(), footer_text=self.footer.value.strip(),
                                   embed_color=color, reply_color=reply_color)
        await self.panel.refresh(interaction)


class BlockedWordsModal(discord.ui.Modal, title="Blocked words"):
    words = discord.ui.TextInput(label="Words or phrases, separated by commas", style=discord.TextStyle.paragraph,
                                 required=False, max_length=4000)

    def __init__(self, panel: "SetupView") -> None:
        super().__init__()
        self.panel = panel
        self.words.default = ", ".join(panel.cfg["blocked_words"])

    async def on_submit(self, interaction: discord.Interaction) -> None:
        words = [w.strip().lower() for w in re.split(r"[,\n]", self.words.value) if w.strip()]
        await bot.db.update_config(interaction.guild_id, blocked_words=words)
        await self.panel.refresh(interaction)


class LogChannelModal(discord.ui.Modal, title="Mod log in another server"):
    channel_id = discord.ui.TextInput(label="Channel ID or link (empty = logging off)", max_length=120,
                                      required=False,
                                      placeholder="Right-click the channel → Copy Channel ID")

    def __init__(self, panel: "SetupView") -> None:
        super().__init__()
        self.panel = panel
        if panel.cfg["log_channel_id"]:
            self.channel_id.default = str(panel.cfg["log_channel_id"])

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not self.channel_id.value.strip():
            await bot.db.update_config(interaction.guild_id, log_channel_id=None)
            return await self.panel.refresh(interaction)
        error = await set_log_channel_by_id(interaction, self.channel_id.value)
        if error:
            return await say(interaction, "❌ " + error)
        await self.panel.refresh(interaction)


PANEL_HELP = ("Pick channels from the dropdowns, switch features on or off with the buttons, and use the blue "
              "buttons to change cooldowns, length, titles, colours, footer and blocked words. "
              "To keep the mod log in a different server, press **Log in other server**. "
              "Only you can see this panel.")


class SetupView(discord.ui.View):
    """Interactive settings panel: channel dropdowns, on/off buttons and forms for everything else."""

    def __init__(self, owner_id: int, cfg: dict[str, Any], channel_ids: list[int],
                 log_here: bool = True) -> None:
        super().__init__(timeout=900)
        self.owner_id, self.cfg = owner_id, cfg

        selects = [
            ("confess", "📢 Confession channel(s)", 10, channel_ids),
            ("log", "🛡️ Mod log channel (shows who posted)" if log_here
             else "🛡️ Mod log is in another server (pick one here to move it)", 1,
             [cfg["log_channel_id"]] if cfg["log_channel_id"] and log_here else []),
            ("review", "📝 Review channel (mods approve confessions)", 1,
             [cfg["review_channel_id"]] if cfg["review_channel_id"] else []),
        ]
        for row, (which, placeholder, max_values, defaults) in enumerate(selects):
            select = discord.ui.ChannelSelect(placeholder=placeholder, channel_types=[discord.ChannelType.text],
                                              min_values=0, max_values=max_values, row=row,
                                              default_values=[discord.Object(id=c) for c in defaults][:max_values])
            select.callback = self.make_select_callback(select, which)
            self.add_item(select)

        for button, key, name in ((self.toggle_review, "review_mode", "Review"),
                                  (self.toggle_replies, "allow_replies", "Replies"),
                                  (self.toggle_dms, "dm_receipts", "Review DMs"),
                                  (self.toggle_report, "report_button", "Report button")):
            button.label = f"{name}: {'ON' if cfg[key] else 'OFF'}"
            button.style = discord.ButtonStyle.green if cfg[key] else discord.ButtonStyle.gray

    @classmethod
    async def create(cls, guild: discord.Guild, owner_id: int) -> "SetupView":
        cfg = await bot.db.get_config(guild.id)
        log_here = not cfg["log_channel_id"] or guild.get_channel_or_thread(cfg["log_channel_id"]) is not None
        return cls(owner_id, cfg, await bot.db.list_channels(guild.id), log_here)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await say(interaction, "Run `/confessions setup` yourself to change settings.")
            return False
        return True

    async def refresh(self, interaction: discord.Interaction) -> None:
        embed = await build_settings_embed(interaction.guild)
        embed.description = PANEL_HELP
        await interaction.response.edit_message(embed=embed,
                                                view=await SetupView.create(interaction.guild, self.owner_id))

    def make_select_callback(self, select: discord.ui.ChannelSelect, which: str):
        async def callback(interaction: discord.Interaction) -> None:
            gid, ids = interaction.guild_id, [c.id for c in select.values]
            if which == "confess":
                await bot.db.set_channels(gid, ids)
            elif which == "log":
                await bot.db.update_config(gid, log_channel_id=ids[0] if ids else None)
            else:
                fields: dict[str, Any] = {"review_channel_id": ids[0] if ids else None}
                if not ids:
                    fields["review_mode"] = False
                await bot.db.update_config(gid, **fields)
            await self.refresh(interaction)
        return callback

    async def flip(self, interaction: discord.Interaction, key: str) -> None:
        await bot.db.update_config(interaction.guild_id, **{key: not self.cfg[key]})
        await self.refresh(interaction)

    @discord.ui.button(label="Review", row=3)
    async def toggle_review(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not self.cfg["review_mode"] and not self.cfg["review_channel_id"]:
            return await say(interaction, "Pick a review channel in the third dropdown first.")
        await self.flip(interaction, "review_mode")

    @discord.ui.button(label="Replies", row=3)
    async def toggle_replies(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.flip(interaction, "allow_replies")

    @discord.ui.button(label="Review DMs", row=3)
    async def toggle_dms(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.flip(interaction, "dm_receipts")

    @discord.ui.button(label="Report button", row=3)
    async def toggle_report(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.flip(interaction, "report_button")

    @discord.ui.button(label="Log in other server", emoji="🛡️", style=discord.ButtonStyle.blurple, row=3)
    async def other_server_log(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(LogChannelModal(self))

    @discord.ui.button(label="Cooldowns & limits", emoji="⏱️", style=discord.ButtonStyle.blurple, row=4)
    async def limits(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(LimitsModal(self))

    @discord.ui.button(label="Appearance", emoji="🎨", style=discord.ButtonStyle.blurple, row=4)
    async def appearance(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(AppearanceModal(self))

    @discord.ui.button(label="Blocked words", emoji="🚫", style=discord.ButtonStyle.blurple, row=4)
    async def blocked(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(BlockedWordsModal(self))

    @discord.ui.button(label="Done", style=discord.ButtonStyle.gray, row=4)
    async def done(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.edit_message(embed=await build_settings_embed(interaction.guild), view=None)
        self.stop()


# ======================================================================
# Admin / moderator commands:  /confessions ...
# ======================================================================
admin = app_commands.Group(name="confessions", description="Set up and moderate confessions",
                           guild_only=True, default_permissions=discord.Permissions(manage_guild=True))


async def find_post(guild_id: int, number: int, reply: Optional[int]):
    """Return (record, label, channel_id) for a confession or one of its replies."""
    if reply is None:
        record = await bot.db.get_confession(guild_id, number)
        if record is None:
            return None, f"There's no confession #{number}.", None
        return record, f"Confession #{number}", record["channel_id"]
    record = await bot.db.get_reply(guild_id, number, reply)
    if record is None:
        return None, f"Confession #{number} has no reply {reply}.", None
    return record, f"Reply {reply} on confession #{number}", record["thread_id"]


@admin.command(name="setup", description="Open the settings panel (channels, toggles, cooldowns, looks)")
async def setup(interaction: discord.Interaction) -> None:
    embed = await build_settings_embed(interaction.guild)
    embed.description = PANEL_HELP
    await interaction.response.send_message(embed=embed, ephemeral=True,
                                            view=await SetupView.create(interaction.guild, interaction.user.id))


@admin.command(name="settings", description="Show this server's confession settings")
async def settings(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(embed=await build_settings_embed(interaction.guild), ephemeral=True)


@admin.command(name="panel", description="Post a 'Submit a confession' button in this channel")
async def panel(interaction: discord.Interaction) -> None:
    cfg = await bot.db.get_config(interaction.guild_id)
    embed = discord.Embed(title=cfg["confession_title"] + "s",
                          description="Press the button below or use `/confess` to post anonymously.",
                          color=cfg["embed_color"])
    try:
        await interaction.channel.send(embed=embed, view=PanelView())
    except discord.Forbidden:
        return await say(interaction, "I can't post in this channel.")
    await say(interaction, "Panel posted.")


@admin.command(name="add-channel", description="Make a channel a confession channel")
async def add_channel(interaction: discord.Interaction, channel: discord.TextChannel) -> None:
    await bot.db.add_channel(interaction.guild_id, channel.id)
    await say(interaction, f"✅ {channel.mention} is now a confession channel. "
                           "Check `/confessions settings` for any missing permissions.")


@admin.command(name="remove-channel", description="Stop using a channel for confessions")
async def remove_channel(interaction: discord.Interaction, channel: discord.TextChannel) -> None:
    removed = await bot.db.remove_channel(interaction.guild_id, channel.id)
    await say(interaction, f"Removed {channel.mention}." if removed else f"{channel.mention} wasn't a confession channel.")


@admin.command(name="log-channel", description="Channel where mods see who posted (leave both empty to turn off)")
@app_commands.describe(channel="A channel in this server",
                       channel_id="Or: the ID or link of a channel in another server I'm in")
async def log_channel(interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None,
                      channel_id: Optional[str] = None) -> None:
    if channel and channel_id:
        return await say(interaction, "Fill in either `channel` or `channel_id`, not both.")
    if channel_id:
        await interaction.response.defer(ephemeral=True)
        error = await set_log_channel_by_id(interaction, channel_id)
        if error:
            return await say(interaction, "❌ " + error)
        cfg = await bot.db.get_config(interaction.guild_id)
        return await say(interaction, f"✅ Authors will be logged in "
                                      f"{describe_log_channel(interaction.guild, cfg['log_channel_id'])}. "
                                      "Keep it visible to moderators only.")
    await bot.db.update_config(interaction.guild_id, log_channel_id=channel.id if channel else None)
    await say(interaction, f"✅ Authors will be logged in {channel.mention}. Keep it visible to moderators only."
              if channel else "Moderator logging turned off.")


@admin.command(name="review", description="Require moderator approval before confessions are posted")
@app_commands.describe(enabled="Turn review mode on or off", channel="Channel where pending confessions go")
async def review(interaction: discord.Interaction, enabled: bool,
                 channel: Optional[discord.TextChannel] = None) -> None:
    cfg = await bot.db.get_config(interaction.guild_id)
    if enabled and channel is None and not cfg["review_channel_id"]:
        return await say(interaction, "Pick a `channel` for pending confessions to go to.")
    fields: dict[str, Any] = {"review_mode": enabled}
    if channel is not None:
        fields["review_channel_id"] = channel.id
    await bot.db.update_config(interaction.guild_id, **fields)
    target = channel.id if channel else cfg["review_channel_id"]
    await say(interaction, f"✅ Review mode on. Pending confessions go to <#{target}>." if enabled
              else "Review mode off. Confessions post immediately.")


async def set_toggle(interaction: discord.Interaction, key: str, enabled: bool, label: str) -> None:
    await bot.db.update_config(interaction.guild_id, **{key: enabled})
    await say(interaction, f"{label} turned **{'on' if enabled else 'off'}**.")


@admin.command(name="replies", description="Turn anonymous replies on or off")
async def replies(interaction: discord.Interaction, enabled: bool) -> None:
    await set_toggle(interaction, "allow_replies", enabled, "💬 Anonymous replies")


@admin.command(name="review-dms", description="DM members when their confession is approved or denied")
async def review_dms(interaction: discord.Interaction, enabled: bool) -> None:
    await set_toggle(interaction, "dm_receipts", enabled, "📬 Review result DMs")


@admin.command(name="report-button", description="Show a Report button under confessions and replies")
async def report_button(interaction: discord.Interaction, enabled: bool) -> None:
    await set_toggle(interaction, "report_button", enabled, "🚩 Report button")


@admin.command(name="limits", description="Set cooldowns and the maximum length")
@app_commands.describe(cooldown="Seconds between confessions per member", reply_cooldown="Seconds between replies",
                       max_length="Maximum characters per confession or reply")
async def limits(interaction: discord.Interaction,
                 cooldown: Optional[app_commands.Range[int, 0, 86400]] = None,
                 reply_cooldown: Optional[app_commands.Range[int, 0, 86400]] = None,
                 max_length: Optional[app_commands.Range[int, 1, 4000]] = None) -> None:
    fields = {k: v for k, v in (("cooldown", cooldown), ("reply_cooldown", reply_cooldown),
                                ("max_length", max_length)) if v is not None}
    if not fields:
        return await say(interaction, "Fill in at least one option.")
    await bot.db.update_config(interaction.guild_id, **fields)
    await say(interaction, "✅ Updated: " + ", ".join(f"{k.replace('_', ' ')} = {v}" for k, v in fields.items()))


@admin.command(name="appearance", description="Change titles, colours and footer text")
@app_commands.describe(confession_title="Title on confessions", reply_title="Title on replies",
                       footer="Footer on confessions (type 'none' to remove it)",
                       color="Confession colour, e.g. #ff66aa", reply_color="Reply colour, e.g. #99aab5")
async def appearance(interaction: discord.Interaction,
                     confession_title: Optional[app_commands.Range[str, 1, 200]] = None,
                     reply_title: Optional[app_commands.Range[str, 1, 200]] = None,
                     footer: Optional[app_commands.Range[str, 1, 1000]] = None,
                     color: Optional[str] = None, reply_color: Optional[str] = None) -> None:
    fields: dict[str, Any] = {}
    if confession_title:
        fields["confession_title"] = confession_title.strip()
    if reply_title:
        fields["reply_title"] = reply_title.strip()
    if footer:
        fields["footer_text"] = "" if footer.strip().lower() == "none" else footer.strip()
    for key, value in (("embed_color", color), ("reply_color", reply_color)):
        if value:
            parsed = parse_color(value)
            if parsed is None:
                return await say(interaction, "Colours must be hex codes like `#ff66aa`.")
            fields[key] = parsed
    if not fields:
        return await say(interaction, "Fill in at least one option.")
    await bot.db.update_config(interaction.guild_id, **fields)
    await say(interaction, "✅ Appearance updated. New posts will use it.")


@admin.command(name="block-word", description="Reject confessions and replies containing this word or phrase")
async def block_word(interaction: discord.Interaction, word: app_commands.Range[str, 1, 100]) -> None:
    cfg = await bot.db.get_config(interaction.guild_id)
    await bot.db.update_config(interaction.guild_id, blocked_words=cfg["blocked_words"] + [word.lower().strip()])
    await say(interaction, f"✅ `{word}` is now blocked.")


@admin.command(name="unblock-word", description="Remove a word from the blocked list")
async def unblock_word(interaction: discord.Interaction, word: str) -> None:
    cfg = await bot.db.get_config(interaction.guild_id)
    words = [w for w in cfg["blocked_words"] if w != word.lower().strip()]
    await bot.db.update_config(interaction.guild_id, blocked_words=words)
    await say(interaction, f"✅ `{word}` unblocked." if len(words) < len(cfg["blocked_words"]) else "That word wasn't blocked.")


@admin.command(name="reveal", description="Privately see who sent a confession or reply")
@app_commands.describe(number="Confession number", reply="Reply number, to look up a reply instead")
async def reveal(interaction: discord.Interaction, number: app_commands.Range[int, 1],
                 reply: Optional[app_commands.Range[int, 1]] = None) -> None:
    record, label, _ = await find_post(interaction.guild_id, number, reply)
    if record is None:
        return await say(interaction, label)
    embed = discord.Embed(title=label, description=record["content"] or "*(no text)*", color=ORANGE)
    embed.add_field(name="Author", value=f"<@{record['author_id']}> (`{record['author_id']}`)")
    embed.add_field(name="Status", value=record["status"].title())
    embed.add_field(name="Sent", value=f"<t:{int(record['created_at'])}:f>")
    await interaction.response.send_message(embed=embed, ephemeral=True)
    cfg = await bot.db.get_config(interaction.guild_id)
    await send_action_log(interaction.guild, cfg, f"🔍 {interaction.user.mention} looked up the author of {label}.")


@admin.command(name="delete", description="Delete a confession or reply")
@app_commands.describe(number="Confession number", reply="Reply number, to delete a reply instead")
async def delete(interaction: discord.Interaction, number: app_commands.Range[int, 1],
                 reply: Optional[app_commands.Range[int, 1]] = None) -> None:
    guild = interaction.guild
    record, label, channel_id = await find_post(guild.id, number, reply)
    if record is None:
        return await say(interaction, label)
    if record["message_id"]:
        channel = await resolve_channel(guild, channel_id)
        if channel is not None:
            try:
                await channel.get_partial_message(record["message_id"]).delete()
            except discord.NotFound:
                pass
            except discord.Forbidden:
                return await say(interaction, "I don't have permission to delete that message.")
        if reply is None:  # also remove the confession's replies thread
            thread = await resolve_channel(guild, record["message_id"])
            if isinstance(thread, discord.Thread):
                try:
                    await thread.delete()
                except discord.HTTPException:
                    pass
    if reply is None:
        await bot.db.update_confession(guild.id, number, status="deleted")
    else:
        await bot.db.update_reply(guild.id, number, reply, status="deleted")
    await say(interaction, f"🗑️ {label} deleted.")
    cfg = await bot.db.get_config(guild.id)
    await send_action_log(guild, cfg, f"🗑️ {label} deleted by {interaction.user.mention}.", RED)


@admin.command(name="ban", description="Ban whoever wrote a confession or reply (they stay anonymous)")
@app_commands.describe(number="Confession number", reply="Reply number, to ban a reply's author instead",
                       reason="Why (only mods see this)")
async def ban(interaction: discord.Interaction, number: app_commands.Range[int, 1],
              reply: Optional[app_commands.Range[int, 1]] = None, reason: Optional[str] = None) -> None:
    record, label, _ = await find_post(interaction.guild_id, number, reply)
    if record is None:
        return await say(interaction, label)
    await bot.db.add_ban(interaction.guild_id, record["author_id"], reason, interaction.user.id)
    await say(interaction, f"🔨 The author of {label} can no longer send confessions or replies.")
    cfg = await bot.db.get_config(interaction.guild_id)
    await send_action_log(interaction.guild, cfg, f"🔨 Author of {label} (<@{record['author_id']}>) banned by "
                                                  f"{interaction.user.mention}. Reason: {reason or 'none given'}", RED)


@admin.command(name="unban", description="Unban whoever wrote a confession or reply")
@app_commands.describe(number="Confession number", reply="Reply number, if it was a reply")
async def unban(interaction: discord.Interaction, number: app_commands.Range[int, 1],
                reply: Optional[app_commands.Range[int, 1]] = None) -> None:
    record, label, _ = await find_post(interaction.guild_id, number, reply)
    if record is None:
        return await say(interaction, label)
    removed = await bot.db.remove_ban(interaction.guild_id, record["author_id"])
    await say(interaction, f"✅ The author of {label} was unbanned." if removed else "That author wasn't banned.")


@admin.command(name="unban-user", description="Let a specific member confess again")
async def unban_user(interaction: discord.Interaction, user: discord.User) -> None:
    removed = await bot.db.remove_ban(interaction.guild_id, user.id)
    await say(interaction, f"✅ {user.mention} was unbanned." if removed else f"{user.mention} wasn't banned.")


@admin.command(name="bans", description="List members banned from confessing")
async def bans(interaction: discord.Interaction) -> None:
    rows = await bot.db.list_bans(interaction.guild_id)
    if not rows:
        return await say(interaction, "Nobody is banned from confessing.")
    text, shown = "", 0
    for row in rows:
        line = f"<@{row['user_id']}> (`{row['user_id']}`) · <t:{int(row['created_at'])}:d>"
        if row["banned_by"]:
            line += f" · by <@{row['banned_by']}>"
        if row["reason"]:
            line += f"\n  ↳ {row['reason'][:150]}"
        if len(text) + len(line) > 3800:
            break
        text += line + "\n"
        shown += 1
    if shown < len(rows):
        text += f"\n…and {len(rows) - shown} more."
    embed = discord.Embed(title=f"🔨 Banned from confessing ({len(rows)})", description=text, color=RED)
    embed.set_footer(text="Unban with /confessions unban-user or /confessions unban <number>")
    await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=NO_MENTIONS)


class ConfirmResetView(discord.ui.View):
    def __init__(self, owner_id: int, clear_bans: bool) -> None:
        super().__init__(timeout=60)
        self.owner_id, self.clear_bans = owner_id, clear_bans

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    @discord.ui.button(label="Yes, reset everything", style=discord.ButtonStyle.red)
    async def confirm(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        cfg = await bot.db.get_config(interaction.guild_id)
        await send_action_log(interaction.guild, cfg, f"♻️ All confession settings were reset by "
                                                      f"{interaction.user.mention}"
                                                      f"{' (bans cleared too)' if self.clear_bans else ''}.", RED)
        await bot.db.reset_config(interaction.guild_id, clear_bans=self.clear_bans)
        await interaction.response.edit_message(
            content="♻️ Settings reset to defaults. Run `/confessions setup` to set things up again.", view=None)
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.gray)
    async def cancel(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.edit_message(content="Reset cancelled. Nothing changed.", view=None)
        self.stop()


@admin.command(name="reset", description="Reset all confession settings to defaults")
@app_commands.describe(clear_bans="Also remove all confession bans (default: keep them)")
async def reset(interaction: discord.Interaction, clear_bans: bool = False) -> None:
    text = ("⚠️ **This resets every confession setting:** channels, log and review channels, all on/off "
            "switches, cooldowns, max length, titles, colours, footer and blocked words.\n"
            f"{'**All bans will also be removed.**' if clear_bans else 'Bans are kept.'} "
            "Past confessions and numbering are kept.\n\nAre you sure?")
    await interaction.response.send_message(text, view=ConfirmResetView(interaction.user.id, clear_bans),
                                            ephemeral=True)


bot.tree.add_command(admin)


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    if isinstance(error, app_commands.MissingPermissions):
        return await say(interaction, "You don't have permission to use this command.")
    log.exception("Command error", exc_info=error)
    try:
        await say(interaction, "Something went wrong. Please try again.")
    except discord.HTTPException:
        pass


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("Set DISCORD_TOKEN in a .env file first (see .env.example).")
    bot.run(TOKEN, log_handler=None)
