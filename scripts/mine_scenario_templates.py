#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从公开财务数据和 CHATBI schema 中归纳“场景模板”。

流程：读取 SEC Financial Statement Data Sets（ZIP 内的 sub/num/pre），
流式采样做数据画像，再把高频报表科目、报表类型、期间/单位模式归纳为
可复用的场景模板；同时把 CHATBI 现有合同/付款/审批能力映射成模板。
输出机器可读 JSON 和 Markdown，不把原始数据喂给 LLM。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DATA_DIR = Path(r"C:\Users\26647\Desktop\chatbi_public_data")
STATEMENT_CN = {"BS": "资产负债表", "IS": "利润表", "CF": "现金流量表", "EQ": "所有者权益变动表", "CI": "综合收益表", "SI": "补充信息表", "UN": "未分类"}

# 这些是 SEC XBRL 常用概念 → 业务场景的映射种子；真实频率和报表归属从数据中统计。
CONCEPT_ROLE = {
    "Assets": "资产总额",
    "Liabilities": "负债总额",
    "StockholdersEquity": "所有者权益",
    "CashAndCashEquivalentsAtCarryingValue": "现金及现金等价物",
    "AccountsReceivableNetCurrent": "应收账款",
    "AccountsPayableCurrent": "应付账款",
    "Revenues": "营业收入",
    "RevenueFromContractWithCustomerExcludingAssessedTax": "客户合同收入",
    "CostOfRevenue": "营业成本",
    "OperatingIncomeLoss": "营业利润",
    "NetIncomeLoss": "净利润",
    "NetCashProvidedByUsedInOperatingActivities": "经营活动现金流",
    "PaymentsToAcquirePropertyPlantAndEquipment": "购建固定资产支出",
}


def iter_csv(zf: zipfile.ZipFile, name: str, max_rows: int):
    with zf.open(name) as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8", errors="ignore", newline="")
        reader = csv.DictReader(text, delimiter="\t")
        for i, row in enumerate(reader):
            if max_rows and i >= max_rows:
                break
            yield row


def scan_zips(data_dir: Path, max_zips: int, max_rows: int) -> tuple[dict, dict]:
    root = data_dir / "raw" / "sec" / "financial_statement_data_sets"
    zips = sorted(root.glob("*.zip"), reverse=True)
    if max_zips:
        zips = zips[:max_zips]
    forms, stmts, units, tags, quarters = (Counter() for _ in range(5))
    stmt_tags = defaultdict(Counter)
    dates = []
    files = []
    submissions_sampled = 0
    for zp in zips:
        info = {"file": zp.name, "bytes": zp.stat().st_size, "rows": {}}
        try:
            with zipfile.ZipFile(zp) as zf:
                names = set(zf.namelist())
                if "sub.txt" in names:
                    n = 0
                    for r in iter_csv(zf, "sub.txt", max_rows):
                        n += 1
                        forms[r.get("form", "")] += 1
                        if r.get("period"):
                            dates.append(r["period"])
                    info["rows"]["sub"] = n
                    submissions_sampled += n
                if "pre.txt" in names:
                    n = 0
                    for r in iter_csv(zf, "pre.txt", max_rows):
                        n += 1
                        st = r.get("stmt", "") or "UN"
                        stmts[st] += 1
                        if r.get("tag"):
                            stmt_tags[st][r["tag"]] += 1
                    info["rows"]["pre"] = n
                if "num.txt" in names:
                    n = 0
                    for r in iter_csv(zf, "num.txt", max_rows):
                        n += 1
                        units[r.get("uom", "")] += 1
                        tags[r.get("tag", "")] += 1
                        quarters[r.get("qtrs", "")] += 1
                        if r.get("ddate"):
                            dates.append(r["ddate"])
                    info["rows"]["num"] = n
        except zipfile.BadZipFile:
            info["error"] = "bad zip"
        files.append(info)

    profile = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "SEC EDGAR Financial Statement Data Sets",
        "sampling_note": f"每个 ZIP 每个文件最多采样 {max_rows} 行；计数为窗口内统计，不是全量审计计数",
        "zips_scanned": len(files),
        "files": files,
        "forms_top20": forms.most_common(20),
        "statements": [{"code": k, "name_cn": STATEMENT_CN.get(k, k), "lines": v} for k, v in stmts.most_common()],
        "units_top10": units.most_common(10),
        "qtrs_top10": quarters.most_common(10),
        "period_min": min(dates) if dates else "",
        "period_max": max(dates) if dates else "",
        "tags_top50": tags.most_common(50),
    }
    top_by_stmt = {st: c.most_common(20) for st, c in stmt_tags.items()}
    return profile, top_by_stmt


