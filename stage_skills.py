"""Versioned, personal Markdown overrides for the panel's eight built-in skills."""
from pathlib import Path

from snapshots import STAGES, require

ROOT = Path(__file__).with_name("stage_skills")
CHECKS = ("detected", "review", "merge", "deploy", "validated")
SCHEMA = """
CREATE TABLE IF NOT EXISTS stage_skills(
    stage TEXT PRIMARY KEY, version INTEGER NOT NULL, body TEXT
);
"""


def read(db, stage):
    require(stage in STAGES)
    row = db.execute("SELECT version,body FROM stage_skills WHERE stage=?", (stage,)).fetchone()
    version, body = row or (0, None)
    custom = body is not None
    if not custom:
        source = (ROOT / ("case-" + stage) / "SKILL.md").read_text(encoding="utf-8")
        body = source.split("\n---\n", 1)[1].strip()
    return dict(stage=stage, body=body, version=version, custom=custom, check=stage in CHECKS)
