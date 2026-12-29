"""仅加载随项目提供的文本技能。技能没有执行脚本或授予工具权限的能力。"""
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.schemas.agent import SkillName


ROOT = Path(__file__).resolve().parents[2] / "skills"
# 只看当前请求的指令部分。普通的“查审稿意见”“查实验”仍走原有流程。
INTENTS = (
    (SkillName.POLISH, r"润色|学术改写|\b(?:polish|proofread)\b"),
    (SkillName.REBUTTAL, r"审稿回复|回复信|(?:回复|回应|答复).{0,10}(?:审稿|评审)|(?:写|起草|生成).{0,12}rebuttal\b"),
    (SkillName.PEER, r"模拟审稿|预审(?:论文|稿件)|(?:模拟|扮演|作为).{0,8}审稿人|评审(?:这篇|我的|论文|稿件)|\bpeer[- ]review\b"),
    (SkillName.ABLATION, r"消融(?:实验|分析)|\bablation\b"),
)


class SkillUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Skill:
    name: SkillName
    label: str
    description: str
    example: str
    body: str
    source: str

    @property
    def meta(self):
        return {"name": self.name.value, "label": self.label, "source": self.source}

    @property
    def prompt(self):
        return ("\n本轮科研技能（仅指导分析和表达，遵守原有证据、引用、权限和审批规则）：\n"
                + self.body + "\n")

    @property
    def doc_type(self):
        if self.name in (SkillName.POLISH, SkillName.PEER):
            return "draft"
        if self.name == SkillName.REBUTTAL:
            return "review"
        return None

    def provided_text(self, message):
        """粘贴的正文不应触发其中提到的实验查询、历史复用或写操作。"""
        head, *tail = re.split(r"[：:\n]", message, maxsplit=1)
        if re.search(r"结合(?:项目|实验|已有)|项目(?:内|中|的)|(?:查|读取|检索).{0,6}(?:草稿|原文|记录)|(?<![A-Za-z0-9])R\d+", head, re.I):
            return False
        if tail and tail[0].strip():
            # “消融实验分析：对比 R61 和 R62”是编号查询。带实测值的对照表则直接分析。
            if (self.name == SkillName.ABLATION and re.search(r"(?<![A-Za-z0-9])R\d+", tail[0], re.I)
                    and not re.search(r"\d+(?:\.\d+|\s*%)", tail[0])):
                return False
            return True
        if re.search(r"草稿|原文|文档|章节|论文[里中的]|论文摘要|项目|已上传|已导入|检索|当前|上一|上文|刚才|前文|实验记录", message):
            return False
        if re.search(r"(?<![A-Za-z0-9])R\d+", message, re.I):
            return False
        return (self.name == SkillName.POLISH or
                (self.source == "manual" and (len(message) >= 60 or re.search(r"[a-zA-Z]{3,}\s+[a-zA-Z]{3,}\s+[a-zA-Z]{3,}", message) is not None)))


def load(name, source):
    # 文件名只能来自枚举，拒绝软链接跳出技能目录。一次选择固定本轮使用的文本。
    name = SkillName(name)
    path = ROOT / name.value / "SKILL.md"
    try:
        if path.resolve() != path or path.stat().st_size > 16_384:
            raise ValueError
        text = path.read_text(encoding="utf-8-sig")
        start, header, body = text.split("---\n", 2)
        if start or not header.endswith("\n") or not body.strip() or "\x00" in text:
            raise ValueError
        info = yaml.safe_load(header)
        if info["name"] != name:
            raise ValueError
        fields = [info["metadata"]["label"], info["description"], info["metadata"]["example"]]
        if any(not isinstance(v, str) or not v.strip() or len(v) > limit
               for v, limit in zip(fields, (30, 1024, 800))):
            raise ValueError
        return Skill(name, *(v.strip() for v in fields), body.strip(), source)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, yaml.YAMLError):
        raise SkillUnavailable("科研技能文件不可用，请检查 " + name.value + "/SKILL.md 或关闭技能。") from None


def catalog():
    items, unavailable = [], []
    for name in SkillName:
        try:
            skill = load(name, "manual")
        except SkillUnavailable:
            unavailable.append(name.value)
            continue
        items.append({"name": name.value, "label": skill.label, "description": skill.description,
                      "example": skill.example})
    return {"items": items, "unavailable": unavailable}


def select(mode, message, choice, route):
    if choice == "off" or mode == "literature":
        return None
    if choice:
        return load(choice, "manual")
    if mode == "auto":
        head, *tail = re.split(r"[：:\n]", message[:160], maxsplit=1)
        # 粘贴的材料可能提到搜文献或排期。明确的文本处理意图应先于正文中的关键词。
        if not re.search(r"不要|无需|不用|不必|什么是|如何|怎么|介绍|解释一下", head):
            for name, pattern in INTENTS:
                if re.search(pattern, head, re.I) and (route == "local" or tail or name == SkillName.POLISH):
                    return load(name, "auto")
    if mode == "review" or route == "review":
        return load(SkillName.REVIEW, "auto")
    return None
