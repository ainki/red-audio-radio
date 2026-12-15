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
                                  _audio_autoplay_enabled=autoplay, _pick_target_ads=lambda _: 1,
                                  _collect_pool_tracks=collect, _enqueue_injected_tracks=enqueue,
                                  _pick_break_interval=lambda *_: 3, _maybe_collect_standalone_jingle=standalone)
            guild = SimpleNamespace(id=1, me=SimpleNamespace(id=2))
            await load_listener()(cog, guild, SimpleNamespace(extras={}), SimpleNamespace(id=3))
            self.assertEqual(bool(queued), expected)
            if expected:
                self.assertEqual((settings["break_counter"], settings["last_break_at"]), (3, 1300))
            elif not ads:
                self.assertEqual((settings["break_counter"], settings["last_break_at"]), (count, last_break))


if __name__ == "__main__":
    unittest.main()
