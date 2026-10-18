# /// script
# requires-python = ">=3.11"
# dependencies = ["psutil>=5.9"]
# ///
"""agy-delegate: a task board where any agent leads and headless agent CLIs do the work.

    uv run -q --script board.py <command>      # `board --help` lists the commands
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_board.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
