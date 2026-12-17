import ast
import asyncio
import math
import unittest
from pathlib import Path
from types import SimpleNamespace


def load_listener():
    source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
    tree = ast.parse(source.read_text())
    cog = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "RedAudioRadio")
    listener = next(node for node in cog.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "on_red_audio_track_end")
    listener.decorator_list = []
    listener.args.args[1].annotation = listener.args.args[2].annotation = listener.args.args[3].annotation = None
    module = ast.fix_missing_locations(ast.Module(body=[listener], type_ignores=[]))
    namespace = {"time": SimpleNamespace(time=lambda: 1300), "lavalink": SimpleNamespace(get_player=lambda _: SimpleNamespace(queue=[1]))}
    exec(compile(module, str(source), "exec"), namespace)
    return namespace["on_red_audio_track_end"]


def load_method(name, player, now=1300):
    source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
    tree = ast.parse(source.read_text())
    method = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
    method.decorator_list = []
    for arg in method.args.args + method.args.kwonlyargs:
        arg.annotation = None
    method.returns = None
    namespace = {"time": SimpleNamespace(time=lambda: now), "lavalink": SimpleNamespace(get_player=lambda _: player),
                 "asyncio": asyncio}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), str(source), "exec"), namespace)
    return namespace[name]


class Value:
    def __init__(self, settings, key):
        self.settings, self.key = settings, key

    async def set(self, value):
        self.settings[self.key] = value


class Config:
    def __init__(self, settings):
        self.settings = settings

    def guild(self, guild):
        return self

    async def all(self):
        return dict(self.settings)

    def __getattr__(self, name):
        return Value(self.settings, name)


