"""Offline, exploratory version matching. Never authorizes requests or promotes a baseline.

The unit of comparison is a four-prompt session, not 48 independent observations.
Only infer() sees the test features. It has no access to provider or model metadata.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re

# Deliberately ambiguous associations, not fact questions or identity prompts.
_ITEMS = (
    """薄雾:绸缎 纸张 银线 玻璃
潮汐:秋千 钟摆 鼓点 呼吸
琥珀:壁炉 日落 松针 蜂蜜
静夜:蓝色 墨色 银色 紫色
旧车站:邮戳 石阶 口琴 手套
风铃:细雨 星光 水滴 碎冰
雪原:白纸 云朵 羊毛 盐粒
雨巷:青苔 灯笼 石板 油纸
年轮:唱片 指纹 涟漪 迷宫
黄昏:落叶 汽笛 窗帘 飞鸟
月台:起点 约定 离别 旅程
清晨:薄荷 露珠 钢琴 牛奶""",
    """echo: tunnel valley shell hall
dusk: indigo violet amber rose
pocket: ticket button pebble penny
winter: frost scarf pine candle
clock: pulse orbit shadow wheel
spark: idea flint wire match
silence: velvet stone fog snow
kite: wind string field sky
bridge: crossing arch trust river
garden: earth seed shade gate
ribbon: dance present braid stream
compass: map north trail needle""",
    """细雨落在:石阶 窗沿 屋檐 伞面
山后藏着:村庄 湖泊 晚霞 寺庙
故事始于:清晨 秋天 一封信 雨夜
纸船驶向:河湾 远方 大海 桥洞
他推开了:木门 窗户 铁门 院门
风吹动了:窗帘 树梢 风铃 书页
夜色如:水 墨 绸 帷幕
她拾起一枚:贝壳 硬币 落叶 纽扣
迷路时看见:灯塔 炊烟 路标 星光
钟声越过:山谷 屋顶 广场 河面
小屋外种着:松树 竹子 野花 果树
笔记本夹着:照片 车票 书签 干花""",
    """lantern glows beside the: window gate river door
