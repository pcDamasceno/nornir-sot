"""The bundled agent skill (library-skills.io) keeps a valid frontmatter."""

from pathlib import Path

import yaml

import nornir_sot

SKILLS = Path(nornir_sot.__file__).parent / ".agents" / "skills"


def test_skill_frontmatter_matches_its_directory():
    skill = SKILLS / "nornir-sot" / "SKILL.md"
    _, front, body = skill.read_text().split("---\n", 2)
    meta = yaml.safe_load(front)
    assert meta["name"] == skill.parent.name
    assert 0 < len(meta["description"]) <= 1024
    assert body.strip()
