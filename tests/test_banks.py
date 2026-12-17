import ast
import unittest
from pathlib import Path


class BankSelectionTest(unittest.TestCase):
    def test_only_active_bank_entries_are_selected(self):
        path = Path(__file__).resolve().parents[1] / 'red_audio_radio' / 'red_audio_radio.py'
        tree = ast.parse(path.read_text())
        method = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == '_active_entries')
        method.decorator_list = []
        namespace = {}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), str(path), 'exec'), namespace)
        select = namespace['_active_entries']
        entries = ['legacy', {'url': 'new'}, {'url': 'off', 'bank': 'night'}, {'url': 'on', 'bank': 'day'}]
        settings = {'ad_urls': entries, 'banks': {'default': True, 'night': False, 'day': True}}
        self.assertEqual(select(settings, 'ad_urls'), [entries[0], entries[1], entries[3]])
        settings['banks']['default'] = False
        self.assertEqual(select(settings, 'ad_urls'), [entries[3]])
        self.assertEqual(select({'ad_urls': entries[:2]}, 'ad_urls'), entries[:2])
