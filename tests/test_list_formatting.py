import ast
import unittest
from pathlib import Path
from urllib.parse import unquote, urlparse


class ListFormattingTest(unittest.TestCase):
    def test_long_urls_do_not_break_markdown_or_page_limits(self):
        source = Path(__file__).resolve().parents[1] / "red_audio_radio" / "red_audio_radio.py"
        tree = ast.parse(source.read_text())
        cog = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "RedAudioRadio")
        names = {"_entry_url", "_entry_title", "_track_title", "_entry_author", "_truncate_title",
                 "_truncate_text", "_format_link_title", "_format_pool_line", "_paginate_pool_entries"}
        methods = [node for node in cog.body if isinstance(node, ast.FunctionDef) and node.name in names]
        cls = ast.ClassDef(name="Cog", bases=[], keywords=[], body=methods, decorator_list=[])
        namespace = {"Path": Path, "urlparse": urlparse, "unquote": unquote}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])), str(source), "exec"), namespace)
        cog = namespace["Cog"]()
        entry = {"url": "https://example.com/" + "x" * 500, "title": "A track", "author": "Artist"}
        line = cog._format_pool_line(1, entry, 80)
        self.assertIn("A track", line)
        self.assertNotIn("](https:", line)
        self.assertLessEqual(len(line), 80)
        self.assertTrue(all(len(page) <= 1100 for page in cog._paginate_pool_entries([entry] * 25, "Ads")))
        entry["url"] = "https://example.com/track"
        self.assertIn("](https://example.com/track)", cog._format_pool_line(1, entry))


if __name__ == "__main__":
    unittest.main()
