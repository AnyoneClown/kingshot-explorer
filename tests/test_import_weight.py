"""The web API loads only what it uses.

The site's container has 256 MB. The chat models' SDKs (anthropic, openai) and discord.py
add about 55 MB and most of a second of start-up, and the API uses none of them; they came
in through package ``__init__`` files that imported every module of the package.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_the_web_api_does_not_load_the_chat_sdks_or_discord():
    code = (
        "import sys, api.app; "
        "print(' '.join(m for m in ('anthropic', 'openai', 'discord') if m in sys.modules))"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()

    assert loaded == ""
