import ast
import contextlib
import unittest
from pathlib import Path
from types import SimpleNamespace


def load_cog(player):
    source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
    tree = ast.parse(source.read_text())
    names = {"_apply_break_volume", "_restore_break_volume", "_enqueue_injected_tracks", "on_red_audio_track_start", "adbreak_volume"}
    methods = [node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name in names]
    for method in methods:
        method.decorator_list = []
        for arg in method.args.args + method.args.kwonlyargs:
            arg.annotation = None
        method.returns = None
    cls = ast.ClassDef(name="Cog", bases=[], keywords=[], body=methods, decorator_list=[])
    namespace = {"contextlib": contextlib, "lavalink": SimpleNamespace(get_player=lambda _: player),
                 "log": SimpleNamespace(warning=lambda *args, **kwargs: None)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])), str(source), "exec"), namespace)
    return namespace["Cog"]()


class VolumeTest(unittest.IsolatedAsyncioTestCase):
    async def test_next_normal_track_restores_volume_after_skipped_break_end(self):
        player = SimpleNamespace(volume=80)
        async def set_volume(value): player.volume = value
        player.set_volume = set_volume
        cog = load_cog(player)
        cog._pre_break_volume = {}
        cog._schedule_timer = lambda guild: None
        async def all_settings(): return {"enabled": False, "time_interval_minutes": 0}
        cog.config = SimpleNamespace(guild=lambda guild: SimpleNamespace(all=all_settings))
        guild = SimpleNamespace(id=1)
        await cog._apply_break_volume(guild, player, {"adbreak_volume": 100})
        self.assertEqual(player.volume, 100)
        await cog.on_red_audio_track_start(guild, SimpleNamespace(extras={}), None)
        self.assertEqual(player.volume, 80)
        self.assertEqual(cog._pre_break_volume, {})

    async def test_off_disables_override_and_restores_active_volume(self):
        player = SimpleNamespace(volume=100)
        async def set_volume(value): player.volume = value
        player.set_volume = set_volume
        cog = load_cog(player)
        cog._pre_break_volume = {1: 80}
        values = []
        async def set_config(value): values.append(value)
        cog.config = SimpleNamespace(guild=lambda guild: SimpleNamespace(adbreak_volume=SimpleNamespace(set=set_config)))
        messages = []
        async def notice(ctx, message): messages.append(message)
        cog._send_notice = notice
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1))
        await cog.adbreak_volume(ctx, "off")
        self.assertEqual(values, [None])
        self.assertEqual(player.volume, 80)
        self.assertIn("disabled", messages[-1])

    async def test_single_ad_break_has_volume_boundaries(self):
        player = SimpleNamespace(current="playing", queue=[], is_playing=True)
        cog = load_cog(player)
        cog._pending_break_tracks = {}
        ad = SimpleNamespace(extras={})
        await cog._enqueue_injected_tracks(SimpleNamespace(id=1), player, [ad], is_break=True)
        self.assertTrue(ad.extras["red_audio_radio_volume_start"])
        self.assertTrue(ad.extras["red_audio_radio_volume_end"])


if __name__ == "__main__":
    unittest.main()