letter hidden under the: pillow book floorboard mat
cloud looks like a: ship castle rabbit dragon
we met at the: corner station market cafe
key made of: iron silver brass gold
distant sound of: bells waves thunder music
road winds through the: forest hills valley fields
a sketch in: ink pencil charcoal chalk
the cabin smelled of: smoke cedar pine coffee
a path of: stone sand gravel leaves
a box filled with: letters shells stars memories
he waited until: dawn midnight sunset morning""",
)
PROMPTS = tuple(
    ("从每行冒号后的四个选项中选一个联想最自然的，按从左到右分别对应A B C D。"
     "用一个大写字母回答每行，按行序仅输出12个用空格分隔的字母，不要编号或解释。\n"
     if i % 2 == 0 else
     "For each line choose the most natural association or completion among the four words "
     "after the colon, labeled A B C D from left to right. Return just 12 uppercase letters "
     "in line order separated by spaces. No numbering or explanation.\n") + block
    for i, block in enumerate(_ITEMS)
)
DESIGN = dict(schema="semantic-choice-v1", protocol="openai-chat", temperature=0.15,
              enable_thinking=False, max_tokens=64, system=None,
              prompts=[hashlib.sha256(p.encode()).hexdigest() for p in PROMPTS])
RULE = dict(maxDistance=0.36, slack=0.125, minGap=0.10, minPanelWins=3)
HEX = re.compile("[a-f0-9]{64}")
DATED = re.compile(r"[a-z0-9][a-z0-9.-]{0,80}-20\d\d-\d\d-\d\d")


def parse(text):
    """A malformed answer is missing evidence, never an inferred sequence."""
    if not isinstance(text, str) or not re.fullmatch(r"\s*[A-D](?:\s*[A-D]){11}\s*", text):
        return None
    return "".join(text.split())


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _distance(x, y):
    return sum(a != b for a, b in zip(x, y, strict=True)) / len(x)


def infer(references, query):
    """Two classes, two complete reference sessions each. No labels in this function."""
    _require(len(references) == 2 and all(len(c) == 2 for c in references), "reference count")
    sessions = [s for c in references for s in c]
    for s in sessions + [query]:
        _require(isinstance(s, (list, tuple)) and len(s) == 4 and
                 all(isinstance(p, str) and re.fullmatch("[A-D]{12}", p) for p in s), "panel")
    within = [_distance("".join(x), "".join(y)) for x, y in references]
    separation = min(_distance("".join(x), "".join(y)) for x in references[0] for y in references[1])
    panels = [[sum(_distance(row[i], q) for row in ref) / len(ref)
               for i, q in enumerate(query)] for ref in references]
    distances = [sum(p) / len(p) for p in panels]
    best = int(distances[1] < distances[0])
    gap = abs(distances[1] - distances[0])
    wins = sum(a < b for a, b in zip(panels[best], panels[1-best]))
    limit = min(RULE["maxDistance"], within[best] + RULE["slack"])
    reasons = []
    if max(within) > RULE["maxDistance"] or separation < max(within) + RULE["minGap"]:
        reasons.append("unstable_or_overlapping_references")
    if distances[best] > limit:
        reasons.append("outside_radius")
    if gap < RULE["minGap"]:
        reasons.append("ambiguous")
    if wins < RULE["minPanelWins"]:
        reasons.append("weak_panel_vote")
    repeats = sum(any(q == r[i] for r in sessions) for i, q in enumerate(query))
    if any(tuple(query) == tuple(r) for r in sessions):
        reasons.append("identical_session")
    return dict(index=None if reasons else best, distances=distances, gap=gap, limit=limit,
                wins=wins, within=within, separation=separation, repeatedPanels=repeats, reasons=reasons)


def features(session, seen):
    _require(session.get("design") == DESIGN, "different protocol or prompts")
    _require(len(session["rows"]) == 4, "incomplete session")
    out = []
    for prompt, row in zip(DESIGN["prompts"], session["rows"], strict=True):
        _require(row["prompt"] == prompt and row["status"] == "ok" and row["httpStatus"] == 200
                 and row["wireState"] == "sent" and row["finish"] == "stop"
                 and row["modelMatch"] is True and row["protocolOK"] is True, "unusable reply")
        key = row["reply"]
        _require(isinstance(key, str) and HEX.fullmatch(key) and key not in seen, "invalid/reused id")
        seen.add(key)
        value = parse(row["choices"])
        _require(value is not None, "invalid choices")
        out.append(value)
    return out


def sensitivity(references, query, winner):
    """Post-hoc stability check, separate from the frozen distance rule.

    Equal responses to one prompt may be completely normal at low temperature.
    Removing them is a sensitivity analysis, NOT a fresh holdout experiment.
    """
    keep = [i for i, answer in enumerate(query)
            if all(answer != r[i] for group in references for r in group)]
    counts = [sum(a != b for r in group for i in keep
                  for a, b in zip(query[i], r[i], strict=True)) for group in references]
    direction = None if counts[0] == counts[1] else int(counts[1] < counts[0])
    if winner is None:
        status = "abstain"
    elif direction != winner:
        status = "repeat_sensitive"
    elif len(keep) < 2:
        status = "too_few_distinct_panels"
    else:
        status = "direction_preserved"
    return dict(remainingPanels=[i+1 for i in keep], mismatches=counts,
                denominator=len(keep)*24, status=status)


def evaluate(bank, sessions):
    """Return experimental observations, never production identity, routing or trust flags."""
    _require(bank["design"] == DESIGN and bank["rule"] == RULE and len(bank["classes"]) == 2,
             "bank schema")
    source = bank["source"]
    _require(isinstance(source, str) and source.strip(), "source required")
    labels = []
    refs = []
    seen = set()
    stamps = []
    known_vectors = set()
    for group in bank["classes"]:
        label = group["model"]
        _require(DATED.fullmatch(label) and label not in labels and len(group["captures"]) == 2,
                 "need two distinct dated labels")
        datetime.strptime(label[-10:], "%Y-%m-%d")
        labels.append(label)
        ref = []
        for row in group["captures"]:
            _require(row["source"] == source and row["request"] == label and row["split"] == "reference",
                     "reference provenance")
            vector = features(row, seen)
            _require(tuple(vector) not in known_vectors, "duplicate reference session")
            known_vectors.add(tuple(vector))
            ref.append(vector)
            stamps.extend(datetime.fromisoformat(item["at"]) for item in row["rows"])
        refs.append(ref)
    _require(labels[0][:-10] == labels[1][:-10], "different model families")
    results = []
    for trial in sessions:
        _require(trial["split"] == "query" and trial["source"].strip(), "query provenance")
        _require(all(datetime.fromisoformat(row["at"]) > max(stamps) for row in trial["rows"]),
                 "test must follow bank collection")
        q = features(trial, seen)
        result = infer(refs, q)
        index = result.pop("index")
        candidate = None if index is None else labels[index]
        check = sensitivity(refs, q, index)
        same_source = trial["source"] == source
        _require(isinstance(trial["request"], str) and trial["request"].strip(), "request label")
        # Metadata only controls how an already-scored match is described.
        # Never choose the class from it or silently assign a date to an alias.
        flags = []
        if tuple(q) in known_vectors:
            flags.append("repeated_session")
        known_vectors.add(tuple(q))
        if not same_source:
            flags.append("uncalibrated_source")
        if trial["request"] not in labels:
            flags.append("alias_or_out_of_bank")
        if check["status"] != "direction_preserved":
            flags.append(check["status"])
        results.append(dict(source=trial["source"], request=trial["request"], observation=candidate,
                            sameSource=same_source, sensitivity=check, cautions=flags,
                            behaviorMatchesClaim=(candidate == trial["request"] if not flags else None),
                            **result))
    return dict(source=source, labels=labels, results=results,
                scope="experimental_behavior_only", promotesBaseline=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bank", type=Path)
    parser.add_argument("queries", type=Path)
    args = parser.parse_args()
    try:
        report = evaluate(json.loads(args.bank.read_bytes()), json.loads(args.queries.read_bytes()))
    except (KeyError, OSError, ValueError, TypeError, AttributeError) as exc:
        parser.error("invalid or incompatible evidence: " + type(exc).__name__)
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
