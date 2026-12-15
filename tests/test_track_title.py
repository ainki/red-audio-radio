import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlparse


class TrackTitleTest(unittest.TestCase):
    def test_local_filename_fallback_and_existing_titles(self):
        source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
        tree = ast.parse(source.read_text())
        cog = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "RedAudioRadio")
        methods = [node for node in cog.body if isinstance(node, ast.FunctionDef) and node.name in {"_track_title", "_entry_title", "_entry_url", "_build_pool_entry"}]
        cls = ast.ClassDef(name="Cog", bases=[], keywords=[], body=methods, decorator_list=[])
        module = ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[]))
        namespace = {"Path": Path, "urlparse": urlparse, "unquote": unquote}
        exec(compile(module, str(source), "exec"), namespace)
        cog = namespace["Cog"]()
        self.assertEqual(cog._build_pool_entry("/music/My ad.mp3", SimpleNamespace(title="Unknown title"))["title"], "My ad")
        self.assertEqual(cog._entry_title({"url": "file:///music/My%20ad.webm", "title": "Unknown title"}), "My ad")
        self.assertEqual(cog._build_pool_entry("/music/My ad.mp3", SimpleNamespace(title="Real title"))["title"], "Real title")
        self.assertEqual(cog._build_pool_entry("https://example.com/song.mp3")["title"], "https://example.com/song.mp3")


if __name__ == "__main__":
    unittest.main()
