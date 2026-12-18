from __future__ import annotations

import contextlib
import asyncio
import hashlib
import json
import logging
import math
import mimetypes
from pathlib import Path, PureWindowsPath
import random
import re
import secrets
import tempfile
import time
from types import SimpleNamespace
from typing import Optional
from urllib.parse import unquote, urlparse

import aiohttp
import discord
import lavalink
import yt_dlp

from redbot.core import Config, commands, data_manager

try:
    from redbot.cogs.audio.audio_dataclasses import Query
except Exception:  # pragma: no cover - audio may not be loaded yet
    Query = None


log = logging.getLogger("red.red_audio_radio")

DOWNLOAD_MAX_BYTES = 100 * 1024 * 1024
DOWNLOAD_CHUNK_SIZE = 1024 * 256
DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=300, connect=30, sock_read=60)
DOWNLOAD_USER_AGENT = "red-audio-radio/1.0"
RECENT_AD_LIMIT = 10


class AdbreakListView(discord.ui.View):
    def __init__(
        self,
        cog: "RedAudioRadio",
        ctx: commands.Context,
        key: str,
        label: str,
        current_page: int,
        total_pages: int,
    ):
        super().__init__(timeout=180)
        self.cog = cog
        self.ctx = ctx
        self.key = key
        self.label = label
        self.current_page = current_page
        self.total_pages = total_pages
        self.message: Optional[discord.Message] = None
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.previous_page.disabled = self.current_page <= 1
        self.next_page.disabled = self.current_page >= self.total_pages

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message(
                "Only the command invoker can use these controls.", ephemeral=True
            )
            return False
        return True

    async def on_timeout(self) -> None:
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            with contextlib.suppress(discord.HTTPException):
                await self.message.edit(view=self)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.current_page -= 1
        await self._show_page(interaction)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.current_page += 1
        await self._show_page(interaction)

    async def _show_page(self, interaction: discord.Interaction):
        entries = await self.cog.config.guild(self.ctx.guild).get_attr(self.key)()
        self.total_pages = self.cog._pool_page_count(entries, self.label)
        self.current_page = max(1, min(self.current_page, self.total_pages))
        self._sync_buttons()
        embed = await self.cog._build_pool_list_embed(self.ctx, self.key, self.label, self.current_page)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Close", style=discord.ButtonStyle.danger)
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button):
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(view=self)
        self.stop()


class SearchResultsView(discord.ui.View):
    def __init__(self, cog, ctx, pages, title="Ad break · Search"):
        super().__init__(timeout=180)
        self.cog, self.ctx, self.pages = cog, ctx, pages
        self.title = title
        self.page = 0
        self.message = None
        self._sync_buttons()

    def _sync_buttons(self):
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page >= len(self.pages) - 1

    async def interaction_check(self, interaction):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("Only the person who ran the command can use these controls.", ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message:
            with contextlib.suppress(discord.HTTPException):
                await self.message.edit(view=self)

    async def _show(self, interaction):
        self._sync_buttons()
        embed = await self.cog._base_embed(self.ctx, self.title, self.pages[self.page])
        embed.set_footer(text=f"{self.ctx.guild.name} | Page {self.page + 1}/{len(self.pages)} | Numbers may change if lists are edited")
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction, button):
        self.page -= 1
        await self._show(interaction)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next(self, interaction, button):
        self.page += 1
        await self._show(interaction)

    @discord.ui.button(label="Close", style=discord.ButtonStyle.danger)
    async def close(self, interaction, button):
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(view=self)
        self.stop()


