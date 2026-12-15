import ast
import unittest
from pathlib import Path
from types import SimpleNamespace


class OverviewTest(unittest.IsolatedAsyncioTestCase):
    async def test_both_commands_show_same_settings_and_player(self):
        source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
        tree = ast.parse(source.read_text())
        names = {"adbreak", "adbreak_status", "_send_adbreak_overview"}
        methods = [node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name in names]
        for method in methods:
            method.decorator_list = []
            for arg in method.args.args:
                arg.annotation = None
            method.returns = None
        cls = ast.ClassDef(name="Cog", bases=[], keywords=[], body=methods, decorator_list=[])
        player = SimpleNamespace(current="track", queue=[1, 2])
        namespace = {"lavalink": SimpleNamespace(get_player=lambda _: player)}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])), str(source), "exec"), namespace)
        cog = namespace["Cog"]()
        settings = dict(enabled=True, min_songs_until_break=2, max_songs_until_break=5,
                        min_ads_per_break=1, max_ads_per_break=3, ad_urls=[1], jingle_urls=[],
                        time_interval_minutes=20, jingle_chance=25, break_jingles_enabled=True,
                        adbreak_volume=None)
        async def all_settings(): return settings
        cog.config = SimpleNamespace(guild=lambda guild: SimpleNamespace(all=all_settings))
        cog._break_countdown = lambda settings, guild_id: ("2 songs remaining", "10m remaining")
        class Embed:
            def __init__(self, title, description):
                self.title, self.description, self.fields = title, description, {}
            def add_field(self, *, name, value, inline): self.fields[name] = value
        async def base(ctx, title, description=None): return Embed(title, description)
        sent = []
        async def send(ctx, *, embed): sent.append(embed)
        cog._base_embed, cog._safe_ctx_send = base, send
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1))
        await cog.adbreak(ctx)
        await cog.adbreak_status(ctx)
        self.assertEqual((sent[0].title, sent[0].description, sent[0].fields),
                         (sent[1].title, sent[1].description, sent[1].fields))
        self.assertEqual(sent[0].fields["Queued tracks"], "2")
        self.assertEqual(sent[0].fields["Time countdown"], "10m remaining")


if __name__ == "__main__":
    unittest.main()
