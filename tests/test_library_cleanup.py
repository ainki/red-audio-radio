import ast
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlparse


def load_cog(data_path):
    source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
    tree = ast.parse(source.read_text())
    names = {"_entry_url", "_localtracks_directory", "_cleanup_directories", "_referenced_files", "_file_snapshot", "_unused_downloads", "_cleanup_files"}
    methods = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    for method in methods:
        for arg in method.args.args:
            arg.annotation = None
        method.returns = None
    cls = ast.ClassDef(name="Cog", bases=[], keywords=[], body=methods, decorator_list=[])
    namespace = {"Path": Path, "urlparse": urlparse, "unquote": unquote,
                 "re": re, "data_manager": SimpleNamespace(cog_data_path=lambda _: data_path)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])), str(source), "exec"), namespace)
    return namespace["Cog"]()


class Config:
    def __init__(self): self.guilds = {}
    async def all_guilds(self): return self.guilds


class CleanupTest(unittest.IsolatedAsyncioTestCase):
    async def test_search_finds_both_libraries_with_original_numbers(self):
        source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
        tree = ast.parse(source.read_text())
        method = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name == "adbreak_search")
        method.decorator_list = []
        for arg in method.args.args + method.args.kwonlyargs:
            arg.annotation = None
        method.returns = None
        class View:
            def __init__(self, cog, ctx, pages): self.pages = pages
        namespace = {"SearchResultsView": View}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), str(source), "exec"), namespace)
        class SearchConfig:
            def guild(self, guild): return self
            async def all(self):
                return {"ad_urls": [{"title": "Other"}, {"title": "HELLO radio"}],
                        "jingle_urls": [{"title": "Song", "author": "Hello artist"}]}
        class Embed:
            def set_footer(self, **kwargs): pass
        result = {}
        async def embed(ctx, title, description):
            result["text"] = description
            return Embed()
        async def send(ctx, **kwargs): return None
        cog = SimpleNamespace(config=SearchConfig(), _entry_title=lambda entry: entry.get("title", ""),
                              _entry_author=lambda entry: entry.get("author", ""),
                              _entry_url=lambda entry: entry.get("url", ""),
                              _format_pool_line=lambda index, entry, limit: f"{index}. {entry['title']}",
                              _base_embed=embed, _safe_ctx_send=send)
        ctx = SimpleNamespace(guild=SimpleNamespace(name="Test"))
        await namespace["adbreak_search"](cog, ctx, query="  hello  ")
        self.assertIn("**Ad** · 2. HELLO radio", result["text"])
        self.assertIn("**Jingle** · 1. Song", result["text"])

    async def test_confirmation_rechecks_references_changes_and_symlinks(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            audio = root / "audio"
            target = audio / "red-audio-radio" / "123"
            target.mkdir(parents=True)
            legacy = root / "cog" / "downloads" / "123"
            legacy.mkdir(parents=True)
            for name in ("keep-aaaaaaaaaaaa.mp3", "changed-bbbbbbbbbbbb.mp3", "unused-cccccccccccc.mp3", "relative-dddddddddddd.mp3", ".partial"):
                (target / name).write_bytes(b"audio")
            (legacy / "old-eeeeeeeeeeee.mp3").write_bytes(b"old")
            (legacy / "backup-aaaaaaaaaaaa.mp3").write_bytes(b"backup")
            (target / "manual.mp3").write_bytes(b"manual")
            (target / "link-ffffffffffff.mp3").symlink_to(target / "unused-cccccccccccc.mp3")
            cog = load_cog(root / "cog")
            cog.config = Config()
            cog.config.guilds = {456: {"ad_urls": [(target / "keep-aaaaaaaaaaaa.mp3").as_uri(),
                                                   {"url": "https://example.com", "original_file": str(legacy / "backup-aaaaaaaaaaaa.mp3")}],
                                       "jingle_urls": ["localtracks/relative-dddddddddddd.mp3"]}}
            cog._audio_cog = lambda: SimpleNamespace(local_folder_current_path=audio)
            cog._active_downloads = {}
            guild = SimpleNamespace(id=123)
            candidates = await cog._unused_downloads(guild)
            self.assertEqual({path.name for path, _ in candidates}, {"changed-bbbbbbbbbbbb.mp3", "unused-cccccccccccc.mp3", "old-eeeeeeeeeeee.mp3"})
            (target / "changed-bbbbbbbbbbbb.mp3").write_bytes(b"changed")
            cog.config.guilds[456]["jingle_urls"].append(str(target / "unused-cccccccccccc.mp3"))
            cog._active_downloads[123] = 1
            with self.assertRaises(RuntimeError):
                await cog._cleanup_files(guild, candidates)
            cog._active_downloads.clear()
            self.assertEqual(await cog._cleanup_files(guild, candidates), (1, 2, 0))
            self.assertFalse((legacy / "old-eeeeeeeeeeee.mp3").exists())
            self.assertTrue((target / "changed-bbbbbbbbbbbb.mp3").exists())
            self.assertTrue((target / "unused-cccccccccccc.mp3").exists())
            self.assertTrue((target / "link-ffffffffffff.mp3").is_symlink())
            self.assertTrue((target / "manual.mp3").exists())
            self.assertTrue((legacy / "backup-aaaaaaaaaaaa.mp3").exists())


if __name__ == "__main__":
    unittest.main()
