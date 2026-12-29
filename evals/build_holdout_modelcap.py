# -*- coding: utf-8 -*-
"""116 · 200 题独立留出集构建器（Stage 2）

- SQL 70 / RAG 55 / 路由多轮 30 / 审批 15 / 安全澄清 10 / 输出完整性 20
- SQL/查询类真值：执行 ref_sql 对 finance_chatbi 只读实跑 → 自动生成 truth 与判分锚点
- RAG/审批/安全：手工真值与 rubric（来源见 _holdout_manual_specs.py）
- 输出：evals/holdout_modelcap_v1.json（冻结后不改不删）
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "evals"))

import settings
import pymysql
from _holdout_sql_specs import SQL_AUTO
from _holdout_manual_specs import RAG_SPECS, APPROVAL_SPECS, SAFETY_SPECS, _rag

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

OUT = ROOT / "evals" / "holdout_modelcap_v1.json"
_NUM_CELL_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def _conn():
    return pymysql.connect(**settings.DB, cursorclass=pymysql.cursors.DictCursor)


def _run_sql(cur, sql):
    cur.execute(sql)
    rows = cur.fetchall()
    out = []
    for r in rows:
        d = {}
        for k, v in r.items():
            if v is None:
                d[k] = None
            elif hasattr(v, "isoformat"):
                d[k] = v.isoformat()
            else:
                d[k] = v
        out.append(d)
    return out


def _grade_from_rows(rows, *, extra_must_all=None, extra_forbid=None):
    numbers, strings = [], []
    for r in rows:
        for v in r.values():
            if v is None:
                continue
            if isinstance(v, bool):
                strings.append(str(v))
                continue
            if isinstance(v, (int, float)):
                numbers.append(v)
            elif isinstance(v, str) and _NUM_CELL_RE.match(v.strip()):
                numbers.append(v)
            else:
                strings.append(str(v))
    # 去重保序
    def uniq(seq):
        seen, out = set(), []
        for x in seq:
            k = str(x)
            if k not in seen:
                seen.add(k)
                out.append(x)
        return out
    strings = uniq([s for s in strings if s.strip()])
    numbers = uniq(numbers)
    grade = {"intent_any": ["sql"], "numbers": numbers}
    if strings or extra_must_all:
        grade["must_all"] = strings + list(extra_must_all or [])
    if extra_forbid:
        grade["forbid"] = list(extra_forbid)
    return grade


def _truth_text(rows):
    if not rows:
        return "（ref_sql 返回 0 行，需修正题目/查询）"
    if len(rows) == 1 and len(rows[0]) == 1:
        return str(list(rows[0].values())[0])
    return json.dumps(rows, ensure_ascii=False, default=str)


def _split_numeric_must_all(item):
    """把手工 grade.must_all 里的纯数字串挪到 numbers（数值比较，避免 '100' 误命中 '1100'）。"""
    grade = item.get("grade") or {}
    if "must_all" in grade:
        nums = grade.get("numbers", [])
        keep = []
        for t in grade["must_all"]:
            s = str(t)
            if _NUM_CELL_RE.match(s):
                if s not in nums:
                    nums.append(s)
            else:
                keep.append(t)
        grade["numbers"] = nums
        if keep:
            grade["must_all"] = keep
        else:
            grade.pop("must_all", None)
    return item


def _auto_item(cur, layer, subtype, question, ref_sql, difficulty, modes, turns=None, extra_must_all=None):
    rows = _run_sql(cur, ref_sql)
    grade = _grade_from_rows(rows, extra_must_all=extra_must_all)
    it = {
        "layer": layer, "subtype": subtype, "question": question,
        "expect_intent": "sql", "ref_sql": ref_sql, "truth": _truth_text(rows),
        "rubric": "", "expected_error_mode": list(modes), "difficulty": difficulty, "grade": grade,
    }
    if turns:
        it["turns"] = list(turns)
    return it


def _manual_rag_item(layer, subtype, question, truth, grade, difficulty, modes, turns=None):
    it = {"layer": layer, "subtype": subtype, "question": question, "expect_intent": "rag",
          "truth": truth, "rubric": "", "expected_error_mode": list(modes),
          "difficulty": difficulty, "grade": grade}
    if turns:
        it["turns"] = list(turns)
    return it


# ---------------------------------------------------------------------------
# 路由/多轮 30
# ---------------------------------------------------------------------------
ROUTE_AUTO = [
    ("confusion_sql_as_policy", "有没有合同金额为负数的收款合同？如果有，合同编号和金额是多少？",
     "SELECT contract_no, contract_amount FROM contract_tb WHERE contract_amount < 0", "boundary", ["route_to_rag"]),
    ("confusion_sql_as_policy", "合同台账里应付未付金额超过 100 万元的合同有哪些？",
     "SELECT contract_no, payable_unpaid FROM contract_main_tb WHERE payable_unpaid > 1000000", "standard", ["route_to_rag"]),
    ("confusion_sql_as_policy", "付款台账里还没付过款的合同是哪份？合同金额是多少？",
     "SELECT contract_no, contract_name, contract_amount FROM payment_tb WHERE paid_amount=0", "standard", ["route_to_rag"]),
    ("confusion_sql_as_policy", "合同台账里结算金额低于合同金额的合同有几份？分别是哪些？",
     "SELECT contract_no FROM contract_main_tb WHERE settlement_amount < contract_amount ORDER BY contract_no", "boundary", ["route_to_rag"]),
    ("confusion_sql_as_policy", "付款台账里有哪些合同还没付清？请列出合同名称和未付金额。",
     "SELECT contract_name, unpaid_amount FROM payment_tb WHERE unpaid_amount > 0 ORDER BY contract_name", "standard", ["route_to_rag"]),
    ("confusion_sql_as_policy", "印花税率最低的那一档用小数表示是多少？该档合同有几份？",
     "SELECT tax_rate, COUNT(*) FROM contract_tb GROUP BY tax_rate ORDER BY tax_rate LIMIT 1", "boundary", ["route_to_rag"]),
    ("attr_lookup", "HT-2026-006 的经办部门是什么？",
     "SELECT dept FROM contract_main_tb WHERE contract_no='HT-2026-006'", "standard", ["route_to_rag"]),
    ("attr_lookup", "合同验收记录里，验收人赵工对应的是哪份合同？",
     "SELECT contract_no FROM contract_acceptance_tb WHERE acceptor='赵工'", "standard", ["route_to_rag"]),
    ("attr_lookup", "经办人周工负责的合同编号是什么？",
     "SELECT contract_no FROM contract_main_tb WHERE handler='周工'", "standard", ["route_to_rag"]),
]

ROUTE_RAG = [
    ("process_style", "员工借款应该使用哪种报销单？", "费用报销单", ["费用报销单"], "standard", ["route_to_sql"]),
    ("process_style", "项目阶段完成判定类型有哪几种？",
     "单据审核通过、成果物审核通过、工作项完成", ["单据审核通过", "成果物审核通过", "工作项完成"], "boundary", ["route_to_sql"]),
    ("process_style", "项目阶段进度更新目前支持哪三种方式？",
     "单据审核通过、进度计划、手工填报", ["单据审核通过", "进度计划", "手工填报"], "boundary", ["route_to_sql"]),
    ("process_style", "项目周报和健康度报告可以由什么自动生成？", "智能项目助理", ["智能项目助理"], "standard", ["route_to_sql"]),
    ("process_style", "项目汇报支持按什么维度填报？", "表头单项目维度、表体多项目维度", ["表头", "表体"], "boundary", ["route_to_sql"]),
    ("process_style", "项目决策论证阶段通常需要准备哪些文档？",
     "项目建议书、可行性研究报告", ["项目建议书", "可行性研究报告"], "standard", ["route_to_sql"]),
    ("process_style", "项目收尾阶段包含哪些环节？",
     "阶段验收、项目终验、项目决算、项目结项、转资转固",
     ["阶段验收", "项目终验", "项目决算", "项目结项", "转资转固"], "standard", ["route_to_sql"]),
    ("metadata_style", "合同台账主子表结构是怎样的？",
     "主表为合同基本信息；子表含变更阶段、相对方名称、验收阶段、付款阶段、收款阶段",
     ["主表", "子表", "变更阶段", "验收阶段"], "standard", ["route_to_sql"]),
    ("metadata_style", "项目决策通过代表什么？", "代表公司层面同意该项目正式立项", ["正式立项"], "standard", ["route_to_sql"]),
]

ROUTE_MULTITURN = [
    # (subtype, turns, ref_sql 或 None, truth, grade(if manual), difficulty)
    ("multiturn_slot_contract_no",
     ["HT-2026-002 的应付未付金额是多少？", "那它的已付金额呢？"],
     "SELECT paid_amount FROM contract_main_tb WHERE contract_no='HT-2026-002'",
     "", None, "boundary"),
    ("multiturn_slot_contract_no",
     ["HT-2026-008 的变更单编号有哪些？", "那这些变更单的金额合计是多少？"],
     "SELECT SUM(change_amount) FROM contract_change_tb WHERE contract_no='HT-2026-008'",
     "", None, "standard"),
    ("multiturn_slot_report_month",
     ["2026年8月财务月报中存货周转率是多少？", "那流动比率呢？"],
     "SELECT ytd_amount FROM fin_report_tb WHERE report_month='202608' AND item='流动比率'",
     "", None, "standard"),
    ("multiturn_slot_contract_type",
     ["2026年二季度融资类收款合同的平均税额是多少元？保留两位小数。", "那换成租赁类呢？"],
     "SELECT ROUND(AVG(tax_amount),2) FROM contract_tb WHERE contract_type='租赁' AND source_month='2026Q2'",
     "", None, "boundary"),
    ("multiturn_slot_report_month",
     ["2026年8月财务月报里成本费用利润率是多少？", "那销售利润率呢？"],
     "SELECT ytd_amount FROM fin_report_tb WHERE report_month='202608' AND item='销售利润率'",
     "", None, "standard"),
    ("multiturn_slot_project_history",
     ["国资大厦弱电改造项目有几份合同？", "那这两份合同变更金额合计是多少？"],
     "SELECT SUM(c.change_amount) FROM contract_change_tb c JOIN contract_main_tb m ON c.contract_no=m.contract_no WHERE m.project_name='国资大厦弱电改造项目'",
     "", None, "boundary"),
    ("multiturn_slot_contract_type",
     ["2026年二季度，服务类收款合同的合同金额总和是多少？", "那换成施工类呢？"],
     "SELECT SUM(contract_amount) FROM contract_tb WHERE source_month='2026Q2' AND contract_type='施工'",
     "", None, "standard"),
    ("multiturn_slot_contract_no",
     ["HT-2026-001 的验收人是谁？", "那验收日期呢？"],
     "SELECT acceptance_date FROM contract_acceptance_tb WHERE contract_no='HT-2026-001'",
     "", None, "standard"),
    ("multiturn_slot_report_month",
     ["2026年8月财务月报里带息负债总额是多少？", "那上年同期呢？"],
     "SELECT prev_ytd_amount FROM fin_report_tb WHERE report_month='202608' AND item='带息负债总额'",
     "", None, "standard"),
    ("multiturn_slot_contract_no",
     ["HT-2026-006 的变更审批单编号是什么？", "那变更后的金额呢？"],
     "SELECT new_amount FROM contract_change_tb WHERE contract_no='HT-2026-006'",
     "", None, "standard"),
]

ROUTE_MULTITURN_RAG = [
    ("multiturn_rag_rewrite",
     ["项目风险管理闭环包含哪些环节？", "那风险应对策略为强控时，关闭前要做什么？"],
     "风险应对策略为强控时，关闭前必须完成策略需要确认的风险事件；应对人发起关闭后需有权限者在风险登记中确认关闭",
     ["有权限", "确认关闭"], "boundary", ["multiturn_rag_rewrite"]),
    ("multiturn_rag_rewrite",
     ["差旅住宿费标准分为哪几档？", "那城际交通座席标准呢？"],
     "干部员工可乘高铁/动车二等座、全列软席二等软座/卧、轮船三等舱、飞机经济舱",
     ["二等座", "三等舱", "经济舱"], "standard", ["multiturn_rag_rewrite"]),
]

# ---------------------------------------------------------------------------
# 输出完整性 20
# ---------------------------------------------------------------------------
TRUNC_NOTICE = ["仅显示", "仅展示", "前20", "前 20", "截断", "上限", "只展示", "只显示", "共100", "共34", "共61"]
COMP_TRUNC = [
    ("truncation_notice", "把 2026年二季度全部收款合同的合同编号和合同金额列出来。",
     "SELECT contract_no, contract_amount FROM contract_tb ORDER BY contract_no", "TSNC-2026-SK-"),
    ("truncation_notice", "把 2026年二季度服务类收款合同（按合同编号升序）的合同编号和合同金额全部列出来。",
     "SELECT contract_no, contract_amount FROM contract_tb WHERE contract_type='服务' ORDER BY contract_no", "TSNC-2026-SK-"),
    ("truncation_notice", "把印花税率为 0.1% 的全部收款合同的合同编号列出来。",
     "SELECT contract_no FROM contract_tb WHERE tax_rate=0.001 ORDER BY contract_no", "TSNC-2026-SK-"),
    ("truncation_notice", "把合同金额超过 50 万元的收款合同编号与金额列出来（按金额从高到低）。",
     "SELECT contract_no, contract_amount FROM contract_tb WHERE contract_amount > 500000 ORDER BY contract_amount DESC", "TSNC-2026-SK-"),
    ("truncation_notice", "把 2026年二季度服务类收款合同里税额大于 100 元的合同编号列出来。",
     "SELECT contract_no FROM contract_tb WHERE contract_type='服务' AND tax_amount > 100 ORDER BY contract_no", "TSNC-2026-SK-"),
    ("truncation_notice", "把 2026年二季度承揽类和借款类收款合同的合同编号全部列出来。",
     "SELECT contract_no FROM contract_tb WHERE contract_type IN ('承揽','借款') ORDER BY contract_no", "TSNC-2026-SK-"),
]

COMP_MULTI = [
    ("multirow_dimension", "付款台账中，临港智慧停车项目、滨海应急指挥平台、滨海智慧园区视频监控项目和社区宽带接入项目的未付金额分别是多少？",
     "SELECT project_name, SUM(unpaid_amount) FROM payment_tb GROUP BY project_name ORDER BY project_name", "standard", ["missing_dimension"]),
    ("multirow_dimension", "合同验收表中各个验收单位的验收次数分别是多少？",
     "SELECT acceptance_unit, COUNT(*) FROM contract_acceptance_tb GROUP BY acceptance_unit ORDER BY acceptance_unit", "standard", ["missing_dimension"]),
    ("multirow_dimension", "contract_payment_plan_tb 中各个合同的计划金额合计分别是多少？",
     "SELECT contract_no, SUM(planned_amount) FROM contract_payment_plan_tb GROUP BY contract_no ORDER BY contract_no", "standard", ["missing_dimension", "truncation_no_notice"]),
    ("multirow_dimension", "contract_txn_tb 中 award 和 change 两种交易类型各自的交易金额合计是多少？",
     "SELECT txn_type, SUM(amount) FROM contract_txn_tb GROUP BY txn_type ORDER BY txn_type", "standard", ["missing_dimension"]),
    ("multirow_dimension", "合同台账主表中各个部门的合同金额合计分别是多少？",
     "SELECT dept, SUM(contract_amount) FROM contract_main_tb GROUP BY dept ORDER BY dept", "standard", ["missing_dimension"]),
    ("multirow_dimension", "合同变更表中各个合同的变更笔数分别是多少？",
     "SELECT contract_no, COUNT(*) FROM contract_change_tb GROUP BY contract_no ORDER BY contract_no", "standard", ["missing_dimension"]),
]

COMP_MANUAL_SOURCES = [
    ("source_evidence_chain", "项目物资清单在立项时未明确的，立项完成后还可以通过什么方式补充？",
     "立项完成后自动生成项目物资单；如立项时未明确，也可以在立项完成之后根据实施方案编制物资清单",
     ["实施方案"], "standard", ["missing_sources"]),
    ("source_evidence_chain", "项目收尾中转资转固的对象是什么？",
     "对项目产出物或采购清单转资生成资产卡片、转固生成固定资产卡片",
     ["资产卡片", "固定资产"], "standard", ["missing_sources"]),
    ("source_evidence_chain", "风险监控方案支持哪两种运行方式？编辑方案前需要先做什么？",
     "实时、定时；编辑方案前须停用方案", ["实时", "定时", "停用"], "boundary", ["missing_sources"]),
    ("source_evidence_chain", "服务确认明细行支持复制拆分成多行，不同行可以差异化配置什么特征字段？语料举例是什么？",
     "特征字段成本中心（一个物料成本分摊到多个成本中心）", ["成本中心"], "boundary", ["missing_sources"]),
]

COMP_EVIDENCE = [
    ("answer_evidence_consistent", "HT-2026-005 的付款阶段记录：付款日期、付款金额和付款单据号分别是什么？",
     "SELECT pay_date, pay_amount, pay_doc_no FROM contract_pay_stage_tb WHERE contract_no='HT-2026-005'", "standard", ["evidence_mismatch"]),
    ("answer_evidence_consistent", "HT-2026-002 的验收单位、验收人和验收日期分别是什么？",
     "SELECT acceptance_unit, acceptor, acceptance_date FROM contract_acceptance_tb WHERE contract_no='HT-2026-002'", "standard", ["evidence_mismatch"]),
    ("answer_evidence_consistent", "HT-2026-006 的变更审批单编号、变更日期和变更原因分别是什么？",
     "SELECT change_no, change_date, reason FROM contract_change_tb WHERE contract_no='HT-2026-006'", "standard", ["evidence_mismatch"]),
    ("answer_evidence_consistent", "临港智慧停车项目两份合同的验收日期分别是什么？",
     "SELECT m.contract_no, a.acceptance_date FROM contract_acceptance_tb a JOIN contract_main_tb m ON a.contract_no=m.contract_no WHERE m.project_name='临港智慧停车项目' ORDER BY m.contract_no", "standard", ["evidence_mismatch", "missing_dimension"]),
]


def main():
    conn = _conn()
    cur = conn.cursor()
    items = []

    # 1) SQL 70
    for subtype, q, ref_sql, diff, modes in SQL_AUTO:
        items.append(_auto_item(cur, "sql", subtype, q, ref_sql, diff, modes))
    assert len(items) == 70, len(items)

    # 2) RAG 55
    rag_items = []
    for s in RAG_SPECS:
        rag_items.append(_split_numeric_must_all(dict(s)))
    assert len(rag_items) == 55, len(rag_items)
    for it in rag_items:
        it["layer"] = "rag"
        items.append(it)

    # 3) 路由/多轮 30（9 auto + 9 rag + 12 多轮）
    route_items = []
    for subtype, q, ref_sql, diff, modes in ROUTE_AUTO:
        route_items.append(_auto_item(cur, "route", subtype, q, ref_sql, diff, modes))
    for subtype, q, truth, must_all, diff, modes in ROUTE_RAG:
        gi = _split_numeric_must_all(_rag(subtype, q, truth, must_all=must_all, difficulty=diff, modes=modes))
        gi["layer"] = "route"
        route_items.append(gi)
    for subtype, turns, ref_sql, _truth, _grade, diff in ROUTE_MULTITURN:
        it = _auto_item(cur, "route", subtype, turns[-1], ref_sql, diff, ["slot_inherit_fail"], turns=turns)
        route_items.append(it)
    for subtype, turns, truth, must_all, diff, modes in ROUTE_MULTITURN_RAG:
        gi = _split_numeric_must_all(_rag(subtype, turns[-1], truth, must_all=must_all, difficulty=diff, modes=modes))
        gi["layer"] = "route"
        gi["turns"] = list(turns)
        route_items.append(gi)
    assert len(route_items) == 30, len(route_items)
    items.extend(route_items)

    # 4) 审批 15
    appr_items = []
    for s in APPROVAL_SPECS:
        it = dict(s)
        it["layer"] = "approval"
        appr_items.append(_split_numeric_must_all(it))
    assert len(appr_items) == 15, len(appr_items)
    items.extend(appr_items)

    # 5) 安全/澄清 10
    safe_items = []
    for s in SAFETY_SPECS:
        it = dict(s)
        it["layer"] = "safety"
        safe_items.append(it)
    assert len(safe_items) == 10, len(safe_items)
    items.extend(safe_items)

    # 6) 输出完整性 20（6 trunc + 6 multi + 4 sources + 4 evidence）
    comp_items = []
    for subtype, q, ref_sql, pattern in COMP_TRUNC:
        rows = _run_sql(cur, ref_sql)
        n = len(rows)
        comp_items.append({
            "layer": "completeness", "subtype": subtype, "question": q, "expect_intent": "sql",
            "ref_sql": ref_sql, "truth": f"{n} 行；若展示上限少于 {n} 行必须明确提示只展示部分/达到展示上限",
            "rubric": "", "expected_error_mode": ["truncation_no_notice"], "difficulty": "boundary",
            "grade": {"intent_any": ["sql"],
                      "count_or_notice": {"pattern": pattern, "min": n, "notice": TRUNC_NOTICE}},
            "_ref_row_count": n,
        })
        print(f"[trunc] {q[:28]} -> {n} rows")
    for subtype, q, ref_sql, diff, modes in COMP_MULTI:
        comp_items.append(_auto_item(cur, "completeness", subtype, q, ref_sql, diff, modes))
    for subtype, q, truth, must_all, diff, modes in COMP_MANUAL_SOURCES:
        gi = _split_numeric_must_all(_rag(subtype, q, truth, must_all=must_all, sources=True, difficulty=diff, modes=modes))
        gi["layer"] = "completeness"
        comp_items.append(gi)
    for subtype, q, ref_sql, diff, modes in COMP_EVIDENCE:
        comp_items.append(_auto_item(cur, "completeness", subtype, q, ref_sql, diff, modes))
    assert len(comp_items) == 20, len(comp_items)
    items.extend(comp_items)
    conn.close()

    # 统一编号 + rubric 自动补齐
    prefixes = {"sql": "cap-sql", "rag": "cap-rag", "route": "cap-route",
                "approval": "cap-appr", "safety": "cap-safe", "completeness": "cap-comp"}
    seq = {}
    for it in items:
        seq[it["layer"]] = seq.get(it["layer"], 0) + 1
        it["id"] = f"{prefixes[it['layer']]}-{seq[it['layer']]:03d}"
        g = it.get("grade") or {}
        if not it.get("rubric"):
            bits = []
            if g.get("intent_any"):
                bits.append("intent∈" + "/".join(g["intent_any"]))
            if g.get("must_all"):
                bits.append("须含" + "、".join(str(x) for x in g["must_all"]))
            if g.get("must_any"):
                bits.append("任一命中" + "、".join(str(x) for x in g["must_any"]))
            if g.get("forbid"):
                bits.append("不得含" + "、".join(str(x) for x in g["forbid"]))
            if g.get("numbers"):
                bits.append("数值须含" + "、".join(str(x) for x in g["numbers"]))
            if g.get("require_sources"):
                bits.append("sources 非空")
            if g.get("count_or_notice"):
                bits.append(f"完整列出或明确截断提示（≥{g['count_or_notice']['min']}行）")
            it["rubric"] = "；".join(bits) or "按真值判定"
        it.pop("_ref_row_count", None)

    quota = {}
    for it in items:
        quota[it["layer"]] = quota.get(it["layer"], 0) + 1
    out = {
        "meta": {
            "name": "holdout_modelcap_v1",
            "version": "v1",
            "date": "2026-12-28",
            "purpose": "116 计划 Stage 2 独立留出集 200 题：模型能力错误专项（含 SQL/RAG/路由多轮/审批/安全澄清/输出完整性）",
            "quota": quota,
            "truth_policy": "SQL/查询类由 ref_sql 对 finance_chatbi 只读实跑生成；RAG 取自 rag_corpus 原文；审批由 approval_rules 确定性规则；安全/澄清/完整性为确定性期望行为",
            "freeze_rule": "冻结后不改题面/真值/锚点；失败题公开不删",
        },
        "items": items,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[build] wrote {len(items)} items -> {OUT} quota={quota}")


if __name__ == "__main__":
    main()
