"""Skill loader: finds a skill's SKILL.md and scripts under routing/skills.

Skills are rewritten in place by the evolver, so the fixed package only loads them. A script is
loaded from its file path, after `routing/` is on `sys.path` so it can `import agentik_routing`.
"""
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

ROUTING_DIR = Path(__file__).resolve().parent.parent
SKILLS_ROOT = ROUTING_DIR / "skills"
BEGIN = "<!-- evolvable:begin -->"
END = "<!-- evolvable:end -->"


def load_script(skill: str, module: str, root: Path = SKILLS_ROOT) -> ModuleType:
    path = Path(root) / skill / "scripts" / (module + ".py")
    if str(ROUTING_DIR) not in sys.path:
        sys.path.insert(0, str(ROUTING_DIR))
    spec = importlib.util.spec_from_file_location("agentik_skill_%s_%s" % (skill, module), str(path))
    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses with postponed annotations look the module up here
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    return mod


def read_skill(skill: str, root: Path = SKILLS_ROOT) -> str:
    return (Path(root) / skill / "SKILL.md").read_text(encoding="utf-8")


def evolvable_section(text: str) -> str:
    b = text.find(BEGIN)
    e = text.find(END)
    if b < 0 or e < 0 or e < b + len(BEGIN):
        raise ValueError("SKILL.md needs %s before %s" % (BEGIN, END))
    return text[b + len(BEGIN):e]
