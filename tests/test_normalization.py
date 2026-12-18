import ast
import asyncio
import contextlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace


def load_normalizer():
    source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
    tree = ast.parse(source.read_text())
    method = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name == "_normalize_ad_file")
    for arg in method.args.args:
        arg.annotation = None
    method.returns = None
    namespace = {"Path": Path, "tempfile": tempfile, "asyncio": asyncio, "DOWNLOAD_MAX_BYTES": 100 * 1024 * 1024,
                 "contextlib": contextlib, "log": SimpleNamespace(warning=lambda *args: None)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), str(source), "exec"), namespace)
    return namespace["_normalize_ad_file"]


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools are not installed")
class NormalizationTest(unittest.IsolatedAsyncioTestCase):
    async def test_existing_library_updates_local_ads(self):
        source_file = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
        tree = ast.parse(source_file.read_text())
        method = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name == "adbreak_normalize")
        method.decorator_list = []
        for arg in method.args.args:
            arg.annotation = None
        method.returns = None
        namespace = {"Path": Path, "asyncio": asyncio, "log": SimpleNamespace(exception=lambda *args: None)}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), str(source_file), "exec"), namespace)
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / "original.mp3"
            original.write_bytes(b"original")
            previous = Path(directory) / "previous.mp3"
            previous.write_bytes(b"old normalized audio")
            saved = [{"url": str(previous), "original_file": str(original), "normalized_lufs": -14,
                      "title": "Ad title", "source_url": "https://example.com", "managed_file": True},
                     {"url": str(original), "title": "Manual entry"}]
            class Value:
                async def __call__(self): return [dict(entry) for entry in saved]
                async def set(self, value): saved[:] = value
            config = SimpleNamespace(guild=lambda guild: SimpleNamespace(ad_urls=Value()))
            @contextlib.asynccontextmanager
            async def change(guild): yield
            async def normalize(guild, source):
                self.assertEqual(source, original)
                target = Path(directory) / "normalized.mp3"
                target.write_bytes(b"normalized")
                return target
            async def send(ctx, message): return None
            result = []
            async def finish(ctx, progress, message): result.append(message)
            cog = SimpleNamespace(_normalizing_guilds=set(), _library_change=change, _send_notice=send,
                                  config=config, _normalize_track_source=lambda value: value,
                                  _local_ad_path=lambda value: Path(value) if Path(value).is_file() else None,
                                  _entry_url=lambda entry: entry["url"], _normalize_ad_file=normalize,
                                  _finish_notice=finish)
            await namespace["adbreak_normalize"](cog, SimpleNamespace(guild=SimpleNamespace(id=1)))
            self.assertEqual(saved[0]["title"], "Ad title")
            self.assertEqual(saved[0]["original_file"], str(original))
            self.assertEqual(saved[0]["normalized_lufs"], -10)
            self.assertEqual(saved[1]["title"], "Manual entry")
            self.assertEqual(original.read_bytes(), b"original")
            self.assertEqual(saved[1]["normalized_lufs"], -10)
            self.assertIn("2 updated, 0 skipped", result[0])

    async def test_real_normalization_keeps_source_and_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "original.mp3"
            create = await asyncio.create_subprocess_exec(
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
                "-af", "volume=0.1", "-metadata", "title=Test title", "-metadata", "artist=Test channel",
                "-y", str(source), stderr=asyncio.subprocess.PIPE)
            _, error = await create.communicate()
            self.assertEqual(create.returncode, 0, error.decode())
            original = source.read_bytes()
            cog = SimpleNamespace(_download_directory=lambda guild: Path(directory))
            target = await load_normalizer()(cog, SimpleNamespace(id=1), source)
            self.assertNotEqual(source, target)
            self.assertEqual(source.read_bytes(), original)
            probe = await asyncio.create_subprocess_exec(
                "ffprobe", "-v", "error", "-show_entries", "format_tags=title,artist", "-of", "json", str(target),
                stdout=asyncio.subprocess.PIPE)
            stdout, _ = await probe.communicate()
            tags = json.loads(stdout)["format"]["tags"]
            self.assertEqual(tags["title"], "Test title")
            self.assertEqual(tags["artist"], "Test channel")
            measure = await asyncio.create_subprocess_exec(
                "ffmpeg", "-hide_banner", "-i", str(target), "-af", "loudnorm=I=-10:TP=-1.5:LRA=11:print_format=json",
                "-f", "null", "-", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            _, stderr = await measure.communicate()
            report = stderr.decode()
            loudness = float(json.loads(report[report.rfind("{"):report.rfind("}") + 1])["input_i"])
            self.assertAlmostEqual(loudness, -10, delta=1.5)

    async def test_invalid_audio_leaves_source_and_no_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "invalid.mp3"
            source.write_bytes(b"not audio")
            cog = SimpleNamespace(_download_directory=lambda guild: Path(directory))
            with self.assertRaises(ValueError):
                await load_normalizer()(cog, SimpleNamespace(id=1), source)
            self.assertEqual(list(Path(directory).iterdir()), [source])


if __name__ == "__main__":
    unittest.main()
