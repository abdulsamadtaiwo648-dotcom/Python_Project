"""Escaping of user-controlled text in server templates and the React helper."""

import os
import shutil
import subprocess

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOSTILE_NAME = 'Ada </script><img src=x onerror=alert(1)> "quoted" \'single\'   back\\slash'


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is needed to run the TypeScript helper")
def test_react_escape_helper_encodes_every_html_special_character():
    script = (
        "import { escapeHtml } from './web/src/escape.ts';"
        "const input = process.argv[1];"
        "process.stdout.write(escapeHtml(input));"
    )
    result = subprocess.run(
        ["node", "--experimental-strip-types", "--input-type=module", "-e", script, HOSTILE_NAME],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout
    for raw in ("<", ">", '"', "'", "`", "&"):
        assert raw not in out.replace("&amp;", "").replace("&lt;", "").replace("&gt;", "").replace("&quot;", "").replace("&#39;", "").replace("&#96;", ""), raw
    assert "&lt;/script&gt;" in out
    assert "&quot;quoted&quot;" in out
    assert "&#39;single&#39;" in out