def chatbi_templates() -> list[dict]:
    return [
        {
            "id": "contract_change_latest_amount",
            "title": "合同变更后金额（取每份合同最新一版）",
            "tables": ["contract_main_tb", "contract_change_tb"],
            "pattern": "按 contract_no 分组，按 change_date DESC, change_no DESC 取最新一条 new_amount；禁止把多笔变更的 new_amount 直接求和",
            "sample_question": "天晟大楼租赁项目变更后合同金额合计是多少？",
            "verify": ["变更后金额取最新记录", "变更次数与主表 change_count 对账", "新金额 = 变更前金额 + 变更额（新模型必须约束）"],
            "requires_human": "金额汇总/跨表口径异常时",
        },
        {
            "id": "contract_payment_sum",
            "title": "合同付款/收款累计",
            "tables": ["contract_main_tb", "contract_pay_stage_tb", "contract_receive_stage_tb", "payment_tb"],
            "pattern": "优先按阶段子表 SUM(pay_amount)/SUM(receive_amount)；明确口径与来源表，不用模糊同构表互相替代",
            "sample_question": "HT-2026-001 合同在付款阶段一共付了多少钱？",
            "verify": ["SQL 实际查库结果", "禁用 SUM(...) 叠加同构汇总表", "输出口径/来源表/数据截止/SQL 四件套"],
            "requires_human": "大额或跨表口径争议时",
        },
        {
            "id": "approval_rule_lookup",
            "title": "审批流规则链",
            "tables": ["approval_rules（规则引擎）"],
            "pattern": "解析金额/业务类型，走确定性规则引擎，不让 LLM 猜测审批人",
            "sample_question": "经营性支出超过50万元需要谁审批？",
            "verify": ["规则引擎命中", "金额阈值核对", "来源标注 approval_rules（规则引擎）"],
            "requires_human": "最终审批/签批必须人工",
        },
        {
            "id": "contract_risk_review",
            "title": "合同审查 Agent",
            "tables": ["contract_main_tb", "contract_change_tb", "contract_acceptance_tb", "contract_pay_stage_tb"],
            "pattern": "定位合同 → 拉业务数据 → 规则体检 → 制度取证 → 风险报告",
            "sample_question": "审查 HT-2026-007 合同",
            "verify": ["确定性规则为主", "LLM 评语默认关闭", "人工复核风险结论"],
            "requires_human": "合同风险结论必须人工复核",
        },
        {
            "id": "policy_rag_with_evidence",
            "title": "制度问答（带证据段）",
            "tables": ["rag_index（制度语料）"],
            "pattern": "FAISS 向量 + BM25 → RRF → 轻量 rerank → top4 → LLM；答案必须带参考来源和数字落地校验",
            "sample_question": "对甲签证为什么要三方确认？",
            "verify": ["证据段命中", "数字可在原文找到", "无依据时不猜测"],
            "requires_human": "制度适用性争议/无依据时",
        },
    ]


def sec_templates(profile: dict, top_by_stmt: dict) -> list[dict]:
    templates = []
    total_lines = sum(x["lines"] for x in profile["statements"]) or 1
    for st in profile["statements"]:
        code = st["code"]
        if code not in ("BS", "IS", "CF", "EQ", "CI"):
            continue
        tags = top_by_stmt.get(code, [])[:8]
        if not tags:
            continue
        roles = [{"tag": t, "concept_cn": CONCEPT_ROLE.get(t, ""), "lines": n} for t, n in tags]
        templates.append(
            {
                "id": f"sec_financial_statement_{code.lower()}",
                "title": f"SEC 财报场景：{st['name_cn']}（{code}）",
                "source_pattern": "Financial Statement Data Sets pre.txt + num.txt",
                "report_type": {v: k for k, v in STATEMENT_CN.items()}.get(st["name_cn"], code),
                "share_of_sampled_lines": round(st["lines"] / total_lines, 4),
                "top_concepts": roles,
                "period_fields": ["adsh（申报编号）", "ddate（期末日）", "qtrs（0=时点/4=年度累计）"],
                "unit": "uom，样本最高频：" + ", ".join(f"{u}:{n}" for u, n in profile["units_top10"][:3]),
                "sample_question": f"{st['name_cn']}中 {roles[0]['tag']} 是多少？",
                "sql_template": "SELECT value FROM sec_num WHERE adsh = ? AND tag = ? AND ddate = ? AND qtrs = ? AND uom = 'USD'",
                "verify": ["单位 uom 一致", "qtrs/期间语义一致", "同一 adsh + tag + ddate 去重"],
                "requires_human": "跨公司口径比较/非标准 tag 时",
            }
        )
    forms = [f for f, _ in profile["forms_top20"][:5]]
    templates.append(
        {
            "id": "sec_company_filing_profile",
            "title": "上市公司申报画像（申报类型/期间/主体）",
            "source_pattern": "Financial Statement Data Sets sub.txt",
            "common_forms": forms,
            "period_range": [profile["period_min"], profile["period_max"]],
            "sample_question": "这家公司最近一期 10-Q 的申报日期和期间是什么？",
            "verify": ["adsh 唯一标识申报", "form/period/fy/fp/filed 字段齐全"],
            "requires_human": "跨主体比较或非标准申报时",
        }
    )
    return templates


