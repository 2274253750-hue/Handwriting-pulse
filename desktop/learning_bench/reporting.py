"""为评分卡生成结构化输出约束，并将核验后的结果呈现给学生。"""

import html
import json
import re

if __package__:
    from .judging import CONCLUSIONS, FEELINGS, HELP, validate_case
else:  # Standalone Bench distribution
    from judging import CONCLUSIONS, FEELINGS, HELP, validate_case


BLOCKS = (
    ("知识掌握", {"K1": "概念、关系与适用条件", "K2": "规则与操作", "K3": "结果与题意"}),
    ("分析问题、解决问题与方法形成", {"M1": "分析与表征", "M2": "选择并说明策略",
                              "M3": "检验与修正", "M4": "抽象、迁移与方法边界"}),
    ("面对困难时的调节", {"R1": "觉察困难与确定需要", "R2": "选择并实施应对行动",
                      "R3": "评估应对效果与调整"}),
)
SCORES = {2: "达到完整判据", 1: "达到部分判据", 0: "作答与判据冲突",
          "U": "证据不足", "X": "本题没有展示机会"}
SUPPORT = {"I": "独立完成", "G": "一般提醒", "H": "关键方法提示",
           "F": "提供完整解法或答案", "?": "帮助情况未知"}


def _object(properties):
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def _array(items):
    return {"type": "array", "items": items}


def _options(values):
    return {"type": "string", "enum": list(values)}


def report_schema(case):
    """严格 JSON Schema；全无证据时索引和引用数组都只能为空。"""
    validate_case(case)
    text = {"type": "string"}
    attempts = _options(row["编号"] for row in case["作答"])
    metric = _options(case["指标"])
    evidence_ids = [item["编号"] for row in case["作答"] for item in row["证据"]]
    if evidence_ids:
        excerpts = _object({ref: text for ref in evidence_ids})
        index = {"anyOf": [excerpts, _object({})]}
        refs = _array(_options(evidence_ids))
    else:
        index = _object({})
        refs = {**_array(text), "maxItems": 0}

    score = {"anyOf": [{"type": "integer", "enum": [0, 1, 2]}, _options(["U", "X"])]}
    single = _object({"作答": attempts, "指标": metric, "判定": score,
                      "帮助": _options(sorted(HELP)), "证据": refs, "理由": text})
    progress = _object({"指标": metric, "结论": _options(sorted(CONCLUSIONS)),
                        "比较作答": _array(attempts), "证据": refs, "理由": text, "后续验证": text})
    feeling = _object({"范围": text, "结论": _options(sorted(FEELINGS)), "证据": refs})
    return _object({"学生": _options([case["学生"]]), "证据索引": index, "当次": _array(single),
                    "跨次": _array(progress), "感受自述": _array(feeling), "复核": _array(text)})


def _md(value):
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False)
    text = " ".join(str(value).splitlines())
    # Escape user text before inserting it into a heading, list item or table cell.
    safe = html.escape(text, quote=False)
    return re.sub(r"([\\`*_{}\[\]()#+\-!|~])", r"\\\1", safe)


def _table(lines, headings, rows):
    lines.extend(["| " + " | ".join(headings) + " |",
                  "| " + " | ".join("---" for _ in headings) + " |"])
    for row in rows:
        lines.append("| " + " | ".join(_md(cell) for cell in row) + " |")
    lines.append("")


def _ids(values):
    return "、".join(values) or "无"


def render_markdown(report, run_info, alignment=None):
    """从已校验的报告生成 Markdown；校准统计仅来自传入的人工金标比对。"""
    lines = [f"# {_md(report['学生'])}的学习进步报告", ""]
    for title, names in BLOCKS:
        lines.extend([f"## {title}", ""])
        single = [row for row in report["当次"] if row["指标"] in names]
        progress = [row for row in report["跨次"] if row["指标"] in names]
        if not single and not progress:
            lines.extend(["本次未评这一板块。", ""])
            continue
        if single:
            lines.extend(["### 每次作答", ""])
            _table(lines, ["作答", "指标", "判定", "帮助条件", "依据", "证据编号"], (
                (row["作答"], names[row["指标"]], f'{row["判定"]} · {SCORES[row["判定"]]}',
                 SUPPORT[row["帮助"]], row["理由"], _ids(row["证据"])) for row in single))
        if progress:
            lines.extend(["### 跨次表现", ""])
            _table(lines, ["指标", "比较作答", "结论", "依据", "后续验证", "证据编号"], (
                (names[row["指标"]], _ids(row["比较作答"]), row["结论"], row["理由"],
                 row["后续验证"], _ids(row["证据"])) for row in progress))

    lines.extend(["## 感受自述", ""])
    if report["感受自述"]:
        _table(lines, ["范围", "学生自述", "证据编号"],
               ((r["范围"], r["结论"], _ids(r["证据"])) for r in report["感受自述"]))
    else:
        lines.extend(["本次没有感受自述。", ""])
    lines.extend(["## 证据索引", ""])
    if report["证据索引"]:
        _table(lines, ["编号", "原文摘录或位置"], report["证据索引"].items())
    else:
        lines.extend(["本次没有可列出的证据。", ""])
    lines.extend(["## 待复核", ""])
    lines.extend([f"- {_md(item)}" for item in report["复核"]] or ["无。"])
    if alignment is not None:
        lines.extend(["", "## 评分校准", "",
                      f"与预设参考判定一致的字段为 {_md(alignment['matched'])} / {_md(alignment['total'])} 项。", ""])
        mismatches = [item for item in alignment["checks"] if not item["match"]]
        if mismatches:
            _table(lines, ["范围", "作答", "指标", "字段", "预设参考", "模型判断"], (
                (r["section"], r.get("attempt", "—"), r["metric"], r["field"],
                 r["expected"], r["actual"] if r["actual"] is not None else "缺失") for r in mismatches))
    if run_info:
        lines.extend(["", "## 本次评判信息", ""])
        _table(lines, ["项目", "记录"], run_info.items())
    return "\n".join(lines).rstrip() + "\n"
