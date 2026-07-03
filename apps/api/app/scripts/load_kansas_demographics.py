"""Backwards-compatible alias for ``load_state_demographics`` (Kansas default).

Prefer ``python -m app.scripts.load_state_demographics --state 20``. This shim
exists so older runbooks keep working.
"""

from __future__ import annotations

from app.scripts.load_state_demographics import main

if __name__ == "__main__":
    main()
