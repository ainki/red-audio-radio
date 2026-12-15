import ast
import unittest
from pathlib import Path
from types import SimpleNamespace


def load_preview(player):
    source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
    tree = ast.parse(source.read_text())
    method = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name == "_preview_single")
    for arg in method.args.args:
        arg.annotation = None
    method.returns = None
    namespace = {"lavalink": SimpleNamespace(get_player=lambda _: player)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), str(source), "exec"), namespace)
    return namespace["_preview_single"]


class PreviewTest(unittest.IsolatedAsyncioTestCase):
    async def test_preview_queues_next_without_interrupting_or_playing_paused_track(self):
        player = SimpleNamespace(channel=SimpleNamespace(id=1), queue=["existing"], is_playing=False, current="paused")
        async def play(): self.fail("A paused track must not be interrupted")
        player.play = play
        async def get_entries(): return [{"url": "first"}, {"url": "second"}]
        config = SimpleNamespace(guild=lambda guild: SimpleNamespace(get_attr=lambda key: get_entries))
        track = SimpleNamespace(extras={})
        async def resolve(guild, source, diagnostics=None):
            self.assertEqual(source, "second")
            return track
        messages = []
        async def notice(ctx, message): messages.append(message)
        cog = SimpleNamespace(config=config, _entry_url=lambda entry: entry["url"], _resolve_track=resolve,
                              _build_break_track=lambda player, guild, track, is_jingle: track,
                              _entry_title=lambda entry: entry["url"], _send_notice=notice)
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1))
        await load_preview(player)(cog, ctx, "ad_urls", 2, "ad")
        self.assertEqual(player.queue, [track, "existing"])
        self.assertTrue(track.extras["red_audio_radio_preview"])
        self.assertIn("Queued next", messages[-1])
        await load_preview(player)(cog, ctx, "ad_urls", 3, "ad")
        self.assertEqual(player.queue, [track, "existing"])
        self.assertIn("does not exist", messages[-1])
        player.current = None
        player.queue.clear()
        played = []
        async def start(): played.append(True)
        player.play = start
        await load_preview(player)(cog, ctx, "jingle_urls", 2, "jingle")
        self.assertEqual(played, [True])
        self.assertIn("Playing", messages[-1])


if __name__ == "__main__":
    unittest.main()
