import ast
import tempfile
import unittest
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace


def load_cog(player, query_type):
    source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
    tree = ast.parse(source.read_text())
    names = {"_localtracks_directory", "_download_directory", "_resolve_track"}
    methods = [node for node in ast.walk(tree) if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and node.name in names]
    for method in methods:
        for arg in method.args.args:
            arg.annotation = None
        method.returns = None
    cls = ast.ClassDef(name="Cog", bases=[], keywords=[], body=methods, decorator_list=[])
    namespace = {"Path": Path, "PureWindowsPath": PureWindowsPath, "Query": query_type, "SimpleNamespace": SimpleNamespace,
                 "lavalink": SimpleNamespace(get_player=lambda _: player),
                 "log": SimpleNamespace(debug=lambda *args, **kwargs: None)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])), str(source), "exec"), namespace)
    return namespace["Cog"]()


class AudioResolutionTest(unittest.IsolatedAsyncioTestCase):
    async def test_failed_local_lookup_records_lavalink_reason(self):
        async def load(query):
            return SimpleNamespace(tracks=[], load_type="LOAD_FAILED", exception_message="Unsupported format")
        class LocalQuery:
            @staticmethod
            def process_input(source, folder):
                class Result:
                    is_local = True
                    def __str__(self): return source
                return Result()
        cog = load_cog(SimpleNamespace(load_tracks=load), LocalQuery)
        cog._normalize_track_source = lambda value: value
        cog._audio_cog = lambda: SimpleNamespace(local_folder_current_path=Path("/tmp"), api_interface=None)
        with tempfile.NamedTemporaryFile() as file:
            diagnostics = {}
            self.assertIsNone(await cog._resolve_track(SimpleNamespace(id=1), file.name, diagnostics=diagnostics))
        self.assertEqual(diagnostics, {"local_file": "found", "audio_local": True,
                                       "load_type": "LOAD_FAILED", "error": "Unsupported format"})

    async def test_local_files_use_path_and_correct_download_directory(self):
        calls = []
        async def load(query):
            calls.append(query)
            return SimpleNamespace(tracks=["resolved track"])
        class LocalQuery:
            @staticmethod
            def process_input(source, folder):
                class Result:
                    is_local = True
                    def __str__(self): return "audio-parsed:" + source
                return Result()
        player = SimpleNamespace(load_tracks=load)
        cog = load_cog(player, LocalQuery)
        cog._normalize_track_source = lambda value: value
        with tempfile.TemporaryDirectory() as temp:
            audio = SimpleNamespace(local_folder_current_path=Path(temp), api_interface=None)
            cog._audio_cog = lambda: audio
            guild = SimpleNamespace(id=123)
            self.assertEqual(cog._download_directory(guild), Path(temp) / "localtracks" / "red-audio-radio" / "123")
            old_path = str(Path(temp) / "red-audio-radio" / "123" / "existing.webm")
            self.assertEqual(await cog._resolve_track(guild, old_path), "resolved track")
            self.assertEqual(calls, [old_path])
            audio.local_folder_current_path = Path(temp) / "localtracks"
            self.assertEqual(cog._download_directory(guild), Path(temp) / "localtracks" / "red-audio-radio" / "123")

    async def test_remote_lookup_is_not_cache_only(self):
        class RemoteQuery:
            @staticmethod
            def process_input(source, folder): return source
        async def fetch(ctx, player, query, **kwargs):
            self.assertFalse(kwargs["lazy"])
            return SimpleNamespace(tracks=["track"]), True
        cog = load_cog(SimpleNamespace(), RemoteQuery)
        cog._normalize_track_source = lambda value: value
        cog._audio_cog = lambda: SimpleNamespace(local_folder_current_path=Path("/tmp"), api_interface=SimpleNamespace(fetch_track=fetch))
        self.assertEqual(await cog._resolve_track(SimpleNamespace(id=1), "https://example.com"), "track")

    async def test_missing_local_paths_never_become_youtube_searches(self):
        calls = []
        async def load(query):
            calls.append(query)
            return SimpleNamespace(tracks=[])
        class SearchQuery:
            @staticmethod
            def process_input(source, folder):
                class Result:
                    is_local = False
                    def __str__(self): return "ytsearch:" + source
                return Result()
        async def fetch(*args, **kwargs):
            self.fail("Local paths must never be sent to a search API")
        cog = load_cog(SimpleNamespace(load_tracks=load), SearchQuery)
        cog._normalize_track_source = lambda value: value.removeprefix("file://")
        cog._audio_cog = lambda: SimpleNamespace(local_folder_current_path=Path("/tmp"), api_interface=SimpleNamespace(fetch_track=fetch))
        guild = SimpleNamespace(id=1)
        for path in ("/root/jingles/missing.mp3", "file:///root/jingles/missing.mp3", "localtracks/jingles/missing.mp3"):
            self.assertIsNone(await cog._resolve_track(guild, path))
        self.assertEqual(calls, ["/root/jingles/missing.mp3", "/root/jingles/missing.mp3", "localtracks/jingles/missing.mp3"])


if __name__ == "__main__":
    unittest.main()
