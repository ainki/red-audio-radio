import ast
import unittest
from pathlib import Path
from types import SimpleNamespace


def load_methods():
    source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
    tree = ast.parse(source.read_text())
    names = {"_selection_entries", "_collect_pool_tracks", "_preview_pool_tracks", "on_red_audio_track_start", "_poster_key"}
    methods = [node for node in ast.walk(tree) if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and node.name in names]
    for method in methods:
        method.decorator_list = []
        for arg in method.args.args:
            arg.annotation = None
        method.returns = None
    cls = ast.ClassDef(name="Cog", bases=[], keywords=[], body=methods, decorator_list=[])
    namespace = {"RECENT_AD_LIMIT": 10, "random": __import__("random")}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])), str(source), "exec"), namespace)
    return namespace["Cog"]


class Config:
    def __init__(self, entries, recent):
        self.entries = entries
        self.recent = recent
        self.recent_ads = self

    async def all(self): return {}
    def guild(self, guild): return self
    def get_attr(self, key):
        async def get(): return list(self.entries)
        return get
    async def __call__(self): return list(self.recent)
    async def set(self, value): self.recent = value


class AdHistoryTest(unittest.IsolatedAsyncioTestCase):
    def test_unknown_authors_use_track_identity(self):
        cog = load_methods()()
        self.assertEqual(cog._poster_key(SimpleNamespace(author=" Unknown ", uri="file:///one")), "file:///one")
        self.assertEqual(cog._poster_key(SimpleNamespace(author="UNKNOWN ARTIST", uri="file:///two")), "file:///two")
        self.assertEqual(cog._poster_key(SimpleNamespace(author="Same Artist", uri="file:///two")), "same artist")

    async def test_unseen_first_oldest_fallback_and_record_only_on_start(self):
        cog = load_methods()()
        cog.config = Config(["new", "old", "recent"], ["old", "recent"])
        cog._shuffled_entries = lambda entries: list(reversed(entries))
        cog._entry_url = lambda entry: entry
        cog._pool_urls = lambda guild, key: cog.config.get_attr(key)()
        cog._poster_key = lambda track: track.author
        cog._track_title = lambda source, title: title or source
        cog._entry_title = lambda entry: entry
        cog._entry_author = lambda entry: "Unknown"
        async def resolve(guild, source):
            return SimpleNamespace(author=source, title=source, uri=source, extras={})
        cog._resolve_track = resolve
        def build(player, guild, track, is_jingle):
            track.extras.update(red_audio_radio_ad=True, red_audio_radio_jingle=is_jingle)
            return track
        cog._build_break_track = build
        guild = SimpleNamespace(id=1)
        preview, _ = await cog._preview_pool_tracks(guild, "ad_urls", 3, set())
        selected = await cog._collect_pool_tracks(guild, "ad_urls", 3, set(), None, False)
        self.assertEqual([item["title"] for item in preview], ["new", "old", "recent"])
        self.assertEqual([track.title for track in selected], ["new", "old", "recent"])
        self.assertEqual(cog.config.recent, ["old", "recent"])
        await cog.on_red_audio_track_start(guild, selected[0], None)
        self.assertEqual(cog.config.recent, ["old", "recent", "new"])
        await cog.on_red_audio_track_start(guild, selected[1], None)
        self.assertEqual(cog.config.recent, ["recent", "new", "old"])
        for index in range(12):
            track = SimpleNamespace(extras={"red_audio_radio_ad": True, "red_audio_radio_source": str(index)})
            await cog.on_red_audio_track_start(guild, track, None)
        self.assertEqual(cog.config.recent, [str(index) for index in range(2, 12)])
        jingle = SimpleNamespace(extras={"red_audio_radio_ad": True, "red_audio_radio_jingle": True,
                                         "red_audio_radio_source": "jingle"})
        await cog.on_red_audio_track_start(guild, jingle, None)
        self.assertNotIn("jingle", cog.config.recent)
        self.assertEqual(await cog._selection_entries(guild, "jingle_urls", ["a", "b"]), ["b", "a"])


if __name__ == "__main__":
    unittest.main()
