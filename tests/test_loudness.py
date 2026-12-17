import ast
import asyncio
import contextlib
import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace


def load_method(name):
    source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
    tree = ast.parse(source.read_text())
    method = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
    method.decorator_list = []
    for arg in method.args.args:
        arg.annotation = None
    method.returns = None
    namespace = {"Path": Path, "asyncio": asyncio, "contextlib": contextlib, "json": json, "math": math,
                 "log": SimpleNamespace(warning=lambda *args: None)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), str(source), "exec"), namespace)
    return namespace[name]


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is not installed")
class LoudnessTest(unittest.IsolatedAsyncioTestCase):
    async def test_real_measurement_and_silence_leave_files_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, audio_filter in (("tone", "sine=frequency=440:duration=5"),
                                       ("silence", "anullsrc=r=44100:cl=mono:d=5")):
                path = Path(directory) / f"{name}.wav"
                create = await asyncio.create_subprocess_exec(
                    "ffmpeg", "-v", "error", "-f", "lavfi", "-i", audio_filter, "-y", str(path),
                    stderr=asyncio.subprocess.PIPE)
                _, error = await create.communicate()
                self.assertEqual(create.returncode, 0, error.decode())
                original = path.read_bytes()
                integrated, peak = await load_method("_measure_loudness")(None, path)
                self.assertEqual(path.read_bytes(), original)
                if name == "tone":
                    self.assertTrue(math.isfinite(integrated))
                    self.assertTrue(math.isfinite(peak))
                    self.assertLess(integrated, 0)
                else:
                    self.assertFalse(math.isfinite(integrated))

    async def test_invalid_audio_returns_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.mp3"
            path.write_bytes(b"not audio")
            with self.assertRaises(ValueError):
                await load_method("_measure_loudness")(None, path)


class LoudnessCommandTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_local_saved_ad_is_measured_and_values_are_displayed(self):
        with tempfile.NamedTemporaryFile(suffix=".mp3") as file:
            class Config:
                def guild(self, guild): return self
                async def ad_urls(self): return [{"url": file.name, "title": "Ad"}, {"url": "https://example.com/ad.mp3"}]
            results = []
            async def notice(ctx, message):
                results.append(message)
                return None
            async def finish(ctx, progress, message): results.append(message)
            async def measure(path):
                self.assertEqual(path, Path(file.name))
                return -10.2, -1.6
            cog = SimpleNamespace(config=Config(), _entry_url=lambda entry: entry["url"],
                                  _entry_title=lambda entry: entry["title"], _normalize_track_source=lambda value: value,
                                  _send_notice=notice, _finish_notice=finish, _measure_loudness=measure)
            ctx = SimpleNamespace(guild=SimpleNamespace(id=1))
            command = load_method("adbreak_loudness")
            await command(cog, ctx, 1)
            self.assertIn("-10.2 LUFS", results[-1])
            self.assertIn("-1.6 dBTP", results[-1])
            await command(cog, ctx, 2)
            self.assertIn("not saved as a local file", results[-1])
            await command(cog, ctx, 3)
            self.assertIn("does not exist", results[-1])


if __name__ == "__main__":
    unittest.main()
