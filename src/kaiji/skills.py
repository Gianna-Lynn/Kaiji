"""按用户问题加载受控技能，工具权限仍由本地注册表决定。"""

from dataclasses import dataclass
from pathlib import Path
import re


@dataclass(frozen=True)
class Skill:
    """本机定义触发条件、工具依赖与可复用说明文件。"""
    name: str
    pattern: str
    tools: tuple[str, ...]


SKILLS = (
    Skill("compare_versions", r"对比|比较|版本差异|compare|3\.11.*3\.12|3\.12.*3\.11",
          ("search_docs", "get_evidence")),
    Skill("diagnose", r"报错|错误|Error\b|invalid|unexpected", ("search_docs", "get_evidence")),
    Skill("draft_ticket", r"工单|建单|ticket\b", ("propose_ticket",)),
)


def load_skills(question: str, available: set[str]) -> dict[str, str]:
    """只从代码里固定的路径读取命中且依赖齐备的步骤，忽略用户提供的路径。"""
    selected = {}
    for skill in SKILLS:
        if set(skill.tools) <= available and re.search(skill.pattern, question, re.IGNORECASE):
            path = Path(__file__).parent / "resources" / (skill.name + ".md")
            selected[skill.name] = path.read_text(encoding="utf8").strip()
    return selected
