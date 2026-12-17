import ast
import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace


def load_cog(player):
    source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
    tree = ast.parse(source.read_text())
    names = {"_check_library_entry", "adbreak_health"}
    methods = [node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name in names]
    for method in methods:
        method.decorator_list = []
        for arg in method.args.args:
            arg.annotation = None
        method.returns = None
    cls = ast.ClassDef(name="Cog", bases=[], keywords=[], body=methods, decorator_list=[])
    class View:
        def __init__(self, cog, ctx, pages, title):
            self.pages, self.title, self.message = pages, title, None
    namespace = {"asyncio": asyncio, "lavalink": SimpleNamespace(get_player=lambda _: player),
                 "SearchResultsView": View, "discord": SimpleNamespace(HTTPException=Exception),
                 "aiohttp": SimpleNamespace(ClientError=Exception),
                 "log": SimpleNamespace(warning=lambda *args, **kwargs: None)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])), str(source), "exec"), namespace)
    return namespace["Cog"]()


class HealthTest(unittest.IsolatedAsyncioTestCase):
    async def test_real_lookup_outcomes_and_external_lavalink(self):
        cog = load_cog(None)
        cog._entry_url = lambda entry: entry
        async def resolve(guild, source, diagnostics):
            if source == "external-file":
                diagnostics["local_file"] = "not found or inaccessible"
                return "loaded by external Lavalink"
            if source == "missing":
                diagnostics["local_file"] = "not found or inaccessible"
                return None
            if source == "error":
                diagnostics["error"] = "decoder failed"
                return None
            if source == "timeout":
                raise asyncio.TimeoutError()
            return None
        cog._resolve_track = resolve
        guild, semaphore = SimpleNamespace(id=1), asyncio.Semaphore(3)
        self.assertIsNone(await cog._check_library_entry(guild, "external-file", semaphore))
        self.assertIn("unavailable on Red", await cog._check_library_entry(guild, "missing", semaphore))
        self.assertIn("load failure", await cog._check_library_entry(guild, "error", semaphore))
        self.assertIn("timed out", await cog._check_library_entry(guild, "timeout", semaphore))
        self.assertIn("no playable track", await cog._check_library_entry(guild, "empty", semaphore))

    async def test_reports_original_indices_across_pages_without_mutating_library(self):
        player = SimpleNamespace(channel=object())
        cog = load_cog(player)
        settings = {"ad_urls": [f"ad-{i}" for i in range(12)], "jingle_urls": ["jingle-good", "jingle-bad"]}
        before = {key: list(value) for key, value in settings.items()}
        class Config:
            def guild(self, guild): return self
            async def all(self): return settings
        cog.config, cog._health_checks = Config(), set()
        async def check(guild, entry, semaphore):
            return None if entry == "jingle-good" else "Lavalink returned no playable track"
        cog._check_library_entry = check
        cog._format_pool_line = lambda index, entry, limit: f"{index}. {entry}"
        class Embed:
            def __init__(self, description): self.description = description
            def set_footer(self, **kwargs): pass
        async def base(ctx, title, description): return Embed(description)
        cog._base_embed = base
        class Progress:
            async def edit(self, **kwargs):
                self.embed, self.view = kwargs["embed"], kwargs["view"]
        progress = Progress()
        async def notice(ctx, message): return progress
        cog._send_notice = notice
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1, name="Test"))
        await cog.adbreak_health(ctx)
        self.assertEqual(len(progress.view.pages), 2)
        self.assertIn("**Ad** · 1. ad-0", progress.view.pages[0])
        self.assertIn("**Ad** · 12. ad-11", progress.view.pages[1])
        self.assertIn("**Jingle** · 2. jingle-bad", progress.view.pages[1])
        self.assertNotIn("jingle-good", "".join(progress.view.pages))
        self.assertEqual(settings, before)
        self.assertEqual(cog._health_checks, set())


if __name__ == "__main__":
    unittest.main()