class TimeIntervalTest(unittest.IsolatedAsyncioTestCase):
    async def test_due_timer_queues_break_before_current_track_ends(self):
        settings = dict(enabled=True, time_interval_minutes=20, last_break_at=100,
                        min_songs_until_break=2, max_songs_until_break=5, break_counter=4,
                        ad_urls=["ad"], jingle_urls=[], break_jingles_enabled=False)
        current = SimpleNamespace(extras={})
        next_track = SimpleNamespace(extras={})
        ad = SimpleNamespace(extras={"red_audio_radio_ad": True})
        player = SimpleNamespace(current=current, queue=[next_track], is_playing=True)
        async def play(): self.fail("The current track must not be interrupted")
        player.play = play
        async def collect(*args): return [ad]
        cog = SimpleNamespace(config=Config(settings), _pending_break_tracks={}, _break_in_progress=set(),
                              _active_entries=lambda settings, key: settings[key], _pick_target_ads=lambda _: 1, _pick_break_interval=lambda *_: 3,
                              _collect_pool_tracks=collect)
        cog._enqueue_injected_tracks = lambda guild, player, tracks, is_break=False: load_method(
            "_enqueue_injected_tracks", player)(cog, guild, player, tracks, is_break)
        cog._queue_automatic_break = lambda guild, player, settings, timed=False: load_method(
            "_queue_automatic_break", player)(cog, guild, player, settings, timed=timed)
        guild = SimpleNamespace(id=1)
        await load_method("_watch_time_interval", player)(cog, guild)
        self.assertIs(player.current, current)
        self.assertEqual(player.queue, [ad, next_track])
        self.assertEqual(settings["break_counter"], 3)
        self.assertEqual(settings["last_break_at"], 1300)
        self.assertIn(id(ad), cog._pending_break_tracks[1])

    async def test_paused_current_track_is_not_replaced(self):
        current = SimpleNamespace(extras={})
        player = SimpleNamespace(current=current, queue=[], is_playing=False)
        async def play(): self.fail("Paused playback must not be replaced")
        player.play = play
        cog = SimpleNamespace(_pending_break_tracks={})
        ad = SimpleNamespace(extras={})
        await load_method("_enqueue_injected_tracks", player)(cog, SimpleNamespace(id=1), player, [ad], True)
        self.assertEqual(player.queue, [ad])

    async def test_disabling_timer_during_track_resolution_does_not_queue(self):
        settings = dict(enabled=True, time_interval_minutes=20, last_break_at=100,
                        min_songs_until_break=2, max_songs_until_break=5, break_counter=4,
                        ad_urls=["ad"], jingle_urls=[], break_jingles_enabled=False)
        player = SimpleNamespace(current=SimpleNamespace(extras={}), queue=[], is_playing=True)
        async def collect(*args):
            settings["enabled"] = False
            return [SimpleNamespace(extras={})]
        async def enqueue(*args, **kwargs): self.fail("Disabled breaks must not be queued")
        cog = SimpleNamespace(config=Config(settings), _pending_break_tracks={}, _break_in_progress=set(),
                              _active_entries=lambda settings, key: settings[key], _pick_target_ads=lambda _: 1, _pick_break_interval=lambda *_: 3,
                              _collect_pool_tracks=collect, _enqueue_injected_tracks=enqueue)
        result = await load_method("_queue_automatic_break", player)(
            cog, SimpleNamespace(id=1), player, dict(settings), timed=True)
        self.assertFalse(result)
        self.assertEqual(settings["break_counter"], 4)
        self.assertEqual(settings["last_break_at"], 100)

    def test_countdown_states(self):
        source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
        tree = ast.parse(source.read_text())
        method = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "_break_countdown")
        module = ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[]))
        namespace = {"time": SimpleNamespace(time=lambda: 1300), "math": math}
        exec(compile(module, str(source), "exec"), namespace)
        countdown = namespace["_break_countdown"]
        cog = SimpleNamespace(_break_in_progress=set())
        settings = dict(enabled=True, min_songs_until_break=2, max_songs_until_break=5,
                        break_counter=1, time_interval_minutes=20, last_break_at=1200)
        self.assertEqual(countdown(cog, settings, 1), ("1 song remaining", "18m 20s remaining"))
        settings["last_break_at"] = 100
        self.assertEqual(countdown(cog, settings, 1)[1], "Due at the next eligible track end")
        settings["last_break_at"] = 0
        self.assertEqual(countdown(cog, settings, 1)[1], "Starts when playback begins")
        settings["time_interval_minutes"] = 0
        self.assertEqual(countdown(cog, settings, 1)[1], "Disabled")
        settings["enabled"] = False
        self.assertEqual(countdown(cog, settings, 1), ("Automatic breaks disabled", "Automatic breaks disabled"))

    async def test_time_or_song_count_triggers_and_resets_after_success(self):
        for last_break, count, ads, expected in [(100, 4, [1], True), (1290, 1, [1], True), (1290, 4, [1], False), (100, 4, [], False)]:
            settings = dict(enabled=True, time_interval_minutes=20, last_break_at=last_break,
                            min_songs_until_break=2, max_songs_until_break=5, break_counter=count,
                            ad_urls=ads, jingle_urls=[], break_jingles_enabled=False)
            queued = []
            async def autoplay(guild): return False
            async def collect(*args): return [SimpleNamespace(extras={})]
            async def enqueue(guild, player, tracks, is_break=False):
                if is_break:
                    queued.extend(tracks)
            async def standalone(*args): return []
            cog = SimpleNamespace(config=Config(settings), _pending_break_tracks={}, _break_in_progress=set(),
                                  _audio_autoplay_enabled=autoplay, _active_entries=lambda settings, key: settings[key], _pick_target_ads=lambda _: 1,
                                  _collect_pool_tracks=collect, _enqueue_injected_tracks=enqueue,
                                  _pick_break_interval=lambda *_: 3, _maybe_collect_standalone_jingle=standalone)
            async def queue_break(guild, player, current_settings):
                return await load_method("_queue_automatic_break", player)(cog, guild, player, current_settings)
            cog._queue_automatic_break = queue_break
            guild = SimpleNamespace(id=1, me=SimpleNamespace(id=2))
            await load_listener()(cog, guild, SimpleNamespace(extras={}), SimpleNamespace(id=3))
            self.assertEqual(bool(queued), expected)
            if expected:
                self.assertEqual((settings["break_counter"], settings["last_break_at"]), (3, 1300))
            elif not ads:
                self.assertEqual((settings["break_counter"], settings["last_break_at"]), (count, last_break))


if __name__ == "__main__":
    unittest.main()
