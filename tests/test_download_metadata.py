import ast
import tempfile
import types
import unittest
from pathlib import Path


class DownloadMetadataTest(unittest.TestCase):
    def test_page_download_keeps_source_metadata_and_requests_embedding(self):
        source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
        tree = ast.parse(source.read_text())
        method = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "_download_page_media")
        module = ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[]))
        captured = {}

        class Downloader:
            def __init__(self, options):
                captured.update(options)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def extract_info(self, url, download):
                Path(captured["outtmpl"].replace("%(ext)s", "mp3")).write_bytes(b"audio")
                return {"title": "Video title", "channel": "Channel name"}

        def parse_options(args):
            captured["args"] = args
            return types.SimpleNamespace(ydl_opts={"postprocessors": ["metadata"]})

        fake = types.SimpleNamespace(YoutubeDL=Downloader, parse_options=parse_options,
                                     utils=types.SimpleNamespace(DownloadError=Exception))
        namespace = {"Path": Path, "tempfile": tempfile, "yt_dlp": fake, "DOWNLOAD_MAX_BYTES": 100}
        exec(compile(module, str(source), "exec"), namespace)
        with tempfile.TemporaryDirectory() as directory:
            path, metadata = namespace["_download_page_media"](None, Path(directory), "https://example.com")
            self.assertEqual(path.read_bytes(), b"audio")
            self.assertEqual(path.suffix, ".mp3")
            self.assertEqual(metadata, {"title": "Video title", "author": "Channel name"})
            self.assertIn("--embed-metadata", captured["args"])
            self.assertIn("--extract-audio", captured["args"])
            self.assertEqual(captured["args"][captured["args"].index("--audio-format") + 1], "mp3")
            self.assertIn("%(channel,uploader|)s:%(meta_artist)s", captured["args"])


if __name__ == "__main__":
    unittest.main()