class CleanupView(discord.ui.View):
    def __init__(self, cog, ctx, candidates):
        super().__init__(timeout=180)
        self.cog, self.ctx, self.candidates = cog, ctx, candidates
        self.message = None

    async def interaction_check(self, interaction):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("Only the person who ran the command can confirm cleanup.", ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message:
            with contextlib.suppress(discord.HTTPException):
                await self.message.edit(view=self)

    @discord.ui.button(label="Delete shown files", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(view=self)
        self.stop()
        try:
            if not await self.ctx.command.can_run(self.ctx):
                raise commands.CheckFailure()
            deleted, skipped, failed = await self.cog._cleanup_files(self.ctx.guild, self.candidates)
            message = f"Cleanup complete: {deleted} deleted, {skipped} skipped, {failed} failed."
        except commands.CheckFailure:
            message = "Cleanup cancelled: you no longer have permission to manage this library."
        except RuntimeError as exc:
            message = f"Cleanup cancelled: {exc}."
        except Exception:
            log.exception("Cleanup failed for guild %s", self.ctx.guild.id)
            message = "Cleanup failed. No further files were deleted; check the bot logs."
        await interaction.edit_original_response(embed=await self.cog._base_embed(self.ctx, "Ad break · Cleanup", message), view=self)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(embed=await self.cog._base_embed(self.ctx, "Ad break · Cleanup", "Cleanup cancelled. No files were deleted."), view=self)
        self.stop()


class RedAudioRadio(commands.Cog):
    """Injects configured ad or jingle tracks between audio songs."""

    def __init__(self, bot):
        self.bot = bot
        self._pending_break_tracks: dict[int, set[int]] = {}
        self._break_in_progress: set[int] = set()
        self._pre_break_volume: dict[int, int] = {}
        self._active_downloads: dict[int, int] = {}
        self._normalizing_guilds: set[int] = set()
        self._health_checks: set[int] = set()
        self._library_locks: dict[int, asyncio.Lock] = {}
        self._timer_tasks: dict[int, asyncio.Task] = {}
        self.config = Config.get_conf(self, identifier=2310625601, force_registration=True)
        self.config.register_guild(
            enabled=False,
            ad_urls=[],
            banks={"default": True},
            bank_weights={},
            recent_ads=[],
            jingle_urls=[],
            ad_cursor=0,
            jingle_cursor=0,
            min_songs_until_break=0,
            max_songs_until_break=0,
            min_ads_per_break=1,
            max_ads_per_break=3,
            break_counter=0,
            time_interval_minutes=0,
            last_break_at=0.0,
            jingle_chance=25,
            break_jingles_enabled=True,
            adbreak_volume=None,
        )

    def _audio_cog(self):
        return self.bot.get_cog("Audio")

    async def _audio_autoplay_enabled(self, guild: discord.Guild) -> bool:
        audio_cog = self._audio_cog()
        if audio_cog is None or not hasattr(audio_cog, "config"):
            return False

        try:
            return await audio_cog.config.guild(guild).auto_play()
        except Exception:
            return False

    async def _base_embed(self, ctx: commands.Context, title: str, description: str | None = None):
        embed = discord.Embed(
            title=title,
            description=description,
            colour=await ctx.embed_colour(),
        )
        if ctx.guild is not None:
            embed.set_footer(text=f"{ctx.guild.name}")
        return embed

    async def _safe_ctx_send(self, ctx: commands.Context, *args, **kwargs):
        try:
            return await ctx.send(*args, **kwargs)
        except aiohttp.ClientConnectorError as exc:
            log.warning(
                "Failed to send Discord message for guild %s due to DNS/connectivity issue: %s",
                getattr(ctx.guild, "id", "dm"),
                exc,
            )
        except (aiohttp.ClientError, discord.HTTPException, OSError) as exc:
            log.warning(
                "Failed to send Discord message for guild %s due to network/http error: %s",
                getattr(ctx.guild, "id", "dm"),
                exc,
            )
        return None

    async def _send_notice(self, ctx: commands.Context, message: str):
        return await self._safe_ctx_send(ctx, embed=await self._base_embed(ctx, "Ad break", self._truncate_text(message, 4000)))

    async def _finish_notice(self, ctx: commands.Context, progress, message: str):
        if progress is not None:
            try:
                await progress.edit(embed=await self._base_embed(ctx, "Ad break", self._truncate_text(message, 4000)))
                return
            except (discord.HTTPException, aiohttp.ClientError, OSError):
                pass
        await self._send_notice(ctx, message)

    def _entry_url(self, entry) -> str:
        if isinstance(entry, dict):
            return entry.get("url", "")
        return str(entry)

    def _entry_title(self, entry) -> str:
        if isinstance(entry, dict):
            return self._track_title(self._entry_url(entry), entry.get("title"))
        return str(entry)

    def _track_title(self, source: str, title: str | None) -> str:
        if title and title.strip() and title.strip().casefold() not in {"unknown", "unknown title"}:
            return title
        parsed = urlparse(source)
        if parsed.scheme == "file":
            return Path(unquote(parsed.path)).stem or source
        if not parsed.scheme and Path(source).is_absolute():
            return Path(source).stem or source
        return title or source

    def _entry_author(self, entry) -> str:
        if isinstance(entry, dict):
            return entry.get("author") or "Unknown"
        return "Unknown"

    def _truncate_title(self, title: str, limit: int = 60) -> str:
        title = (title or "Unknown").strip()
        if len(title) <= limit:
            return title
        return f"{title[: limit - 3].rstrip()}..."

    def _truncate_text(self, text: str, limit: int) -> str:
        text = (text or "").strip()
        if limit <= 0:
            return ""
        if len(text) <= limit:
            return text
        if limit <= 3:
            return "." * limit
        return f"{text[: limit - 3].rstrip()}..."

    def _format_link_title(self, title: str, url: str, limit: int = 60) -> str:
        safe_title = self._truncate_title(title, limit).replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
        if url.startswith(("http://", "https://")) and len(url) <= 300 and not any(c in url for c in "()<> \n\r"):
            return f"[{safe_title}]({url})"
        return safe_title

    def _shuffled_entries(self, entries: list) -> list:
        shuffled_entries = list(entries)
        random.shuffle(shuffled_entries)
        return shuffled_entries

    def _normalize_track_source(self, source: str) -> str:
        source = source.strip()
        if not source:
            return source

        if source.startswith("file://"):
            parsed = urlparse(source)
            if parsed.scheme == "file":
                local_path = unquote(parsed.path or "")
                if local_path:
                    return local_path
            return source

        candidate_path = Path(source).expanduser()
        if candidate_path.is_file():
            return str(candidate_path.resolve())

        return source

    def _local_ad_path(self, source: str) -> Path | None:
        source = self._normalize_track_source(source)
        path = Path(source).expanduser()
        if not path.is_absolute():
            try:
                root = self._localtracks_directory()
            except ValueError:
                return None
            parts = path.parts
            path = root.joinpath(*parts[1:]) if parts and parts[0] == "localtracks" else root / path
        return path.resolve() if path.is_file() else None

    def _download_directory(self, guild: discord.Guild) -> Path:
        directory = self._localtracks_directory() / "red-audio-radio" / str(guild.id)
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _localtracks_directory(self) -> Path:
        audio_cog = self._audio_cog()
        local_folder = getattr(audio_cog, "local_folder_current_path", None)
        if not local_folder:
            raise ValueError("Red Audio's local files folder is unavailable. Load Audio and configure its local folder first.")
        folder = Path(local_folder)
        return folder if folder.name.lower() == "localtracks" else folder / "localtracks"

    def _cleanup_directories(self, guild: discord.Guild) -> list[Path]:
        directories = [data_manager.cog_data_path(self) / "downloads" / str(guild.id)]
        local_folder = getattr(self._audio_cog(), "local_folder_current_path", None)
        if local_folder:
            directories.append(Path(local_folder) / "red-audio-radio" / str(guild.id))
            directories.append(self._localtracks_directory() / "red-audio-radio" / str(guild.id))
        return list(dict.fromkeys(path.resolve() for path in directories if path.is_dir() and not path.is_symlink()))

    async def _referenced_files(self) -> set[Path]:
        referenced = set()
        for settings in (await self.config.all_guilds()).values():
            for entry in settings.get("ad_urls", []) + settings.get("jingle_urls", []):
                sources = [self._entry_url(entry)]
                if isinstance(entry, dict) and entry.get("original_file"):
                    sources.append(entry["original_file"])
                for source in sources:
                    parsed = urlparse(source)
                    if parsed.scheme == "file":
                        source = unquote(parsed.path)
                    elif parsed.scheme:
                        continue
                    path = Path(source).expanduser()
                    if path.is_absolute():
                        referenced.add(path.resolve())
                    elif source:
                        # Preserve matching names when a saved source is a relative local path.
                        referenced.add(Path(path.name))
        return referenced

    @staticmethod
    def _file_snapshot(path: Path):
        if path.is_symlink() or not path.is_file():
            return None
        stat = path.stat()
        return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

    async def _unused_downloads(self, guild: discord.Guild):
        referenced = await self._referenced_files()
        candidates = []
        for directory in self._cleanup_directories(guild):
            for path in sorted(directory.iterdir()):
                # Only consider filenames produced by the cog's download commands.
                if not re.fullmatch(r"(?:media-[a-z0-9_]{8}|[A-Za-z0-9._-]+-[0-9a-f]{12})\.[A-Za-z0-9]+", path.name):
                    continue
                if path in referenced or Path(path.name) in referenced:
                    continue
                snapshot = self._file_snapshot(path)
                if snapshot is not None:
                    candidates.append((path, snapshot))
        return candidates

    async def _cleanup_files(self, guild: discord.Guild, candidates):
        referenced = await self._referenced_files()
        directories = set(self._cleanup_directories(guild))
        if self._active_downloads:
            raise RuntimeError("a library addition or download is in progress; wait for it to finish")
        deleted = skipped = failed = 0
        for path, snapshot in candidates:
            try:
                if (path.parent not in directories or path in referenced or Path(path.name) in referenced
                        or self._file_snapshot(path) != snapshot):
                    skipped += 1
                    continue
                path.unlink()
                deleted += 1
            except OSError:
                log.exception("Could not delete unused download %s", path)
                failed += 1
        return deleted, skipped, failed

    def _download_filename(self, response: aiohttp.ClientResponse, source_url: str) -> str:
        content_disposition = response.headers.get("Content-Disposition", "")
        filename_match = re.search(
            r"filename\*?=(?:UTF-8''|\")?([^\";]+)", content_disposition, re.IGNORECASE
        )
        if filename_match:
            filename = unquote(filename_match.group(1).strip().strip('"'))
        else:
            filename = Path(unquote(urlparse(source_url).path)).name

        filename = re.sub(r"[^A-Za-z0-9._-]+", "_", filename).strip("._")
        if not filename:
            filename = "downloaded-audio"

        suffix = Path(filename).suffix.lower()
        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if not suffix:
            suffix = mimetypes.guess_extension(content_type) or ".audio"
            filename += suffix

        digest = hashlib.sha256(source_url.encode("utf-8")).hexdigest()[:12]
        stem = Path(filename).stem[:80] or "downloaded-audio"
        return f"{stem}-{digest}{suffix}"

    def _download_page_media(self, directory: Path, source_url: str) -> tuple[Path, dict]:
        def check_size(status):
            size = max(status.get("downloaded_bytes") or 0, status.get("total_bytes") or 0,
                       status.get("total_bytes_estimate") or 0)
            if size > DOWNLOAD_MAX_BYTES:
                raise ValueError("The download exceeds the 100 MB size limit.")

        with tempfile.TemporaryDirectory(dir=directory, prefix=".download-") as temp_dir:
            options = {
                "format": "bestaudio/best",
                "noplaylist": True,
                "max_filesize": DOWNLOAD_MAX_BYTES,
                "socket_timeout": 60,
                "outtmpl": str(Path(temp_dir) / "media.%(ext)s"),
                "progress_hooks": [check_size],
                "quiet": True,
                "no_warnings": True,
                "postprocessors": yt_dlp.parse_options([
                    "--extract-audio", "--audio-format", "mp3", "--audio-quality", "192K",
                    "--parse-metadata", "%(title)s:%(meta_title)s",
                    "--parse-metadata", "%(channel,uploader|)s:%(meta_artist)s",
                    "--embed-metadata", "--no-embed-chapters", "--no-embed-info-json",
                ]).ydl_opts["postprocessors"],
            }
            try:
                with yt_dlp.YoutubeDL(options) as downloader:
                    info = downloader.extract_info(source_url, download=True)
            except yt_dlp.utils.DownloadError as exc:
                raise ValueError(f"Could not extract media: {exc}") from exc
            files = [path for path in Path(temp_dir).iterdir() if path.is_file()]
            if len(files) != 1 or files[0].suffix.lower() != ".mp3" or not 0 < files[0].stat().st_size <= DOWNLOAD_MAX_BYTES:
                raise ValueError("The extracted media is empty, too large, or incomplete.")
            # Use a unique name so a failed registration cannot delete an existing download.
            with tempfile.NamedTemporaryFile(dir=directory, prefix="media-", suffix=files[0].suffix, delete=False) as target:
                target_path = Path(target.name)
            try:
                files[0].replace(target_path)
            except Exception:
                target_path.unlink(missing_ok=True)
                raise
            return target_path, {"title": info.get("title"), "author": info.get("channel") or info.get("uploader")}

    async def _download_media(self, guild: discord.Guild, source_url: str) -> tuple[Path, dict]:
        parsed = urlparse(source_url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Downloads require a direct HTTP(S) media URL.")

        if (parsed.hostname or "").lower() in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be"}:
            return await asyncio.to_thread(self._download_page_media, self._download_directory(guild), source_url)

        async with aiohttp.ClientSession(
            timeout=DOWNLOAD_TIMEOUT,
            headers={"User-Agent": DOWNLOAD_USER_AGENT},
        ) as session:
            async with session.get(source_url, allow_redirects=True) as response:
                final_url = str(response.url)
                final_parsed = urlparse(final_url)
                if final_parsed.scheme not in {"http", "https"}:
                    raise ValueError("The download redirected to an unsupported URL scheme.")
                if response.status >= 400:
                    return await asyncio.to_thread(self._download_page_media, self._download_directory(guild), source_url)

                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if content_type in {"text/html", "application/xhtml+xml", "application/json"}:
                    directory = self._download_directory(guild)
                    return await asyncio.to_thread(self._download_page_media, directory, source_url)

                content_length = response.headers.get("Content-Length")
                if content_length and int(content_length) > DOWNLOAD_MAX_BYTES:
                    raise ValueError("The download exceeds the 100 MB size limit.")

                directory = self._download_directory(guild)
                target = directory / self._download_filename(response, final_url)
                while target.exists():
                    target = target.with_name(f"{target.stem.rsplit('-', 1)[0]}-{secrets.token_hex(6)}{target.suffix}")
                temporary = target.with_name(f".{target.name}.part")
                bytes_written = 0
                try:
                    with temporary.open("wb") as file_handle:
                        async for chunk in response.content.iter_chunked(DOWNLOAD_CHUNK_SIZE):
                            bytes_written += len(chunk)
                            if bytes_written > DOWNLOAD_MAX_BYTES:
                                raise ValueError("The download exceeds the 100 MB size limit.")
                            file_handle.write(chunk)

                    if bytes_written == 0:
                        raise ValueError("The download was empty.")
                    temporary.replace(target)
                    return target, {}
                except Exception:
                    temporary.unlink(missing_ok=True)
                    raise

    def _format_pool_line(self, index: int, entry, max_chars: int = 120) -> str:
        # Keep list lines compact so pages consistently fit Discord character limits.
        min_title_limit = 12
        author_limit = 28
        title_limit = max(min_title_limit, max_chars - 12 - author_limit)
        url = self._entry_url(entry)
        title = self._format_link_title(self._entry_title(entry), url, title_limit)
        author = self._truncate_text(self._entry_author(entry), author_limit)
        suffix = f" — {author}" if author != "Unknown" else ""
        line = f"`{index}.` {title}{suffix}"
        if len(line) > max_chars:
            # Drop the link rather than truncating its Markdown or destination.
            title = self._format_link_title(self._entry_title(entry), "", max(1, max_chars - len(suffix) - len(str(index)) - 4))
            line = f"`{index}.` {title}{suffix}"
        return line

    def _paginate_pool_entries(
        self,
        entries: list,
        label: str,
        items_per_page: int = 10,
        max_page_chars: int = 1100,
    ) -> list[str]:
        if not entries:
            return [f"No {label.lower()} have been added yet."]

        if items_per_page <= 0:
            items_per_page = 10

        pages = []
        for start in range(0, len(entries), items_per_page):
            chunk = entries[start : start + items_per_page]
            if max_page_chars <= 0:
                max_page_chars = 1200

            per_entry_limit = max(60, (max_page_chars - max(len(chunk) - 1, 0)) // len(chunk))

            while True:
                lines = [
                    self._format_pool_line(index, entry, per_entry_limit)
                    for index, entry in enumerate(chunk, start=start + 1)
                ]
                page_text = "\n".join(lines)

                if len(page_text) <= max_page_chars or per_entry_limit <= 40:
                    pages.append(page_text)
                    break

                per_entry_limit -= 5

        return pages

    def _pool_page_count(self, entries: list, label: str) -> int:
        return len(self._paginate_pool_entries(entries, label))

    def _build_pool_entry(self, track_url: str, track=None) -> dict:
        return {
            "url": getattr(track, "uri", None) or track_url,
            "title": self._track_title(track_url, getattr(track, "title", None)),
            "author": getattr(track, "author", None) or "Unknown",
        }

    async def _refresh_pool_metadata(self, guild: discord.Guild, key: str) -> tuple[int, int, int]:
        entries = await self.config.guild(guild).get_attr(key)()
        if not entries:
            return 0, 0, 0

        refreshed_entries = []
        updated_count = 0
        failed_count = 0

        for entry in entries:
            track_url = self._entry_url(entry)
            track = await self._resolve_track(guild, track_url)
            if track is None:
                refreshed_entries.append(entry)
                failed_count += 1
                continue

            new_entry = self._build_pool_entry(track_url, track)
            if isinstance(entry, dict):
                new_entry = {**entry, **new_entry}
                if entry.get("source_title"):
                    new_entry["title"] = entry["source_title"]
                if entry.get("source_author"):
                    new_entry["author"] = entry["source_author"]
            old_title = self._entry_title(entry)
            old_author = self._entry_author(entry)
            if new_entry["title"] != old_title or new_entry["author"] != old_author or not isinstance(entry, dict):
                updated_count += 1
            refreshed_entries.append(new_entry)

        await self.config.guild(guild).get_attr(key).set(refreshed_entries)
        return len(entries), updated_count, failed_count

    def _format_pool_page(self, entries: list, label: str, page: int) -> tuple[str, int]:
        pages = self._paginate_pool_entries(entries, label)
        total_pages = len(pages)
        page = max(1, min(page, total_pages))
        return pages[page - 1], total_pages

    async def _build_pool_list_embed(
        self, ctx: commands.Context, key: str, label: str, page: int
    ) -> discord.Embed:
        entries = await self.config.guild(ctx.guild).get_attr(key)()
        page_text, total_pages = self._format_pool_page(entries, label, page)
        current_page = max(1, min(page, total_pages))
        embed = await self._base_embed(ctx, title=f"Ad break · {label} ({len(entries)})", description=page_text)
        embed.set_footer(text=f"{ctx.guild.name} | Page {current_page}/{total_pages}")
        return embed

    def _pick_break_interval(self, minimum: int, maximum: int) -> int:
        if minimum <= 0 or maximum <= 0:
            return 0
        if minimum > maximum:
            minimum, maximum = maximum, minimum
        return random.randint(minimum, maximum)

    def _break_countdown(self, settings: dict, guild_id: int) -> tuple[str, str]:
        if not settings["enabled"]:
            return "Automatic breaks disabled", "Automatic breaks disabled"
        if guild_id in self._break_in_progress:
            return "Preparing a break", "Preparing a break"

        if settings["min_songs_until_break"] > 0 and settings["max_songs_until_break"] > 0:
            count = settings["break_counter"]
            song = f"{count} song{'s' if count != 1 else ''} remaining" if count > 0 else "Due at the next eligible track end"
        else:
            song = "Disabled"

        interval = settings["time_interval_minutes"]
        if not interval:
            return song, "Disabled"
        if not settings["last_break_at"]:
            return song, "Starts when playback begins"
        remaining = math.ceil(settings["last_break_at"] + interval * 60 - time.time())
        if remaining <= 0:
            return song, "Due at the next eligible track end"
        minutes, seconds = divmod(remaining, 60)
        return song, f"{minutes}m {seconds:02d}s remaining"

    def _pick_target_ads(self, settings: dict) -> int:
        minimum = settings.get("min_ads_per_break", 1)
        maximum = settings.get("max_ads_per_break", 3)
        if minimum > maximum:
            minimum, maximum = maximum, minimum
        if minimum < 0:
            minimum = 0
        if maximum < 0:
            maximum = 0
        return random.randint(minimum, maximum)

    def _cursor_key_for_pool(self, key: str) -> str:
        return "ad_cursor" if key == "ad_urls" else "jingle_cursor"

    @staticmethod
    def _active_entries(settings: dict, key: str) -> list:
        banks = settings.get("banks", {"default": True})
        return [entry for entry in settings[key]
                if banks.get(entry.get("bank", "default") if isinstance(entry, dict) else "default", False)]

    async def _pool_urls(self, guild: discord.Guild, key: str) -> list:
        settings = await self.config.guild(guild).all()
        return self._active_entries(settings, key)

    async def _pool_cursor(self, guild: discord.Guild, key: str) -> int:
        return await self.config.guild(guild).get_attr(self._cursor_key_for_pool(key))()

    async def _selection_entries(self, guild: discord.Guild, key: str, entries: list) -> list:
        settings = await self.config.guild(guild).all()
        weights = settings.get("bank_weights", {})
        groups = {}
        for entry in self._shuffled_entries(entries):
            name = entry.get("bank", "default") if isinstance(entry, dict) else "default"
            groups.setdefault(name, []).append(entry)
        if key == "ad_urls":
            recent = await self.config.guild(guild).recent_ads()
            positions = {url: index for index, url in enumerate(recent)}
            for group in groups.values():
                group.sort(key=lambda entry: positions.get(self._entry_url(entry), -1))
        ordered = []
        while groups:
            names = list(groups)
            name = random.choices(names, weights=[weights.get(name, 1) for name in names], k=1)[0]
            ordered.append(groups[name].pop(0))
            if not groups[name]:
                del groups[name]
        return ordered

    async def _collect_pool_tracks(
        self,
        guild: discord.Guild,
        key: str,
        desired_count: int,
        seen_posters: set[str],
        player: lavalink.Player,
        is_jingle: bool,
    ) -> list:
        entries = await self._pool_urls(guild, key)
        if not entries or desired_count <= 0:
            return []

        queued_tracks = []

        selected_sources = set()
        for entry in await self._selection_entries(guild, key, entries):
            track_url = self._entry_url(entry)
            if track_url in selected_sources:
                continue
            track = await self._resolve_track(guild, track_url)
            if track is None:
                continue

            poster_key = self._poster_key(track)
            if poster_key and poster_key in seen_posters:
                continue
            if poster_key:
                seen_posters.add(poster_key)

            selected_sources.add(track_url)
            track = self._build_break_track(player, guild, track, is_jingle)
            if key == "ad_urls":
                track.extras["red_audio_radio_source"] = track_url
            queued_tracks.append(track)
            if len(queued_tracks) >= desired_count:
                break

        return queued_tracks

    async def _preview_pool_tracks(
        self,
        guild: discord.Guild,
        key: str,
        desired_count: int,
        seen_posters: set[str],
    ) -> tuple[list[dict], int]:
        entries = await self._pool_urls(guild, key)
        if not entries or desired_count <= 0:
            return [], 0

        preview_tracks = []
        scanned_count = 0

        selected_sources = set()
        for entry in await self._selection_entries(guild, key, entries):
            track_url = self._entry_url(entry)
            if track_url in selected_sources:
                continue
            scanned_count += 1
            track = await self._resolve_track(guild, track_url)
            if track is None:
                continue

            poster_key = self._poster_key(track)
            if poster_key and poster_key in seen_posters:
                continue
            if poster_key:
                seen_posters.add(poster_key)

            selected_sources.add(track_url)

            preview_tracks.append(
                {
                    "title": self._track_title(track_url, (entry.get("source_title") if isinstance(entry, dict) else None) or getattr(track, "title", None) or self._entry_title(entry)),
                    "author": (entry.get("source_author") if isinstance(entry, dict) else None) or getattr(track, "author", None) or self._entry_author(entry),
                    "uri": getattr(track, "uri", None) or self._entry_url(entry),
                    "is_jingle": key == "jingle_urls",
                }
            )

            if len(preview_tracks) >= desired_count:
                break

        return preview_tracks, scanned_count

    async def _collect_break_jingle(
        self,
        guild: discord.Guild,
        player: lavalink.Player,
    ) -> list:
        return await self._collect_pool_tracks(guild, "jingle_urls", 1, set(), player, True)

    async def _preview_break_jingle(
        self,
        guild: discord.Guild,
    ) -> list[dict]:
        tracks, _ = await self._preview_pool_tracks(guild, "jingle_urls", 1, set())
        return tracks

    async def _preview_break(self, guild: discord.Guild) -> dict:
        settings = await self.config.guild(guild).all()
        ad_count = min(len(self._active_entries(settings, "ad_urls")), self._pick_target_ads(settings))
        seen_posters = set()
        tracks = []
        break_jingles_enabled = (
            settings["break_jingles_enabled"] and bool(self._active_entries(settings, "jingle_urls")) and ad_count > 0
        )

        if break_jingles_enabled:
            jingle_tracks = await self._preview_break_jingle(guild)
            for track in jingle_tracks:
                track["slot"] = "Start Jingle"
            tracks.extend(jingle_tracks)

        ad_tracks, _ = await self._preview_pool_tracks(guild, "ad_urls", ad_count, seen_posters)
        for track in ad_tracks:
            track["slot"] = "Ad"
        tracks.extend(ad_tracks)

        if break_jingles_enabled:
            closing_jingle_tracks = await self._preview_break_jingle(guild)
            for track in closing_jingle_tracks:
                track["slot"] = "End Jingle"
            tracks.extend(closing_jingle_tracks)

        standalone_jingle = bool(self._active_entries(settings, "jingle_urls")) and random.randint(1, 100) <= settings["jingle_chance"]
        standalone_tracks = []
        if standalone_jingle:
            standalone_tracks, _ = await self._preview_pool_tracks(guild, "jingle_urls", 1, set())
            for track in standalone_tracks:
                track["slot"] = "Between-song jingle"

        next_break = self._pick_break_interval(
            settings["min_songs_until_break"], settings["max_songs_until_break"]
        )
        return {
            "settings": settings,
            "tracks": tracks,
            "next_break": next_break,
            "ad_count_target": ad_count,
            "standalone_jingle": standalone_jingle,
            "standalone_tracks": standalone_tracks,
            "break_jingles_enabled": break_jingles_enabled,
        }

    async def _enqueue_injected_tracks(
        self,
        guild: discord.Guild,
        player: lavalink.Player,
        tracks: list,
        is_break: bool = False,
    ) -> None:
        if not tracks:
            return

        if is_break:
            tracks[-1].extras["red_audio_radio_break_end"] = True
            tracks[0].extras["red_audio_radio_volume_start"] = True
            tracks[-1].extras["red_audio_radio_volume_end"] = True

        pending_tracks = self._pending_break_tracks.setdefault(guild.id, set())
        for break_track in reversed(tracks):
            pending_tracks.add(id(break_track))
            player.queue.insert(0, break_track)

        if not player.is_playing and getattr(player, "current", None) is None:
            await player.play()

    def _schedule_timer(self, guild: discord.Guild) -> None:
        task = self._timer_tasks.get(guild.id)
        if task is None or task.done():
            self._timer_tasks[guild.id] = asyncio.create_task(self._watch_time_interval(guild))

    async def cog_load(self):
        for guild in self.bot.guilds:
            try:
                player = lavalink.get_player(guild.id)
            except Exception:
                continue
            if getattr(player, "current", None) is not None:
                self._schedule_timer(guild)

    def cog_unload(self):
        for task in self._timer_tasks.values():
            task.cancel()
        self._timer_tasks.clear()

    async def _watch_time_interval(self, guild: discord.Guild) -> None:
        try:
            while True:
                settings = await self.config.guild(guild).all()
                interval = settings["time_interval_minutes"]
                if not settings["enabled"] or not interval:
                    return
                try:
                    player = lavalink.get_player(guild.id)
                except Exception:
                    return
                current = getattr(player, "current", None)
                if current is None:
                    return
                extras = getattr(current, "extras", {}) or {}
                if not (extras.get("red_audio_radio_ad") or extras.get("red_audio_radio_jingle")):
                    last_break = settings["last_break_at"]
                    if not last_break:
                        last_break = time.time()
                        await self.config.guild(guild).last_break_at.set(last_break)
                    if time.time() - last_break >= interval * 60:
                        pending = self._pending_break_tracks.get(guild.id, set())
                        active = {id(track) for track in player.queue}
                        active.add(id(current))
                        pending.intersection_update(active)
                        if not pending:
                            self._pending_break_tracks.pop(guild.id, None)
                            if await self._queue_automatic_break(guild, player, settings, timed=True):
                                return
                await asyncio.sleep(5)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Time-based ad break scheduling failed for guild %s", guild.id)

    async def _maybe_collect_standalone_jingle(
        self, guild: discord.Guild, settings: dict, player: lavalink.Player
    ) -> list:
        if not self._active_entries(settings, "jingle_urls"):
            return []
        if random.randint(1, 100) > settings["jingle_chance"]:
            return []
        return await self._collect_pool_tracks(guild, "jingle_urls", 1, set(), player, True)

    async def _next_urls(self, guild: discord.Guild, key: str, count: int) -> list[str]:
        urls = await self.config.guild(guild).get_attr(key)()
        if not urls or count <= 0:
            return []

        cursor_key = "ad_cursor" if key == "ad_urls" else "jingle_cursor"
        cursor = await self.config.guild(guild).get_attr(cursor_key)()
        selected = []

        for offset in range(count):
            selected.append(urls[(cursor + offset) % len(urls)])

        await self.config.guild(guild).get_attr(cursor_key).set((cursor + count) % len(urls))
        return selected

    def _poster_key(self, track) -> str:
        author = (getattr(track, "author", None) or "").strip().casefold()
        if author and author not in {"unknown", "unknown artist", "unknown author"}:
            return author

        uri = (getattr(track, "uri", None) or "").strip().casefold()
        return uri

    def _build_break_track(self, player: lavalink.Player, guild: discord.Guild, track, is_jingle: bool):
        track.extras.pop("red_audio_radio_preview", None)
        track.extras.update(
            {
                "red_audio_radio_ad": True,
                "red_audio_radio_jingle": is_jingle,
                "enqueue_time": 0,
                "vc": player.channel.id,
                "requester": guild.me.id,
            }
        )
        track.requester = guild.me
        return track

    async def _apply_break_volume(self, guild: discord.Guild, player: lavalink.Player, settings: dict) -> None:
        adbreak_volume = settings.get("adbreak_volume")
        if adbreak_volume is None:
            return

        current_volume = getattr(player, "volume", None)
        if current_volume is None:
            return

        self._pre_break_volume.setdefault(guild.id, current_volume)
        if current_volume == adbreak_volume:
            return

        with contextlib.suppress(Exception):
            await player.set_volume(adbreak_volume)

    async def _restore_break_volume(self, guild: discord.Guild) -> None:
        previous_volume = self._pre_break_volume.get(guild.id)
        if previous_volume is None:
            return

        try:
            player = lavalink.get_player(guild.id)
            if getattr(player, "volume", None) != previous_volume:
                await player.set_volume(previous_volume)
        except Exception:
            log.warning("Could not restore pre-break volume for guild %s", guild.id, exc_info=True)
            return
        self._pre_break_volume.pop(guild.id, None)

    async def _resolve_track(self, guild: discord.Guild, track_url: str, diagnostics: dict | None = None):
        track_url = self._normalize_track_source(track_url)
        is_absolute_local = Path(track_url).is_absolute() or PureWindowsPath(track_url).is_absolute()
        is_explicit_local = is_absolute_local or track_url.replace("\\", "/").startswith("localtracks/")
        if diagnostics is not None and Path(track_url).is_absolute():
            path = Path(track_url)
            diagnostics["local_file"] = "found" if path.is_file() else "not found or inaccessible"
        audio_cog = self._audio_cog()
        try:
            player = lavalink.get_player(guild.id)
        except Exception:
            player = None

        query = track_url
        if not is_absolute_local and audio_cog is not None and Query is not None:
            query = Query.process_input(track_url, audio_cog.local_folder_current_path)
            if is_explicit_local and not getattr(query, "is_local", False):
                query = track_url
        if diagnostics is not None:
            diagnostics["audio_local"] = is_explicit_local or bool(getattr(query, "is_local", False))

        if player is not None and (is_explicit_local or getattr(query, "is_local", False)):
            result = await player.load_tracks(str(query))
            if diagnostics is not None and not getattr(result, "tracks", None):
                diagnostics["load_type"] = str(getattr(result, "load_type", "unknown"))
                diagnostics["error"] = getattr(result, "exception_message", None)
            return result.tracks[0] if result and getattr(result, "tracks", None) else None

        if player is not None and audio_cog is not None and getattr(audio_cog, "api_interface", None) is not None:
            ctx = SimpleNamespace(
                guild=guild,
                message=SimpleNamespace(guild=guild),
                cog=audio_cog,
            )
            try:
                result, _ = await audio_cog.api_interface.fetch_track(
                    ctx, player, query, forced=True, lazy=False
                )
                if result and getattr(result, "tracks", None):
                    return result.tracks[0]
            except Exception:
                log.debug("Audio lookup failed for guild %s; trying Lavalink directly", guild.id, exc_info=True)

        if player is None:
            return None

        result = await player.load_tracks(str(query))
        if result and getattr(result, "tracks", None):
            return result.tracks[0]
        if diagnostics is not None:
            diagnostics["load_type"] = str(getattr(result, "load_type", "unknown"))
            diagnostics["error"] = getattr(result, "exception_message", None)
        return None

    @commands.group(name="adbreak", invoke_without_command=True)
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak(self, ctx: commands.Context):
        """Manage audio ads and jingles that play between songs."""
        await self._send_adbreak_overview(ctx)

    async def _send_adbreak_overview(self, ctx: commands.Context):
        settings = await self.config.guild(ctx.guild).all()
        song_countdown, time_countdown = self._break_countdown(settings, ctx.guild.id)
        status = "enabled" if settings["enabled"] else "disabled"
        song_interval = (f"{settings['min_songs_until_break']}-{settings['max_songs_until_break']} song(s)"
                         if settings["min_songs_until_break"] and settings["max_songs_until_break"] else "disabled")
        ad_urls = settings["ad_urls"]
        jingle_urls = settings["jingle_urls"]
        embed = await self._base_embed(
            ctx,
            title="Ad break · Overview",
            description=(
                "Ad breaks are **{status}**. Song interval: **{song_interval}**. "
                "Each break targets **{ad_min}-{ad_max}** ad(s) and can wrap them with jingles."
            ).format(
                status=status,
                song_interval=song_interval,
                ad_min=settings["min_ads_per_break"],
                ad_max=settings["max_ads_per_break"],
            ),
        )
        embed.add_field(name="Ads", value=str(len(ad_urls)), inline=True)
        embed.add_field(name="Jingles", value=str(len(jingle_urls)), inline=True)
        embed.add_field(name="Song countdown", value=song_countdown, inline=True)
        embed.add_field(name="Time interval", value=f"{settings['time_interval_minutes']} minute(s)" if settings["time_interval_minutes"] else "Disabled", inline=True)
        embed.add_field(name="Time countdown", value=time_countdown, inline=True)
        embed.add_field(
            name="Ads per break",
            value=f"{settings['min_ads_per_break']}-{settings['max_ads_per_break']}",
            inline=True,
        )
        embed.add_field(name="Jingle between songs", value=f"{settings['jingle_chance']}%", inline=True)
        embed.add_field(
            name="Break start/end jingles",
            value="Yes" if settings["break_jingles_enabled"] else "No",
            inline=True,
        )
        embed.add_field(
            name="Ad break volume",
            value=str(settings["adbreak_volume"]) if settings["adbreak_volume"] is not None else "Unchanged",
            inline=True,
        )
        embed.add_field(name="Selection mode", value="Randomized; less recent ads preferred", inline=True)
        try:
            player = lavalink.get_player(ctx.guild.id)
        except Exception:
            player = None
        if player is not None:
            embed.add_field(name="Currently playing", value="Yes" if getattr(player, "current", None) else "No", inline=True)
            embed.add_field(name="Queued tracks", value=str(len(getattr(player, "queue", []))), inline=True)
        else:
            embed.add_field(name="Audio player", value="Not connected", inline=True)
        await self._safe_ctx_send(ctx, embed=embed)

    @adbreak.command(name="status")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_status(self, ctx: commands.Context):
        """Show the ad break overview and player status."""
        await self._send_adbreak_overview(ctx)

    @adbreak.group(name="preview", invoke_without_command=True)
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_preview(self, ctx: commands.Context):
        """Preview the next adbreak selection without changing cursors or queue."""
        preview = await self._preview_break(ctx.guild)
        settings = preview["settings"]
        embed = await self._base_embed(
            ctx,
            title="Ad break · Preview",
            description="A sample selection. The queue and countdown are unchanged.",
        )
        embed.add_field(name="Song countdown", value=f"{settings['break_counter']} song(s)", inline=True)
        embed.add_field(
            name="Song interval",
            value=f"{settings['min_songs_until_break']}-{settings['max_songs_until_break']} song(s)",
            inline=True,
        )
        embed.add_field(name="Next song countdown", value=f"{preview['next_break']} song(s)", inline=True)
        embed.add_field(name="Target ads", value=str(preview["ad_count_target"]), inline=True)
        embed.add_field(
            name="Between-song jingle",
            value="Yes" if preview["standalone_jingle"] else "No",
            inline=True,
        )
        embed.add_field(
            name="Break start/end jingles",
            value="Yes" if preview["break_jingles_enabled"] else "No",
            inline=True,
        )
        if preview["tracks"]:
            preview_lines = []
            for index, track in enumerate(preview["tracks"], start=1):
                label = track.get("slot") or ("Jingle" if track["is_jingle"] else "Ad")
                preview_lines.append(f"**{label}** · {self._format_pool_line(index, {'url': track['uri'], 'title': track['title'], 'author': track['author']}, 80)}")
            embed.add_field(name="Preview tracks", value="\n".join(preview_lines[:10]), inline=False)
        else:
            embed.add_field(name="Preview tracks", value="No playable tracks would be selected right now.", inline=False)

        if preview["standalone_tracks"]:
            standalone_lines = []
            for index, track in enumerate(preview["standalone_tracks"], start=1):
                standalone_lines.append(self._format_pool_line(index, {'url': track['uri'], 'title': track['title'], 'author': track['author']}))
            embed.add_field(name="Between-song jingle", value="\n".join(standalone_lines), inline=False)
        await self._safe_ctx_send(ctx, embed=embed)

    async def _preview_single(self, ctx: commands.Context, key: str, index: int, label: str):
        entries = await self.config.guild(ctx.guild).get_attr(key)()
        if index < 1 or index > len(entries):
            return await self._send_notice(ctx, f"That {label} number does not exist.")
        try:
            player = lavalink.get_player(ctx.guild.id)
        except Exception:
            player = None
        if player is None or getattr(player, "channel", None) is None:
            return await self._send_notice(ctx, "Connect Audio to a voice channel before previewing a track.")
        entry = entries[index - 1]
        diagnostics = {}
        try:
            track = await self._resolve_track(ctx.guild, self._entry_url(entry), diagnostics=diagnostics)
        except Exception as exc:
            log.exception("Could not resolve %s preview for guild %s", label, ctx.guild.id)
            diagnostics["exception"] = type(exc).__name__
            track = None
        if track is None:
            details = []
            if "local_file" in diagnostics:
                details.append(f"File on Red's host: {diagnostics['local_file']}")
                details.append(f"Local path detected: {'yes' if diagnostics.get('audio_local') else 'no'}")
            if diagnostics.get("load_type"):
                details.append(f"Lavalink result: {diagnostics['load_type']}")
            if diagnostics.get("exception"):
                details.append(f"Lookup error: {diagnostics['exception']}; check the bot logs")
            if diagnostics.get("error"):
                # Lavalink errors can include the source URL and its credentials.
                error = re.sub(r"https?://\S+", "[URL omitted]", str(diagnostics["error"]))
                details.append(f"Lavalink error: {self._truncate_text(error, 300)}")
            details.append("If the file is present, check that Lavalink can access it at the same path and that local playback is enabled.")
            return await self._send_notice(ctx, f"Could not load {label} #{index}.\n" + "\n".join(details))
        track = self._build_break_track(player, ctx.guild, track, key == "jingle_urls")
        for marker in ("red_audio_radio_break_end", "red_audio_radio_volume_start", "red_audio_radio_volume_end", "red_audio_radio_source"):
            track.extras.pop(marker, None)
        track.extras["red_audio_radio_preview"] = True
        player.queue.insert(0, track)
        if not player.is_playing and getattr(player, "current", None) is None:
            await player.play()
            action = "Playing"
        else:
            action = "Queued next"
        await self._send_notice(ctx, f"{action}: {label} #{index} — {self._entry_title(entry)}")

    @adbreak_preview.command(name="ad")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_preview_ad(self, ctx: commands.Context, index: int):
        """Play or queue one ad by its list number."""
        await self._preview_single(ctx, "ad_urls", index, "ad")

    @adbreak_preview.command(name="jingle")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_preview_jingle(self, ctx: commands.Context, index: int):
        """Play or queue one jingle by its list number."""
        await self._preview_single(ctx, "jingle_urls", index, "jingle")

    @adbreak.command(name="now")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_now(self, ctx: commands.Context):
        """Insert an ad break after the current track and reset both intervals."""
        try:
            player = lavalink.get_player(ctx.guild.id)
        except Exception:
            player = None

        if player is None or getattr(player, "channel", None) is None:
            return await self._send_notice(ctx, "I am not connected to a voice channel.")

        settings = await self.config.guild(ctx.guild).all()
        ad_count = min(len(self._active_entries(settings, "ad_urls")), self._pick_target_ads(settings))
        if ad_count <= 0:
            return await self._send_notice(ctx, "No playable ads are configured for an ad break.")

        break_jingles_enabled = settings["break_jingles_enabled"] and bool(self._active_entries(settings, "jingle_urls"))
        queued_tracks = []
        seen_posters = set()

        if break_jingles_enabled:
            queued_tracks.extend(await self._collect_break_jingle(ctx.guild, player))
        queued_tracks.extend(
            await self._collect_pool_tracks(
                ctx.guild, "ad_urls", ad_count, seen_posters, player, False
            )
        )
        if break_jingles_enabled:
            queued_tracks.extend(await self._collect_break_jingle(ctx.guild, player))

        if not queued_tracks:
            return await self._send_notice(ctx, "None of the configured ad break tracks could be played.")

        await self._enqueue_injected_tracks(ctx.guild, player, queued_tracks, is_break=True)
        await self.config.guild(ctx.guild).break_counter.set(self._pick_break_interval(
            settings["min_songs_until_break"], settings["max_songs_until_break"]
        ))
        await self.config.guild(ctx.guild).last_break_at.set(time.time())
        await self._send_notice(ctx, f"Queued an ad break with {len(queued_tracks)} track(s).")

    @adbreak.command(name="toggle")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_toggle(self, ctx: commands.Context):
        """Toggle automatic break insertion."""
        current = await self.config.guild(ctx.guild).enabled()
        await self.config.guild(ctx.guild).enabled.set(not current)
        if not current:
            await self.config.guild(ctx.guild).last_break_at.set(time.time())
            self._schedule_timer(ctx.guild)
        await self._send_notice(ctx, f"Breaks are now {'enabled' if not current else 'disabled'}.")

    @adbreak.command(name="interval")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_interval(self, ctx: commands.Context, minimum: int, maximum: Optional[int] = None):
        """Set a random song interval range for breaks. Use one value for a fixed interval."""
        if maximum is None:
            maximum = minimum
        if minimum < 0 or maximum < 0:
            return await self._send_notice(ctx, "Interval values must be 0 or greater.")
        if minimum > maximum:
            minimum, maximum = maximum, minimum

        next_break = self._pick_break_interval(minimum, maximum)
        await self.config.guild(ctx.guild).min_songs_until_break.set(minimum)
        await self.config.guild(ctx.guild).max_songs_until_break.set(maximum)
        await self.config.guild(ctx.guild).break_counter.set(next_break)
        await self._send_notice(
            ctx,
            f"Break interval set to {minimum}-{maximum} song(s). Next break in {next_break} song(s).",
        )

    @adbreak.command(name="timeinterval")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_timeinterval(self, ctx: commands.Context, minutes: int):
        """Set the time between breaks in minutes, or 0 to disable it."""
        if minutes < 0:
            return await self._send_notice(ctx, "The interval must be 0 or greater.")
        await self.config.guild(ctx.guild).time_interval_minutes.set(minutes)
        await self.config.guild(ctx.guild).last_break_at.set(time.time())
        if minutes:
            self._schedule_timer(ctx.guild)
        message = f"Time interval set to {minutes} minute(s)." if minutes else "Time interval disabled."
        await self._send_notice(ctx, message)

    @adbreak.command(name="adcount")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_adcount(self, ctx: commands.Context, minimum: int, maximum: Optional[int] = None):
        """Set how many ads each break targets. Use one value for a fixed count."""
        if maximum is None:
            maximum = minimum
        if minimum < 0 or maximum < 0:
            return await self._send_notice(ctx, "Ad count values must be 0 or greater.")
        if minimum > maximum:
            minimum, maximum = maximum, minimum

        await self.config.guild(ctx.guild).min_ads_per_break.set(minimum)
        await self.config.guild(ctx.guild).max_ads_per_break.set(maximum)
        await self._send_notice(ctx, f"Break ad count set to {minimum}-{maximum} ad(s).")

    @adbreak.command(name="jinglechance")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_jinglechance(self, ctx: commands.Context, chance: int):
        """Set the percent chance a random jingle plays between normal songs."""
        if chance < 0 or chance > 100:
            return await self._send_notice(ctx, "Chance must be between 0 and 100.")
        await self.config.guild(ctx.guild).jingle_chance.set(chance)
        await self._send_notice(ctx, f"Between-song jingle chance set to {chance}%.")

    @adbreak.command(name="breakjingles")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_breakjingles(self, ctx: commands.Context, enabled: Optional[bool] = None):
        """Toggle start/end jingles for ad breaks."""
        current = await self.config.guild(ctx.guild).break_jingles_enabled()
        if enabled is None:
            enabled = not current
        await self.config.guild(ctx.guild).break_jingles_enabled.set(enabled)
        await self._send_notice(ctx, f"Break start/end jingles are now {'enabled' if enabled else 'disabled'}.")

    @adbreak.command(name="volume")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_volume(self, ctx: commands.Context, volume: str):
        """Set the ad break volume (1–150), or use off to leave volume unchanged."""
        if volume.casefold() == "off":
            await self.config.guild(ctx.guild).adbreak_volume.set(None)
            await self._restore_break_volume(ctx.guild)
            return await self._send_notice(ctx, "Ad break volume override disabled. Playback volume will be left unchanged.")
        try:
            volume = int(volume)
        except ValueError:
            return await self._send_notice(ctx, "Use a volume from 1 to 150, or `off` to leave it unchanged.")
        if volume < 1 or volume > 150:
            return await self._send_notice(ctx, "Use a volume from 1 to 150, or `off` to leave it unchanged.")
        await self.config.guild(ctx.guild).adbreak_volume.set(volume)
        await self._send_notice(ctx, f"Ad break volume set to {volume}.")

    @adbreak.group(name="download", invoke_without_command=True)
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_download(self, ctx: commands.Context):
        """Download a media URL or supported page into the ad or jingle pool."""
        await self._send_notice(ctx, f"Use `{ctx.clean_prefix}adbreak download ad <url>` or `{ctx.clean_prefix}adbreak download jingle <url>`.")

    async def _download_and_store(self, ctx: commands.Context, source_url: str, key: str, label: str):
        async with self._library_change(ctx.guild):
            await self._download_and_store_active(ctx, source_url, key, label)

    @contextlib.asynccontextmanager
    async def _library_change(self, guild):
        guild_id = guild.id
        self._active_downloads[guild_id] = self._active_downloads.get(guild_id, 0) + 1
        try:
            async with self._library_locks.setdefault(guild_id, asyncio.Lock()):
                yield
        finally:
            self._active_downloads[guild_id] -= 1
            if not self._active_downloads[guild_id]:
                del self._active_downloads[guild_id]

    async def _download_and_store_active(self, ctx: commands.Context, source_url: str, key: str, label: str):
        source_url = source_url.strip()
        progress_message = await self._send_notice(ctx, f"Downloading {label.lower()} media...")
        downloaded_path = None
        normalized_path = None
        save_attempted = False
        try:
            local_source = self._local_ad_path(source_url) if key == "ad_urls" else None
            if local_source:
                downloaded_path, metadata = local_source, {"title": local_source.stem}
            else:
                downloaded_path, metadata = await self._download_media(ctx.guild, source_url)
            if key == "ad_urls":
                normalized_path = await self._normalize_ad_file(ctx.guild, downloaded_path)
            stored_path = normalized_path or downloaded_path
            track = await self._resolve_track(ctx.guild, str(stored_path))

            entries = await self.config.guild(ctx.guild).get_attr(key)()
            entry = self._build_pool_entry(str(stored_path), track)
            entry.update({"managed_file": True, "source_url": source_url})
            if not metadata.get("title"):
                metadata["title"] = downloaded_path.stem.rsplit("-", 1)[0]
            if normalized_path:
                entry["normalized_lufs"] = -10
                entry["original_file"] = str(downloaded_path)
            for key_name in ("title", "author"):
                if metadata.get(key_name):
                    entry[key_name] = metadata[key_name]
                    entry[f"source_{key_name}"] = metadata[key_name]
            entries.append(entry)
            save_attempted = True
            await self.config.guild(ctx.guild).get_attr(key).set(entries)
        except (aiohttp.ClientError, OSError, ValueError) as exc:
            if normalized_path is not None and not save_attempted:
                normalized_path.unlink(missing_ok=True)
            await self._finish_notice(ctx, progress_message, f"Could not download {label.lower()}: {exc}")
            return
        except Exception:
            if normalized_path is not None and not save_attempted:
                normalized_path.unlink(missing_ok=True)
            log.exception("Unexpected error while downloading %s for guild %s", label.lower(), ctx.guild.id)
            await self._finish_notice(ctx, progress_message, f"Could not download {label.lower()} due to an unexpected error.")
            return

        resolution_note = "\nPlayback could not be verified; the cog will try again when selecting tracks." if track is None else ""
        await self._finish_notice(ctx, progress_message,
                                  f"Added {label.lower()} #{len(entries)}: {self._entry_title(entries[-1])}{resolution_note}")

    async def _normalize_ad_file(self, guild: discord.Guild, source: Path) -> Path:
        directory = self._download_directory(guild)
        with tempfile.NamedTemporaryFile(dir=directory, prefix="media-", suffix=".mp3", delete=False) as output:
            target = Path(output.name)
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(source),
                "-map", "0:a:0", "-map_metadata", "0", "-vn", "-af", "loudnorm=I=-10:TP=-1.5:LRA=11",
                "-ar", "44100", "-b:a", "192k", "-y", str(target),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, stderr = await asyncio.wait_for(process.communicate(), timeout=300)
            except BaseException:
                if process.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    await process.communicate()
                raise
            if process.returncode:
                log.warning("FFmpeg failed to normalize downloaded ad: %s", stderr.decode(errors="replace")[-1000:])
                raise ValueError("FFmpeg could not normalize this audio; check the bot logs.")
            if not 0 < target.stat().st_size <= DOWNLOAD_MAX_BYTES:
                raise ValueError("The normalized audio is empty or exceeds the 100 MB size limit.")
            return target
        except BaseException:
            target.unlink(missing_ok=True)
            raise

    async def _measure_loudness(self, source: Path) -> tuple[float, float]:
        process = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-loglevel", "info", "-i", str(source),
            "-map", "0:a:0", "-af", "loudnorm=I=-10:TP=-1.5:LRA=11:print_format=json",
            "-f", "null", "-", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(process.communicate(), timeout=300)
        except BaseException:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.communicate()
            raise
        if process.returncode:
            log.warning("FFmpeg loudness measurement failed: %s", stderr.decode(errors="replace")[-1000:])
            raise ValueError("FFmpeg could not measure this file; check the bot logs.")
        report = stderr.decode(errors="replace")
        try:
            data = json.loads(report[report.rindex("{"):report.rindex("}") + 1])
            return float(data["input_i"]), float(data["input_tp"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError("FFmpeg did not return a readable loudness measurement.") from exc

    @adbreak.command(name="loudness")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_loudness(self, ctx: commands.Context, index: int):
        """Measure the saved local ad's loudness and true peak."""
        entries = await self.config.guild(ctx.guild).ad_urls()
        if index < 1 or index > len(entries):
            return await self._send_notice(ctx, "That ad number does not exist.")
        entry = entries[index - 1]
        source = self._normalize_track_source(self._entry_url(entry))
        path = Path(source).expanduser()
        if not path.is_absolute():
            return await self._send_notice(ctx, "This ad is not saved as a local file on Red's host, so its loudness cannot be measured here.")
        if not path.is_file():
            return await self._send_notice(ctx, "The ad file is not accessible on Red's host. Check the saved path and file permissions.")
        progress = await self._send_notice(ctx, f"Measuring ad #{index}...")
        try:
            integrated, true_peak = await self._measure_loudness(path)
        except FileNotFoundError:
            return await self._finish_notice(ctx, progress, "FFmpeg was not found on Red's host. Install FFmpeg to measure loudness.")
        except asyncio.TimeoutError:
            return await self._finish_notice(ctx, progress, "Loudness measurement timed out after 5 minutes.")
        except (OSError, ValueError) as exc:
            return await self._finish_notice(ctx, progress, f"Could not measure ad #{index}: {exc}")
        loudness = f"{integrated:.1f} LUFS" if math.isfinite(integrated) else "Not measurable (silent or too short)"
        peak = f"{true_peak:.1f} dBTP" if math.isfinite(true_peak) else "Not measurable"
        await self._finish_notice(ctx, progress,
                                  f"Ad #{index}: {self._entry_title(entry)}\nIntegrated loudness: **{loudness}**\n"
                                  f"True peak: **{peak}**\nMeasured from the saved file; playback volume is not included.")

    @adbreak.command(name="normalize")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_normalize(self, ctx: commands.Context):
        """Normalize existing local ads, keeping their original files."""
        if ctx.guild.id in self._normalizing_guilds:
            return await self._send_notice(ctx, "Ad normalization is already running for this server.")
        self._normalizing_guilds.add(ctx.guild.id)
        progress = None
        try:
            async with self._library_change(ctx.guild):
                progress = await self._send_notice(ctx, "Normalizing local ads. This may take a while...")
                entries = await self.config.guild(ctx.guild).ad_urls()
                updated = skipped = failed = 0
                for entry in entries:
                    if isinstance(entry, dict) and entry.get("normalized_lufs") == -10:
                        skipped += 1
                        continue
                    source = self._local_ad_path((entry.get("original_file") if isinstance(entry, dict) else None) or self._entry_url(entry))
                    if source is None:
                        skipped += 1
                        continue
                    target = None
                    save_attempted = False
                    try:
                        target = await self._normalize_ad_file(ctx.guild, source)
                        current = await self.config.guild(ctx.guild).ad_urls()
                        if entry not in current:
                            target.unlink(missing_ok=True)
                            skipped += 1
                            continue
                        replacement = {**(entry if isinstance(entry, dict) else {"title": source.stem}), "url": str(target), "managed_file": True, "normalized_lufs": -10,
                                       "original_file": str(source)}
                        current[current.index(entry)] = replacement
                        save_attempted = True
                        await self.config.guild(ctx.guild).ad_urls.set(current)
                        updated += 1
                    except Exception:
                        if target is not None and not save_attempted:
                            target.unlink(missing_ok=True)
                        log.exception("Could not normalize a downloaded ad for guild %s", ctx.guild.id)
                        failed += 1
                await self._finish_notice(ctx, progress, f"Normalization complete: {updated} updated, {skipped} skipped, {failed} failed. Original files were kept.")
        finally:
            self._normalizing_guilds.discard(ctx.guild.id)

    @adbreak_download.command(name="ad")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_download_ad(self, ctx: commands.Context, *, source_url: str):
        """Download a media URL or supported page and add it to the ad pool."""
        await self._download_and_store(ctx, source_url, "ad_urls", "ad")

    @adbreak.command(name="dad")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_dad(self, ctx: commands.Context, *, source_url: str):
        """Shortcut for downloading an ad."""
        await self._download_and_store(ctx, source_url, "ad_urls", "ad")

    @adbreak_download.command(name="jingle")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_download_jingle(self, ctx: commands.Context, *, source_url: str):
        """Download a media URL or supported page and add it to the jingle pool."""
        await self._download_and_store(ctx, source_url, "jingle_urls", "jingle")

    @adbreak.command(name="add")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_add(self, ctx: commands.Context, *, ad_url: str):
        """Add an ad track URL, local file path, or search query."""
        if self._local_ad_path(ad_url):
            return await self._download_and_store(ctx, ad_url, "ad_urls", "ad")
        async with self._library_change(ctx.guild):
            ad_entries = await self.config.guild(ctx.guild).ad_urls()
            normalized_source = self._normalize_track_source(ad_url)
            track = await self._resolve_track(ctx.guild, normalized_source)
            ad_entries.append(self._build_pool_entry(normalized_source, track))
            await self.config.guild(ctx.guild).ad_urls.set(ad_entries)
        await self._send_notice(ctx, f"Added ad #{len(ad_entries)}: {self._entry_title(ad_entries[-1])}")

    @adbreak.command(name="addjingle")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_addjingle(self, ctx: commands.Context, *, jingle_url: str):
        """Add a station jingle URL, local file path, or search query."""
        async with self._library_change(ctx.guild):
            jingle_entries = await self.config.guild(ctx.guild).jingle_urls()
            normalized_source = self._normalize_track_source(jingle_url)
            track = await self._resolve_track(ctx.guild, normalized_source)
            jingle_entries.append(self._build_pool_entry(normalized_source, track))
            await self.config.guild(ctx.guild).jingle_urls.set(jingle_entries)
        await self._send_notice(ctx, f"Added jingle #{len(jingle_entries)}: {self._entry_title(jingle_entries[-1])}")

    @adbreak.command(name="refreshmeta")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_refreshmeta(self, ctx: commands.Context):
        """Refresh saved titles and authors for all ads and jingles."""
        async with self._library_change(ctx.guild):
            ad_total, ad_updated, ad_failed = await self._refresh_pool_metadata(ctx.guild, "ad_urls")
            jingle_total, jingle_updated, jingle_failed = await self._refresh_pool_metadata(
                ctx.guild, "jingle_urls"
            )

        embed = await self._base_embed(
            ctx,
            title="Ad break · Metadata refresh",
            description="Results for saved titles and authors:",
        )
        embed.add_field(
            name="Ads",
            value=(
                f"Checked: {ad_total}\n"
                f"Updated: {ad_updated}\n"
                f"Failed to resolve: {ad_failed}"
            ),
            inline=True,
        )
        embed.add_field(
            name="Jingles",
            value=(
                f"Checked: {jingle_total}\n"
                f"Updated: {jingle_updated}\n"
                f"Failed to resolve: {jingle_failed}"
            ),
            inline=True,
        )
        await self._safe_ctx_send(ctx, embed=embed)

    @adbreak.command(name="remove")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_remove(self, ctx: commands.Context, index: int):
        """Remove an ad by its list number."""
        async with self._library_change(ctx.guild):
            ad_urls = await self.config.guild(ctx.guild).ad_urls()
            if index < 1 or index > len(ad_urls):
                return await self._send_notice(ctx, "That ad number does not exist.")
            removed = ad_urls.pop(index - 1)
            await self.config.guild(ctx.guild).ad_urls.set(ad_urls)
        await self._send_notice(ctx, f"Removed ad #{index}: {self._entry_title(removed)}")

    @adbreak.command(name="removejingle")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_removejingle(self, ctx: commands.Context, index: int):
        """Remove a jingle by its list number."""
        async with self._library_change(ctx.guild):
            jingle_urls = await self.config.guild(ctx.guild).jingle_urls()
            if index < 1 or index > len(jingle_urls):
                return await self._send_notice(ctx, "That jingle number does not exist.")
            removed = jingle_urls.pop(index - 1)
            await self.config.guild(ctx.guild).jingle_urls.set(jingle_urls)
        await self._send_notice(ctx, f"Removed jingle #{index}: {self._entry_title(removed)}")

    @adbreak.group(name="bank", invoke_without_command=True)
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_bank(self, ctx: commands.Context):
        """Manage banks shared by ads and jingles."""
        settings = await self.config.guild(ctx.guild).all()
        banks = settings.get("banks", {"default": True})
        lines = []
        for name, active in sorted(banks.items()):
            counts = [sum(1 for entry in settings[key] if (entry.get("bank", "default") if isinstance(entry, dict) else "default") == name) for key in ("ad_urls", "jingle_urls")]
            lines.append(f"{name}: {'active' if active else 'inactive'}, weight {settings.get('bank_weights', {}).get(name, 1)} ({counts[0]} ads, {counts[1]} jingles)")
        await self._send_notice(ctx, "\n".join(lines))

    @adbreak_bank.command(name="create")
    async def adbreak_bank_create(self, ctx: commands.Context, name: str):
        """Create an active bank; names use letters, numbers, underscores or hyphens."""
        name = name.lower()
        if not re.fullmatch(r"[a-z0-9_-]{1,32}", name):
            return await self._send_notice(ctx, "Use 1–32 letters, numbers, underscores or hyphens.")
        async with self._library_change(ctx.guild):
            banks = await self.config.guild(ctx.guild).banks()
            if name in banks:
                return await self._send_notice(ctx, "That bank already exists.")
            banks[name] = True
            await self.config.guild(ctx.guild).banks.set(banks)
        await self._send_notice(ctx, f"Created active bank {name}.")

    @adbreak_bank.command(name="activate")
    async def adbreak_bank_activate(self, ctx: commands.Context, name: str):
        """Activate a bank."""
        await self._set_bank_active(ctx, name, True)

    @adbreak_bank.command(name="deactivate")
    async def adbreak_bank_deactivate(self, ctx: commands.Context, name: str):
        """Deactivate a bank."""
        await self._set_bank_active(ctx, name, False)

    async def _set_bank_active(self, ctx, name, active):
        name = name.lower()
        async with self._library_change(ctx.guild):
            banks = await self.config.guild(ctx.guild).banks()
            if name not in banks:
                return await self._send_notice(ctx, "That bank does not exist.")
            banks[name] = active
            await self.config.guild(ctx.guild).banks.set(banks)
        await self._send_notice(ctx, f"Bank {name} is {'active' if active else 'inactive'}.")

    @adbreak_bank.command(name="weight")
    async def adbreak_bank_weight(self, ctx: commands.Context, name: str, weight: int):
        """Set a bank's relative selection weight (1–100)."""
        name = name.lower()
        if not 1 <= weight <= 100:
            return await self._send_notice(ctx, "Weight must be between 1 and 100.")
        async with self._library_change(ctx.guild):
            config = self.config.guild(ctx.guild)
            if name not in await config.banks():
                return await self._send_notice(ctx, "That bank does not exist.")
            weights = await config.bank_weights()
            weights[name] = weight
            await config.bank_weights.set(weights)
        await self._send_notice(ctx, f"Bank {name} weight is {weight}.")

    @adbreak_bank.command(name="move")
    async def adbreak_bank_move(self, ctx: commands.Context, kind: str, index: int, name: str):
        """Move an ad or jingle, identified by its library list number, to a bank."""
        key = {"ad": "ad_urls", "jingle": "jingle_urls"}.get(kind.lower())
        name = name.lower()
        if not key:
            return await self._send_notice(ctx, "Choose ad or jingle.")
        async with self._library_change(ctx.guild):
            config = self.config.guild(ctx.guild)
            if name not in await config.banks():
                return await self._send_notice(ctx, "That bank does not exist.")
            entries = await config.get_attr(key)()
            if index < 1 or index > len(entries):
                return await self._send_notice(ctx, "That list number does not exist.")
            entry = entries[index - 1]
            entry = dict(entry) if isinstance(entry, dict) else {"url": entry}
            entry["bank"] = name
            entries[index - 1] = entry
            await config.get_attr(key).set(entries)
        await self._send_notice(ctx, f"Moved {kind} #{index} to {name}.")

    @adbreak_bank.command(name="show")
    async def adbreak_bank_show(self, ctx: commands.Context, name: str):
        """Show library numbers belonging to a bank."""
        name = name.lower()
        settings = await self.config.guild(ctx.guild).all()
        if name not in settings.get("banks", {"default": True}):
            return await self._send_notice(ctx, "That bank does not exist.")
        lines = [f"{label} #{index}: {self._entry_title(entry)}" for key, label in (("ad_urls", "Ad"), ("jingle_urls", "Jingle")) for index, entry in enumerate(settings[key], 1) if (entry.get("bank", "default") if isinstance(entry, dict) else "default") == name]
        if not lines:
            return await self._send_notice(ctx, f"Bank {name} is empty.")
        for start in range(0, len(lines), 10):
            await self._send_notice(ctx, "\n".join(line[:160] for line in lines[start:start + 10]))

    @adbreak_bank.command(name="delete")
    async def adbreak_bank_delete(self, ctx: commands.Context, name: str, confirmation: str = ""):
        """Delete a bank after typing confirm; its entries return to default."""
        name = name.lower()
        if name == "default":
            return await self._send_notice(ctx, "The default bank cannot be deleted.")
        if confirmation.lower() != "confirm":
            return await self._send_notice(ctx, f"To delete {name} and move its entries to default, run `{ctx.clean_prefix}adbreak bank delete {name} confirm`.")
        async with self._library_change(ctx.guild):
            config = self.config.guild(ctx.guild)
            banks = await config.banks()
            if name not in banks:
                return await self._send_notice(ctx, "That bank does not exist.")
            for key in ("ad_urls", "jingle_urls"):
                entries = await config.get_attr(key)()
                for entry in entries:
                    if isinstance(entry, dict) and entry.get("bank") == name:
                        entry.pop("bank")
                await config.get_attr(key).set(entries)
            del banks[name]
            await config.banks.set(banks)
            weights = await config.bank_weights()
            weights.pop(name, None)
            await config.bank_weights.set(weights)
        await self._send_notice(ctx, f"Deleted {name}; its entries are now in default.")

    @adbreak.group(name="list", invoke_without_command=True)
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_list(self, ctx: commands.Context, page: int = 1):
        """List configured ads."""
        embed = await self._build_pool_list_embed(ctx, "ad_urls", "Ads", page)
        ad_entries = await self.config.guild(ctx.guild).ad_urls()
        total_pages = self._pool_page_count(ad_entries, "Ads")
        current_page = max(1, min(page, total_pages))
        view = AdbreakListView(self, ctx, "ad_urls", "Ads", current_page, total_pages)
        message = await self._safe_ctx_send(ctx, embed=embed, view=view)
        view.message = message

    @adbreak_list.command(name="jingles")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_list_jingles(self, ctx: commands.Context, page: int = 1):
        """List configured jingles."""
        embed = await self._build_pool_list_embed(ctx, "jingle_urls", "Jingles", page)
        jingle_entries = await self.config.guild(ctx.guild).jingle_urls()
        total_pages = self._pool_page_count(jingle_entries, "Jingles")
        current_page = max(1, min(page, total_pages))
        view = AdbreakListView(self, ctx, "jingle_urls", "Jingles", current_page, total_pages)
        message = await self._safe_ctx_send(ctx, embed=embed, view=view)
        view.message = message

    @adbreak.command(name="search")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_search(self, ctx: commands.Context, *, query: str):
        """Search ad and jingle titles, authors, and sources."""
        query = query.strip().casefold()
        if not query:
            return await self._send_notice(ctx, "Enter a search term.")
        settings = await self.config.guild(ctx.guild).all()
        lines = []
        for key, label in (("ad_urls", "Ad"), ("jingle_urls", "Jingle")):
            for index, entry in enumerate(settings[key], start=1):
                fields = [self._entry_title(entry), self._entry_author(entry), self._entry_url(entry)]
                if isinstance(entry, dict):
                    fields.append(entry.get("source_url", ""))
                if any(query in str(value).casefold() for value in fields):
                    lines.append(f"**{label}** · {self._format_pool_line(index, entry, 110)}")
        if not lines:
            return await self._send_notice(ctx, "No ads or jingles matched your search.")
        pages = ["\n".join(lines[start:start + 10]) for start in range(0, len(lines), 10)]
        view = SearchResultsView(self, ctx, pages)
        embed = await self._base_embed(ctx, "Ad break · Search", pages[0])
        embed.set_footer(text=f"{ctx.guild.name} | Page 1/{len(pages)} | Numbers may change if lists are edited")
        view.message = await self._safe_ctx_send(ctx, embed=embed, view=view)

    async def _check_library_entry(self, guild: discord.Guild, entry, semaphore: asyncio.Semaphore):
        diagnostics = {}
        try:
            async with semaphore:
                track = await asyncio.wait_for(
                    self._resolve_track(guild, self._entry_url(entry), diagnostics=diagnostics), timeout=20
                )
        except asyncio.TimeoutError:
            return "Could not check: lookup timed out"
        except Exception:
            log.warning("Library health lookup failed for guild %s", guild.id, exc_info=True)
            return "Could not check: lookup error; see bot logs"
        if track is not None:
            return None
        if diagnostics.get("local_file") == "not found or inaccessible":
            return "File unavailable on Red's host; Lavalink could not load it"
        if diagnostics.get("error"):
            return "Lavalink reported a load failure"
        return "Lavalink returned no playable track"

    @adbreak.command(name="health")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_health(self, ctx: commands.Context):
        """Check whether Audio can load saved ads and jingles."""
        if ctx.guild.id in self._health_checks:
            return await self._send_notice(ctx, "A library health check is already running for this server.")
        try:
            player = lavalink.get_player(ctx.guild.id)
        except Exception:
            player = None
        if player is None or getattr(player, "channel", None) is None:
            return await self._send_notice(ctx, "Connect Audio to a voice channel before checking the library.")
        self._health_checks.add(ctx.guild.id)
        try:
            settings = await self.config.guild(ctx.guild).all()
            items = [(label, index, entry) for key, label in (("ad_urls", "Ad"), ("jingle_urls", "Jingle"))
                     for index, entry in enumerate(settings[key], start=1)]
            if not items:
                return await self._send_notice(ctx, "There are no ads or jingles to check.")
            progress = await self._send_notice(ctx, f"Checking {len(items)} ads and jingles. This may take a while...")
            semaphore = asyncio.Semaphore(3)
            reasons = await asyncio.gather(*(self._check_library_entry(ctx.guild, entry, semaphore)
                                             for _, _, entry in items))
            problems = [(label, index, entry, reason) for (label, index, entry), reason in zip(items, reasons) if reason]
            header = (f"Checked **{len(items)}** entries · **{len(problems)}** could not be loaded or checked.\n"
                      "A successful lookup does not guarantee playback. Numbers may change if the lists are edited.")
            lines = [f"**{label}** · {self._format_pool_line(index, entry, 100)}\n{reason}"
                     for label, index, entry, reason in problems]
            pages = [header + "\n\n" + "\n\n".join(lines[start:start + 10])
                     for start in range(0, len(lines), 10)] or [header]
            view = SearchResultsView(self, ctx, pages, title="Ad break · Library health") if len(pages) > 1 else None
            embed = await self._base_embed(ctx, "Ad break · Library health", pages[0])
            embed.set_footer(text=f"{ctx.guild.name} | Page 1/{len(pages)} | Numbers may change if lists are edited")
            if progress is not None:
                try:
                    await progress.edit(embed=embed, view=view)
                    if view is not None:
                        view.message = progress
                    return
                except (discord.HTTPException, aiohttp.ClientError, OSError):
                    pass
            message = await self._safe_ctx_send(ctx, embed=embed, view=view)
            if view is not None:
                view.message = message
        finally:
            self._health_checks.discard(ctx.guild.id)

    @adbreak.command(name="cleanup")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_cleanup(self, ctx: commands.Context):
        """Preview unused downloaded files and confirm before deleting them."""
        if self._active_downloads:
            return await self._send_notice(ctx, "Wait for active library additions and downloads to finish before cleanup.")
        try:
            candidates = await self._unused_downloads(ctx.guild)
        except OSError:
            log.exception("Could not scan downloads for guild %s", ctx.guild.id)
            return await self._send_notice(ctx, "Could not scan the download folders. Check the bot logs.")
        if not candidates:
            return await self._send_notice(ctx, "No unused files were found in this server's available download folders.")
        selected, lines = [], []
        for path, snapshot in candidates:
            name = discord.utils.escape_markdown(path.name.replace("\n", "\\n").replace("\r", "\\r"))
            line = f"• {name} — {snapshot[2]:,} bytes\n  `{discord.utils.escape_markdown(str(path.parent))}`"
            if len("\n".join(lines + [line])) > 3000 or len(selected) == 10:
                break
            selected.append((path, snapshot))
            lines.append(line)
        if not selected:
            return await self._send_notice(ctx, "The first filename is too long to display safely; no files were selected.")
        remaining = len(candidates) - len(selected)
        description = ("These files are not referenced in any ad break library. "
                       "Check whether they are used elsewhere before confirming deletion:\n\n") + "\n".join(lines)
        if remaining:
            description += f"\n\n{remaining} more file(s) are not included. Run cleanup again to review them."
        view = CleanupView(self, ctx, selected)
        embed = await self._base_embed(ctx, "Ad break · Cleanup", description)
        view.message = await self._safe_ctx_send(ctx, embed=embed, view=view)

    @adbreak.command(name="resetcounter")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_guild=True)
    async def adbreak_resetcounter(self, ctx: commands.Context):
        """Reset the break countdown using the configured interval range."""
        settings = await self.config.guild(ctx.guild).all()
        next_break = self._pick_break_interval(
            settings["min_songs_until_break"], settings["max_songs_until_break"]
        )
        await self.config.guild(ctx.guild).break_counter.set(next_break)
        await self._send_notice(ctx, f"Break counter reset. Next break in {next_break} song(s).")

    @commands.Cog.listener()
    async def on_red_audio_track_start(
        self, guild: discord.Guild, track: lavalink.Track, requester: discord.Member
    ):
        if not guild or not track:
            return

        extras = getattr(track, "extras", {}) or {}
        if not extras.get("red_audio_radio_ad") and not extras.get("red_audio_radio_jingle"):
            await self._restore_break_volume(guild)
        if extras.get("red_audio_radio_ad") and not extras.get("red_audio_radio_jingle") and not extras.get("red_audio_radio_preview"):
            source = extras.get("red_audio_radio_source")
            if source:
                recent = await self.config.guild(guild).recent_ads()
                recent = [item for item in recent if item != source]
                await self.config.guild(guild).recent_ads.set((recent + [source])[-RECENT_AD_LIMIT:])
        if not extras.get("red_audio_radio_ad") and not extras.get("red_audio_radio_jingle"):
            self._schedule_timer(guild)
            settings = await self.config.guild(guild).all()
            if settings["enabled"] and settings["time_interval_minutes"] and not settings["last_break_at"]:
                await self.config.guild(guild).last_break_at.set(time.time())
        if not extras.get("red_audio_radio_volume_start"):
            return

        settings = await self.config.guild(guild).all()
        try:
            player = lavalink.get_player(guild.id)
        except Exception:
            return
        await self._apply_break_volume(guild, player, settings)

    @commands.Cog.listener()
    async def on_red_audio_track_end(
        self, guild: discord.Guild, track: lavalink.Track, requester: discord.Member
    ):
        if not guild or not track:
            return

        pending_tracks = self._pending_break_tracks.get(guild.id)
        if pending_tracks is not None and id(track) in pending_tracks:
            pending_tracks.discard(id(track))
            if not pending_tracks:
                self._pending_break_tracks.pop(guild.id, None)

            extras = getattr(track, "extras", {}) or {}
            if extras.get("red_audio_radio_break_end"):
                await self.config.guild(guild).last_break_at.set(time.time())
            if extras.get("red_audio_radio_volume_end"):
                await self._restore_break_volume(guild)
            return

        extras = getattr(track, "extras", {}) or {}
        if extras.get("red_audio_radio_ad") or extras.get("red_audio_radio_jingle"):
            return

        settings = await self.config.guild(guild).all()
        if not settings["enabled"]:
            return

        if guild.id in self._break_in_progress or self._pending_break_tracks.get(guild.id):
            return

        player = lavalink.get_player(guild.id)
        autoplay_enabled = await self._audio_autoplay_enabled(guild)
        min_songs_until_break = settings["min_songs_until_break"]
        max_songs_until_break = settings["max_songs_until_break"]
        break_counter = settings["break_counter"]
        interval = settings["time_interval_minutes"]
        last_break = settings["last_break_at"]
        if interval and not last_break:
            last_break = time.time()
            await self.config.guild(guild).last_break_at.set(last_break)
        break_triggered = bool(interval and time.time() - last_break >= interval * 60)
        if not break_triggered and (not player.queue and not autoplay_enabled
                                    or getattr(requester, "id", None) == getattr(guild.me, "id", None)):
            return

        if min_songs_until_break > 0 and max_songs_until_break > 0:
            break_counter -= 1
            if break_counter > 0 and not break_triggered:
                await self.config.guild(guild).break_counter.set(break_counter)
            elif break_counter <= 0:
                break_triggered = True

        if not break_triggered:
            standalone_tracks = await self._maybe_collect_standalone_jingle(guild, settings, player)
            await self._enqueue_injected_tracks(guild, player, standalone_tracks)
            return

        await self._queue_automatic_break(guild, player, settings)

    async def _queue_automatic_break(self, guild: discord.Guild, player: lavalink.Player,
                                     settings: dict, *, timed: bool = False) -> bool:
        if guild.id in self._break_in_progress or self._pending_break_tracks.get(guild.id):
            return False
        self._break_in_progress.add(guild.id)
        try:
            ad_count = min(len(self._active_entries(settings, "ad_urls")), self._pick_target_ads(settings))
            if ad_count <= 0:
                return False

            break_jingles_enabled = settings["break_jingles_enabled"] and bool(self._active_entries(settings, "jingle_urls"))

            queued_tracks = []
            seen_posters = set()

            if break_jingles_enabled:
                queued_tracks.extend(await self._collect_break_jingle(guild, player))

            ads = await self._collect_pool_tracks(guild, "ad_urls", ad_count, seen_posters, player, False)
            if not ads:
                return False
            queued_tracks.extend(ads)

            if break_jingles_enabled:
                queued_tracks.extend(await self._collect_break_jingle(guild, player))

            if timed:
                current_settings = await self.config.guild(guild).all()
                interval = current_settings["time_interval_minutes"]
                current = getattr(player, "current", None)
                extras = getattr(current, "extras", {}) or {}
                if (not current_settings["enabled"] or not interval or not current_settings["last_break_at"]
                        or time.time() - current_settings["last_break_at"] < interval * 60
                        or current is None or extras.get("red_audio_radio_ad") or extras.get("red_audio_radio_jingle")
                        or self._pending_break_tracks.get(guild.id)):
                    return False
                settings = current_settings

            await self._enqueue_injected_tracks(guild, player, queued_tracks, is_break=True)
            await self.config.guild(guild).break_counter.set(
                self._pick_break_interval(settings["min_songs_until_break"], settings["max_songs_until_break"])
            )
            await self.config.guild(guild).last_break_at.set(time.time())
            return True
        finally:
            self._break_in_progress.discard(guild.id)

    @commands.command()
    async def mycom(self, ctx):
        """Send a test response."""
        await self._safe_ctx_send(ctx, "I can do stuff!")
