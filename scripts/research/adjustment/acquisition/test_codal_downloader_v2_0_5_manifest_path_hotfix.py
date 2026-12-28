#!/usr/bin/env python3
"""Static regression tests for the v2.0.5 manifest-path hotfix."""
from __future__ import annotations

import ast
from pathlib import Path
import unittest

SOURCE = Path(__file__).with_name("download_codal_corporate_actions.py")


def load_collect_symbol():
    source = SOURCE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "collect_symbol"]
    if len(nodes) != 1:
        raise AssertionError(f"Expected one collect_symbol function, found {len(nodes)}")
    return source, nodes[0]


def target_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    return None


class ManifestPathRegressionTests(unittest.TestCase):
    def test_script_keeps_same_logical_version(self):
        source, _ = load_collect_symbol()
        self.assertIn('VERSION = "2.0.5"', source)

    def test_run_manifest_has_dedicated_variable(self):
        _, node = load_collect_symbol()
        found = False
        for child in ast.walk(node):
            if isinstance(child, ast.Assign) and any(target_name(t) == "run_manifest_path" for t in child.targets):
                self.assertEqual(ast.unparse(child.value), "run_dir / 'manifest.json'")
                found = True
        self.assertTrue(found)

    def test_letter_manifest_has_dedicated_variable(self):
        _, node = load_collect_symbol()
        found = False
        for child in ast.walk(node):
            if isinstance(child, ast.Assign) and any(target_name(t) == "letter_manifest_path" for t in child.targets):
                self.assertEqual(ast.unparse(child.value), "letter_dir / 'download_manifest.json'")
                found = True
        self.assertTrue(found)

    def test_letter_manifest_write_uses_letter_path(self):
        _, node = load_collect_symbol()
        calls = [n for n in ast.walk(node) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == "json_write_atomic"]
        self.assertTrue(any(
            len(call.args) >= 2 and isinstance(call.args[0], ast.Name)
            and call.args[0].id == "letter_manifest_path"
            for call in calls
        ))

    def test_run_summary_write_uses_run_path(self):
        _, node = load_collect_symbol()
        calls = [n for n in ast.walk(node) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == "json_write_atomic"]
        self.assertTrue(any(
            len(call.args) >= 2 and isinstance(call.args[0], ast.Name)
            and call.args[0].id == "run_manifest_path"
            and isinstance(call.args[1], ast.Name) and call.args[1].id == "summary"
            for call in calls
        ))

    def test_no_ambiguous_manifest_path_name_remains(self):
        _, node = load_collect_symbol()
        names = [n.id for n in ast.walk(node) if isinstance(n, ast.Name)]
        self.assertNotIn("manifest_path", names)


if __name__ == "__main__":
    unittest.main(verbosity=2)