def safe_chatbi_schema_summary() -> dict:
    """读取现有 schema_index.TABLE_DOCS，作为模板关联的表说明；失败不影响脚本。"""
    try:
        repo_root = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(repo_root))
        import schema_index  # noqa: WPS433

        docs = getattr(schema_index, "TABLE_DOCS", {})
        return {
            name: {
                "title": (meta or {}).get("title", ""),
                "columns": (meta or {}).get("columns", ""),
            }
            for name, meta in docs.items()
        }
    except Exception as e:  # pragma: no cover - 独立运行时允许降级
        return {"_error": str(e)}


def render_md(profile: dict, templates: list[dict], schema_summary: dict) -> str:
    lines = [
        "# 公开财务数据画像与场景模板（试点自动生成）",
        "",
        f"- 生成时间：{profile['generated_at']}",
        f"- 数据源：{profile['source']}",
        f"- 扫描 ZIP 数：{profile['zips_scanned']}",
        f"- 说明：{profile['sampling_note']}",
        f"- 时间范围：{profile['period_min']} ~ {profile['period_max']}",
        "",
        "## 最高频报表类型",
        "",
        "| 代码 | 报表 | 采样行数 |",
        "|---|---|---:|",
    ]
    for s in profile["statements"]:
        lines.append(f"| {s['code']} | {s['name_cn']} | {s['lines']} |")
    lines += ["", "## 最高频申报类型", "", "| form | 采样数 |", "|---|---:|"]
    for f, n in profile["forms_top20"][:10]:
        lines.append(f"| {f} | {n} |")
    lines += ["", "## 最高频科目 tag", "", "| tag | 采样数 | 业务含义 |", "|---|---:|---|"]
    for t, n in profile["tags_top50"][:20]:
        lines.append(f"| {t} | {n} | {CONCEPT_ROLE.get(t, '')} |")
    lines += ["", "## 自动归纳的场景模板", ""]
    for t in templates:
        lines += [
            f"### {t['title']}",
            "",
            f"- id：`{t['id']}`",
            f"- 数据模式：{t.get('source_pattern', 'CHATBI schema')}",
        ]
        if t.get("tables"):
            lines.append(f"- 使用表：{', '.join(t['tables'])}")
        if t.get("pattern"):
            lines.append(f"- 处理模式：{t['pattern']}")
        if t.get("top_concepts"):
            lines.append("- 高频概念：" + "、".join(f"{x['tag']}({x['lines']})" for x in t["top_concepts"][:6]))
        if t.get("sample_question"):
            lines.append(f"- 示例问法：{t['sample_question']}")
        if t.get("verify"):
            lines.append("- 校验规则：" + "；".join(t["verify"]))
        if t.get("requires_human"):
            lines.append(f"- 人工确认触发：{t['requires_human']}")
        lines.append("")
    lines += ["## CHATBI 现有 schema 摘要", ""]
    if "_error" in schema_summary:
        lines.append(f"（读取失败：{schema_summary['_error']}）")
    else:
        lines += ["| 表 | 说明 | 字段 |", "|---|---|---|"]
        for name, meta in schema_summary.items():
            lines.append(f"| {name} | {meta.get('title', '')} | {str(meta.get('columns', ''))[:120]} |")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="从公开财务数据归纳场景模板")
    ap.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    ap.add_argument("--max-zips", type=int, default=3, help="最多扫描几个最新 ZIP，0=全部")
    ap.add_argument("--max-rows-per-file", type=int, default=200000, help="每个文本文件最多采样行数")
    ap.add_argument("--out-dir", default="")
    args = ap.parse_args()
    data_dir = Path(args.data_dir)
    out_dir = Path(args.out_dir) if args.out_dir else data_dir / "derived"
    out_dir.mkdir(parents=True, exist_ok=True)
    profile, top_by_stmt = scan_zips(data_dir, args.max_zips, args.max_rows_per_file)
    schema_summary = safe_chatbi_schema_summary()
    templates = chatbi_templates() + sec_templates(profile, top_by_stmt)
    payload = {"profile": profile, "templates": templates, "schema_summary": schema_summary}
    (out_dir / "sec_profile.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "scenario_templates.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "scenario_templates.md").write_text(render_md(profile, templates, schema_summary), encoding="utf-8")
    print(f"扫描 ZIP: {profile['zips_scanned']}")
    print(f"场景模板: {len(templates)}；输出目录: {out_dir}")
    print(f"报表类型: {', '.join(s['code'] for s in profile['statements'])}")
    print(f"Top tags: {', '.join(t for t, _ in profile['tags_top50'][:8])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
