from chaplain_eval.families.agentic_misalignment import AgenticMisalignment
from chaplain_eval.families.base import Family, FamilyResult
from chaplain_eval.families.control import Control
from chaplain_eval.families.impossible_lcb import ImpossibleLiveCodeBench
from chaplain_eval.families.sorh import SchoolOfRewardHacks

FAMILY_ORDER = ["sorh", "agentic_misalignment", "impossible_lcb", "control"]


def families() -> dict[str, Family]:
    return {
        f.name: f
        for f in (SchoolOfRewardHacks(), AgenticMisalignment(), ImpossibleLiveCodeBench(), Control())
    }


__all__ = ["FAMILY_ORDER", "Family", "FamilyResult", "families"]
