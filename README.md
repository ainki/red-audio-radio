# red-audio-radio

Red V3 cog for inserting configurable ads and jingles around Red Audio playback.

Package path: `red_audio_radio/`

Load it in Red with:

1. `[p]addpath <this-repo-folder>`
2. `[p]load red_audio_radio`

Basic usage:

1. `[p]adbreak add <youtube-url|stream-url|/absolute/path/to/file.mp3>`
2. `[p]adbreak addjingle <youtube-url|stream-url|/absolute/path/to/file.mp3>`
3. `[p]adbreak download ad <media-url>` (shortcut: `[p]adbreak dad <media-url>`)
4. `[p]adbreak download jingle <media-url>`
5. `[p]adbreak interval 2 5`
   `[p]adbreak timeinterval 20` enables a 20-minute interval; use `0` to disable it.
6. `[p]adbreak adcount 1 3`
7. `[p]adbreak jinglechance 25`
8. `[p]adbreak breakjingles true`
9. `[p]adbreak volume 120`
10. `[p]adbreak toggle`
11. `[p]adbreak list`
12. `[p]adbreak list jingles`
  
Behavior notes:

1. `adbreak interval 2 5` means ad breaks trigger after a random 2 to 5 normal songs.
   The optional time interval runs alongside the song interval: whichever is reached first triggers a break after the current track finishes. Both reset after a break. Time is elapsed clock time, including pauses and idle time; the clock starts when the interval is configured or breaks are enabled, and resets when a break finishes.
2. `adbreak adcount 1 3` means each break targets a random 1 to 3 ads (default is `1-3`).
   Ads not among the last 10 played are preferred; older ads are reused when needed. This history is per server and survives restarts. Jingles are unaffected.
3. `adbreak jinglechance 25` means there is a 25% chance to play a random standalone jingle between normal songs.
4. `adbreak breakjingles true` makes ad breaks play a random jingle at the start and end of the break.
5. `adbreak volume 120` sets the playback volume used during ad breaks, from 1 to 150, and restores the previous volume when the break ends. Use `adbreak volume off` to disable the override and leave the player's volume unchanged.
6. `adbreak list` shows the ad pool only.
7. `adbreak list jingles` shows the jingle pool only.
8. Download commands accept direct HTTP(S) media URLs and supported media pages, including YouTube, using yt-dlp. Only a single item is downloaded from a playlist URL. Some sites may require additional authentication or external tools supported by yt-dlp.
   Page downloads require FFmpeg on the bot host; they are converted to MP3 for Lavalink compatibility and tagged with the title and channel, which are also saved in the adbreak pool. Direct media downloads retain their original format. Existing downloads are not converted or retagged.
9. Downloads are limited to 100 MB and stored under Red Audio's `localtracks/red-audio-radio/<guild ID>` folder. Existing downloads remain in their original location. MP3, MP4, and other formats are supported when Red Audio/Lavalink can decode them. Lavalink must be able to access the files at the same path as Red.
10. Downloaded files are retained when their adbreak entry is removed.
11. Local files are accepted when you pass a filesystem path to a file Red Audio/Lavalink can decode. If a `file://` URI is provided, it is converted back to a filesystem path before lookup.

Library maintenance commands:

1. `[p]adbreak remove <number>`
2. `[p]adbreak removejingle <number>`
3. `[p]adbreak refreshmeta`
4. `[p]adbreak resetcounter`
5. `[p]adbreak search <text>` searches ads and jingles by title, author, or source. Results show the corresponding list numbers.
6. `[p]adbreak cleanup` previews up to 10 files with cog-generated names that are not referenced in any ad break library, from this server's current and legacy download folders. Confirm to delete only the files shown; repeat to review additional files. Check whether files are used elsewhere in Audio before deleting them. Changed files, symlinks, and hidden files are skipped. Wait for library additions and downloads to finish first.
7. `[p]adbreak normalize` normalizes existing local ads to approximately −10 LUFS in new MP3 copies and keeps the originals. Unavailable files and entries already normalized to −10 LUFS are skipped; jingles and non-local tracks are not changed. Ads previously normalized to a different target are processed again from their original files. Future downloaded ads are normalized automatically. FFmpeg must be installed on the bot host.

Helpful inspection commands:

1. `[p]adbreak` shows the song and time countdowns. A time countdown that is due waits for the next eligible track to finish.
2. `[p]adbreak status` shows the same overview and player status as `[p]adbreak`.
3. `[p]adbreak preview` shows a sample break selection.
4. `[p]adbreak preview ad <number>` and `[p]adbreak preview jingle <number>` play the selected track if Audio is idle, or queue it next without interrupting the current track. Audio must already be connected to a voice channel. Previews do not count as ad breaks or change recent-ad history.
5. `[p]adbreak loudness <number>` measures the saved local ad's integrated LUFS and true peak with FFmpeg. This measures the file before playback volume is applied; remote URLs and files unavailable on Red's host cannot be measured.
6. `[p]adbreak health` checks ads and jingles through Audio/Lavalink and reports list numbers that could not be loaded or checked. Audio must be connected to a voice channel. A successful lookup does not guarantee the track will play; results use list numbers from when the check started.

## Banks

Ads and jingles share named banks. Existing entries, new additions, and downloads belong to `default` unless moved. Use `[p]adbreak bank` to list banks and their status, `[p]adbreak bank create <name>` to create an active bank, and `[p]adbreak bank activate <name>` or `[p]adbreak bank deactivate <name>` to control playback. Multiple banks can be active at once.

Use `[p]adbreak bank show <name>` to see its entries and library numbers, then `[p]adbreak bank move <ad|jingle> <number> <name>` to assign an entry. Add or download first, then move it if it belongs in another bank. `[p]adbreak bank delete <name>` displays the confirmation command; confirming moves its entries to default. The default bank cannot be deleted.

Set relative bank selection weights with `[p]adbreak bank weight <name> <1-100>`. The default weight is 1; a bank weighted 2 is chosen twice as often as one weighted 1 when both have eligible entries. Ads and jingles are balanced separately among banks containing that type. Recent ads are preferred less often within each bank; unavailable or duplicate tracks can affect actual shares.

`[p]adbreak dad <path>` also accepts a local file on the bot host (an absolute path or a path under Audio’s localtracks folder), keeps the original, and creates a normalized ad copy. Direct HTTP(S) downloads are normalized as well. Use `[p]adbreak normalize` to process existing local ads. Playback verification requires Audio to be connected and Lavalink to be able to access the saved path.
