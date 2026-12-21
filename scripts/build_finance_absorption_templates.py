#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把全量数据画像结果归纳成：通用财务数据吸收模板 + 场景模板库 + CHATBI 改进清单。

输入：chatbi_public_data/derived/full_audit/all_summary.json 与 clean_samples.jsonl.gz
输出：
  - generic_finance_model.json     通用记录模型、字段映射、标签体系、质量规则
  - dim_metric_alias_candidates.json  从全量 Top 科目归纳的别名/口径候选（待人工确认）
  - scenario_templates_v2.json/.md 场景模板库（数据驱动 + CHATBI 在线业务模板）
  - chatbi_finance_improvements.md  基于数据发现的 CHATBI 财务方向改进清单（带证据数字）

说明：模板和别名候选都是规则/画像归纳结果，不是人工金标；进入生产口径前需人工确认。
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from audit_full_finance_data import CONCEPT_ROLE_CN, RULES_VERSION, STATEMENT_CN  # noqa: E402

DEFAULT_AUDIT = Path(r"C:\Users\26647\Desktop\chatbi_public_data\derived\full_audit")

CANONICAL_FIELDS = [
    {"field": "record_id", "type": "string", "desc": "源内稳定标识（申报行/事实键/交易唯一键）"},
    {"field": "source_dataset", "type": "enum", "desc": "sec_fsds / sec_companyfacts / sec_submissions / usaspending_contracts / usaspending_assistance"},
    {"field": "source_file", "type": "string", "desc": "来源 ZIP/CSV 文件名"},
    {"field": "source_batch_id", "type": "string", "desc": "采集批次/清单指纹，用于回溯"},
    {"field": "source_sha256", "type": "string", "desc": "源文件 sha256（由 manifest 记录）"},
    {"field": "entity_type", "type": "enum", "desc": "company / filing / recipient / agency"},
    {"field": "entity_id", "type": "string", "desc": "CIK / recipient_uei / agency_code"},
    {"field": "entity_name", "type": "string", "desc": "主体名称（公司/受益方/机构）"},
    {"field": "counterparty_id", "type": "string", "desc": "交易对手/授标机构/相对方标识"},
    {"field": "counterparty_name", "type": "string", "desc": "交易对手/授标机构/相对方名称"},
    {"field": "period_start", "type": "date", "desc": "期间开始日（duration 类）"},
    {"field": "period_end", "type": "date", "desc": "期末日/行动日/申报日"},
    {"field": "period_type", "type": "enum", "desc": "instant（时点余额） / duration（期间发生额）"},
    {"field": "fiscal_year", "type": "int/string", "desc": "财年（美联邦财年 10-12 月算下一财年）"},
    {"field": "fiscal_period", "type": "string", "desc": "Q1..Q4 / FY / 空"},
    {"field": "statement_type", "type": "enum", "desc": "BS/IS/CF/EQ/CI/SI/UN / FACT / 非财报为 NULL"},
    {"field": "form_type", "type": "string", "desc": "SEC 表单类型（10-K/10-Q/8-K/4 等）"},
    {"field": "concept", "type": "string", "desc": "XBRL tag / 交易类型 / 申报类型"},
    {"field": "concept_role", "type": "enum", "desc": "revenue / net_income / assets / liabilities / equity / cash / expense / debt / other"},
    {"field": "value_amount", "type": "decimal(20,4)", "desc": "金额/数值，必须带 unit/currency"},
    {"field": "unit", "type": "string", "desc": "原单位（USD/shares/pure/%/USD/shares 等）"},
    {"field": "currency", "type": "char(3)", "desc": "币种；USAspending 归档默认 USD"},
    {"field": "amount_type", "type": "enum", "desc": "federal_action_obligation / total_dollars_obligated / total_outlayed... 等"},
    {"field": "direction", "type": "enum", "desc": "positive / negative / zero / unknown"},
    {"field": "value_bucket", "type": "string", "desc": "金额分档（负值/零/万/百万/千万/亿等）"},
    {"field": "quality_flags", "type": "array<string>", "desc": "缺失/非法值/非法日期/未知单位/重复/删除更正等"},
    {"field": "quality_status", "type": "enum", "desc": "clean / quarantined"},
    {"field": "label_status", "type": "string", "desc": "rule_preselected（规则预标注，不是人工金标）"},
    {"field": "human_reviewed", "type": "bool", "desc": "是否已人工复核；当前全为 false"},
    {"field": "human_confirmation", "type": "enum", "desc": "pending / confirmed / rejected（人工确认流程接入后使用）"},
    {"field": "label_taxonomy_version", "type": "string", "desc": "规则/标签版本（换版本后旧评测不得沿用）"},
]

SAMPLE_FIELDS = {
    "sec_fsds": "adsh,cik(附件),tag,ddate,qtrs,uom,value,form,fy,fp,statement_type,concept_role,period_type,quality_flags",
    "sec_companyfacts": "cik,entity_name,taxonomy,concept,unit,start,end,value,form,fy,fp,accr,period_type,quality_flags",
    "sec_submissions": "cik,entity_name,accession,form,form_group,filing_date,report_date,fy,fp,ticker,sic,quality_flags",
    "usaspending_contracts": "contract_transaction_unique_key,contract_award_unique_key,award_id_piid,modification_number,transaction_number,federal_action_obligation,action_date,fiscal_year,recipient_uei,name,awarding_agency_name,naics_code,product_or_service_code,award_type,idv_type,type_of_contract_pricing,extent_competed,correction_delete_ind,quality_flags",
    "usaspending_assistance": "assistance_transaction_unique_key,assistance_award_unique_key,award_id_fain,modification_number,federal_action_obligation,action_date,fiscal_year,recipient_uei,name,awarding_agency_name,assistance_type_description,award_amount_basis_name,award_recipient_basis_name,correction_delete_ind,quality_flags",
}


def _load_samples(path: Path) -> dict:
    by_source = defaultdict(list)
    if not path.exists():
        return by_source
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            ds = rec.get("dataset_type")
            if ds in ("usaspending_contracts", "usaspending_assistance"):
                by_source["usaspending"].append(rec)
            elif ds:
                by_source[ds].append(rec)
    return by_source


def _pct(part, total):
    return round(part / total * 100, 2) if total else 0.0


def build_generic_model(summary: dict) -> dict:
    sources = summary.get("sources", {})
    fsds = sources.get("sec_fsds", {})
    cf = sources.get("sec_companyfacts", {})
    sm = sources.get("sec_submissions", {})
    usa = sources.get("usaspending", {})

    def dist(src, name, top=20):
        d = (src.get("distributions") or {}).get(name) or {}
        return dict(sorted(d.items(), key=lambda kv: kv[1], reverse=True)[:top]) if isinstance(d, dict) else {}

    adapters = {
        "sec_fsds": {
            "source_kind": "SEC EDGAR Financial Statement Data Sets（公开财报 XBRL 报表科目）",
            "record_unit": "一条 num.txt 科目数值事实（adsh + tag + ddate + qtrs + uom + segments/coreg 去重）",
            "field_mapping": {
                "record_id": "adsh + '|' + tag + '|' + ddate + '|' + qtrs + '|' + uom + '|' + segments + '|' + coreg",
                "entity_id": "adsh（sub.txt 里关联 cik）",
                "period_end": "ddate（8 位日期）",
                "period_type": "qtrs=0 → instant；qtrs>0 → duration",
                "concept": "tag",
                "value_amount": "value（Decimal 校验）",
                "unit": "uom",
                "statement_type": "pre.txt 的 stmt（BS/IS/CF/EQ/CI/SI/UN）",
                "fiscal_year": "sub.txt 的 fy", "fiscal_period": "sub.txt 的 fp",
                "form_type": "sub.txt 的 form",
                "quality_flags": "missing_value / invalid_value / invalid_date / unknown_unit / duplicate",
            },
            "label_taxonomy": {
                "statement_type": STATEMENT_CN,
                "tag_role": dist(fsds, "tag_role"),
                "period_type": ["instant", "duration"],
            },
            "volume": fsds.get("counts", {}),
            "quality_flags": fsds.get("quality_flags", {}),
            "top_tags": (fsds.get("top_tags") or [])[:20],
        },
        "sec_companyfacts": {
            "source_kind": "SEC EDGAR companyfacts（公司—概念—期间—单位—数值事实）",
            "record_unit": "一条公司 XBRL fact（cik + taxonomy + concept + unit + start/end + accn + val）",
            "field_mapping": {
                "record_id": "cik + '|' + taxonomy + '|' + concept + '|' + unit + '|' + start + '|' + end + '|' + accn",
                "entity_id": "cik", "entity_name": "entityName",
                "period_start": "start", "period_end": "end",
                "period_type": "start 非空 → duration；否则 instant",
                "concept": "concept", "value_amount": "val", "unit": "unit（unit key）",
                "fiscal_year": "fy", "fiscal_period": "fp", "form_type": "form",
                "quality_flags": "missing_value / invalid_value / invalid_date / unknown_unit / duplicate",
            },
            "label_taxonomy": {
                "tag_role": dist(cf, "tag_role"),
                "period_type": ["instant", "duration"],
            },
            "volume": cf.get("counts", {}),
            "quality_flags": cf.get("quality_flags", {}),
            "top_concepts": (cf.get("top_concepts") or [])[:20],
        },
        "sec_submissions": {
            "source_kind": "SEC EDGAR submissions（公司主数据 + 申报记录）",
            "record_unit": "一条申报事件（cik + accession + form + filing_date + report_date）",
            "field_mapping": {
                "entity_id": "cik", "entity_name": "entityName",
                "period_end": "filing_date（申报日）；report_date 为报告期（部分表单天然为空）",
                "concept": "form", "form_type": "form",
                "fiscal_year": "fy", "fiscal_period": "fp",
                "counterparty": "ticker / sic",
                "quality_flags": "invalid_filing_date / invalid_report_date（缺失报告期单列 report_date_missing，不误判为非法）",
            },
            "label_taxonomy": {"form_group": dist(sm, "form_group"), "form_top": dist(sm, "form_top", 15)},
            "volume": sm.get("counts", {}),
            "quality_flags": sm.get("quality_flags", {}),
        },
        "usaspending_contracts": {
            "source_kind": "USAspending Award Data Archive — Contracts Delta（美国联邦合同交易归档）",
            "record_unit": "一条合同交易（contract_transaction_unique_key / contract_award_unique_key）",
            "field_mapping": {
                "record_id": "contract_transaction_unique_key",
                "entity_id": "recipient_uei", "entity_name": "recipient_name",
                "counterparty_id": "awarding_agency_code / awarding_office_code", "counterparty_name": "awarding_agency_name",
                "period_start": "period_of_performance_start_date", "period_end": "action_date",
                "value_amount": "federal_action_obligation（本次交易义务额）",
                "currency": "USD（归档默认）", "amount_type": "federal_action_obligation",
                "direction": "obligation_direction", "value_bucket": "obligation_bucket",
                "contract_type": "award_type or idv_type",
                "quality_flags": "missing_amount / invalid_value / invalid_date / invalid_date_order / unknown_currency / unknown_unit / correction_or_delete / duplicate",
            },
            "semantics": [
                "Delta 是交易级增量包：先处理 correction_delete_ind（C 更正 / D 删除 / L 等）再做金额汇总",
                "federal_action_obligation 是本次交易义务额（可为 0 或负），不等于合同总额；合同总额/上限应使用 current_total_value_of_award / potential_total_value_of_award",
                "award_key 与 transaction_key 是 1:N（一个合同多次修改/交易），不能用交易行直接当合同数",
                "action_date_fiscal_year 为美国联邦财年（10-12 月算下一财年）；与日历年的企业财年不同，跨源比较必须显式声明",
            ],
            "volume": usa.get("dataset_type_counts", {}),
            "quality_flags": usa.get("quality_flags", {}),
            "distributions": {
                "obligation_bucket": dist(usa, "obligation_bucket"),
                "contract_type_top": dist(usa, "contract_type_top"),
                "pricing_type_top": dist(usa, "pricing_type_top"),
                "competition_type_top": dist(usa, "competition_type_top"),
                "correction_delete_ind": dist(usa, "correction_delete_ind"),
                "fiscal_year": dist(usa, "fiscal_year"),
            },
        },
        "usaspending_assistance": {
            "source_kind": "USAspending Award Data Archive — Assistance Delta（美国联邦援助/拨款/贷款归档）",
            "record_unit": "一条援助交易（assistance_transaction_unique_key / assistance_award_unique_key）",
            "field_mapping": {
                "record_id": "assistance_transaction_unique_key",
                "entity_id": "recipient_uei", "entity_name": "recipient_name",
                "counterparty_id": "awarding_agency_code", "counterparty_name": "awarding_agency_name",
                "period_start": "period_of_performance_start_date", "period_end": "action_date",
                "value_amount": "federal_action_obligation",
                "currency": "USD（归档默认）",
                "concept": "assistance_type_description / cfda_number",
                "quality_flags": "同合同 + assistance 类型/金额依据缺失",
            },
            "semantics": [
                "assistance 与 contracts 金额口径不可直接相加；援助含直接支付、赠款、贷款担保等不同性质",
                "correction_delete_ind 比例较高（更正/删除记录），分析前必须按状态筛选",
            ],
            "volume": usa.get("dataset_type_counts", {}),
            "quality_flags": usa.get("quality_flags", {}),
            "distributions": {
                "assistance_type_top": dist(usa, "assistance_type_top"),
                "award_amount_basis_top": dist(usa, "award_amount_basis_top"),
                "award_recipient_basis_top": dist(usa, "award_recipient_basis_top"),
            },
        },
    }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "rules_version": RULES_VERSION,
        "title": "通用财务数据吸收模板（Canonical Finance Record Model）",
        "principle": "原始公开数据不直接喂给 LLM；先清洗、规则预标注、隔离，再映射到统一记录模型，按数据集分别保留语义与限制。",
        "canonical_schema": CANONICAL_FIELDS,
        "source_sample_fields": SAMPLE_FIELDS,
        "source_adapters": adapters,
        "cross_source_guardrails": [
            "不得把 instant 时点余额与 duration 期间发生额直接相加",
            "不同币种不得直接相加；需先换汇并记录 exchange_rate/base_amount/汇率日期",
            "不得把美国联邦财年（10 月起算）与中国企业会计年度/自然年混用",
            "不得把 USAspending 的 federal_action_obligation 当成企业付款或收入",
            "不得把 SEC 公开财报与 USAspending 联邦合同当成中国企业内部合同/付款台账",
            "不得把 rule_preselected 称为人工金标；人工复核前 human_reviewed=false",
            "带 correction/delete 标记的记录不得参与业务口径汇总",
            "重复/重述：同一业务键按版本/修改时间保留最新状态并处理删除语义，不能简单 SUM 多版本",
        ],
    }


def build_alias_candidates(summary: dict) -> dict:
    sources = summary.get("sources", {})
    fsds = sources.get("sec_fsds", {})
    cf = sources.get("sec_companyfacts", {})
    total_fsds = fsds.get("counts", {}).get("raw_rows", 0) or 0
    total_cf = cf.get("counts", {}).get("raw_rows", 0) or 0
    rows = []
    for dataset, items, total in (
        ("sec_fsds", fsds.get("top_tags") or [], total_fsds),
        ("sec_companyfacts", cf.get("top_concepts") or [], total_cf),
    ):
        for tag, n in items[:50]:
            cn = CONCEPT_ROLE_CN.get(tag, "")
            rows.append({
                "dataset": dataset,
                "tag": tag,
                "rows": n,
                "share_in_top_scan_pct": _pct(n, total),
                "mapped_alias_cn": cn,
                "mapping_status": "mapped_seed" if cn else "candidate_manual_review",
                "source": "rule_preselected_from_full_audit",
                "human_reviewed": False,
            })
    mapped = sum(1 for r in rows if r["mapping_status"] == "mapped_seed")
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "rules_version": RULES_VERSION,
        "note": "从全量 Top 科目/概念自动归纳；mapped_seed 来自人工种子映射，candidate_manual_review 需懂财务的人确认后才能进入正式口径。",
        "total_candidates": len(rows),
        "mapped_seed": mapped,
        "candidate_manual_review": len(rows) - mapped,
        "items": rows,
    }


def _tpl_fsds_statements(fsds: dict) -> list[dict]:
    out = []
    stmt_counts = ((fsds.get("distributions") or {}).get("statement_type") or {})
    raw = fsds.get("counts", {}).get("raw_rows", 0) or 0
    top_tags = fsds.get("top_tags") or []
    tag_role = ((fsds.get("distributions") or {}).get("tag_role") or {})
    for stmt, name in (("BS", "资产负债表"), ("IS", "利润表"), ("CF", "现金流量表"), ("EQ", "所有者权益变动表"), ("SI", "补充信息表")):
        n = stmt_counts.get(stmt, 0)
        if not n:
            continue
        out.append({
            "id": f"public_fsds_{stmt.lower()}",
            "category": "公开财报-报表科目查询",
            "title": f"SEC 财报场景：{name}（{stmt}）",
            "source": "sec_fsds",
            "evidence_rows": n,
            "evidence_share_pct": _pct(n, raw),
            "fields": ["adsh", "tag", "ddate", "qtrs", "uom", "value", "stmt", "fy", "fp"],
            "sample_question": f"某公司 {name} 中「{top_tags[0][0] if top_tags else 'Revenues'}」最近一期是多少？",
            "query_pattern": "SELECT value, uom, ddate, qtrs FROM dwd_sec_fsds WHERE adsh = ? AND tag = ? AND ddate = ? AND qtrs = ? AND quality_status='clean'",
            "verify": [
                "uom 单位一致（USD 与 shares/pure 不可混算）",
                "qtrs 期间语义一致（0=时点余额，4=年度累计，1=季度累计）",
                "按 (adsh, tag, ddate, qtrs, uom, segments, coreg) 去重；重述/多版本需保留版本信息",
                "SQL/查询结果来自 clean 层，不引用 quarantine",
            ],
            "requires_human": "跨公司口径比较、非标准 tag、unknown_unit 或重述版本争议时",
        })
    return out


def _tpl_fsds_metrics(fsds: dict) -> list[dict]:
    out = []
    seen = set()
    for tag, n in (fsds.get("top_tags") or [])[:40]:
        cn = CONCEPT_ROLE_CN.get(tag)
        if not cn or tag in seen:
            continue
        seen.add(tag)
        out.append({
            "id": f"public_fsds_metric_{tag[:40].lower()}",
            "category": "公开财报-指标口径",
            "title": f"财报指标：{cn}（{tag}）",
            "source": "sec_fsds",
            "evidence_rows": n,
            "fields": ["tag", "ddate", "qtrs", "uom", "value", "statement_type"],
            "sample_question": f"某公司 {cn} 最近一期是多少？同比变化多少？",
            "query_pattern": "SELECT value FROM dwd_sec_fsds WHERE adsh = ? AND tag = ? AND uom = 'USD' AND quality_status='clean' ORDER BY ddate DESC, qtrs",
            "verify": ["口径固定到 tag 与期间类型", "同比/环比需对齐同一 qtrs 语义", "输出单位、期间、数据截止"],
            "requires_human": "指标口径映射未人工确认或遇到同义 tag 合并时",
        })
        if len(out) >= 8:
            break
    return out


def _tpl_companyfacts(cf: dict) -> list[dict]:
    if not cf:
        return []
    concepts = cf.get("top_concepts") or []
    raw = cf.get("counts", {}).get("raw_rows", 0) or 0
    t1 = concepts[0][0] if concepts else "Assets"
    t2 = concepts[1][0] if len(concepts) > 1 else t1
    return [
        {
            "id": "public_companyfacts_entity_concept_period",
            "category": "公开财报-公司事实查询",
            "title": "公司—概念—期间事实定位",
            "source": "sec_companyfacts",
            "evidence_rows": raw,
            "evidence_top_concepts": [[c, n] for c, n in concepts[:8]],
            "fields": ["cik", "entity_name", "taxonomy", "concept", "unit", "start", "end", "value", "form", "fy", "fp", "accn"],
            "sample_question": f"某公司（CIK）某年 {t1} 是多少？单位是什么？",
            "query_pattern": "SELECT value, unit, start, end, form, accn FROM dwd_companyfacts WHERE cik=? AND concept=? AND end=? AND quality_status='clean'",
            "verify": ["优先精确 concept 匹配，不用概念名模糊猜", "unit 相同才比较", "同一概念多版本按 accn/form 与数据截止保留，不静默覆盖"],
            "requires_human": "同义概念归并、重述口径冲突时",
        },
        {
            "id": "public_companyfacts_cross_company",
            "category": "公开财报-横向对比",
            "title": "同概念跨公司对比",
            "source": "sec_companyfacts",
            "evidence_rows": raw,
            "fields": ["cik", "entity_name", "concept", "unit", "end", "value"],
            "sample_question": f"同一财年哪些公司 {t2}（{CONCEPT_ROLE_CN.get(t2, 'top concept')}）最高？",
            "query_pattern": "SELECT cik, entity_name, value FROM dwd_companyfacts WHERE concept=? AND unit='USD' AND end=? AND quality_status='clean' ORDER BY value DESC",
            "verify": ["只比较同概念、同单位、同期末", "需要行业/规模背景，不能直接下结论", "标明数据截止与样本覆盖"],
            "requires_human": "跨准则/跨行业口径不可比或异常极值时",
        },
    ]


def _tpl_submissions(sm: dict) -> list[dict]:
    if not sm:
        return []
    forms = ((sm.get("distributions") or {}).get("form_top") or {})
    top_form = next(iter(forms), "10-K")
    raw = sm.get("counts", {}).get("raw_rows", 0) or 0
    return [
        {
            "id": "public_submissions_filing_lookup",
            "category": "公开申报-事件查询",
            "title": "公司申报记录查询",
            "source": "sec_submissions",
            "evidence_rows": raw,
            "fields": ["cik", "entity_name", "accession", "form", "form_group", "filing_date", "report_date", "fy", "fp", "ticker", "sic"],
            "sample_question": f"某公司最近一次 {top_form} 什么时间申报？报告期是哪天？",
            "query_pattern": "SELECT accession, form, filing_date, report_date FROM dwd_sec_submissions WHERE cik=? AND form=? AND quality_status='clean' ORDER BY filing_date DESC LIMIT 20",
            "verify": ["区分 filing_date（申报日）与 report_date（报告期）；缺失报告期是表单特性不误判错误", "同一 accession 去重"],
            "requires_human": "申报类型/主体重名消歧时",
        },
    ]


def _tpl_usaspending(usa: dict) -> list[dict]:
    if not usa:
        return []
    dist = usa.get("distributions") or {}
    buckets = dist.get("obligation_bucket") or {}
    types = dist.get("contract_type_top") or {}
    assistant = dist.get("assistance_type_top") or {}
    raw = usa.get("counts", {}).get("raw_rows", 0) or 0
    top_bucket = next(iter(buckets), "large")
    top_type = next(iter(types), "award_type")
    top_assist = next(iter(assistant), "GRANT")
    return [
        {
            "id": "public_usaspending_obligation_by_fy",
            "category": "公开合同-义务金额统计",
            "title": "按财年/机构的联邦合同义务额",
            "source": "usaspending_contracts",
            "evidence_rows": raw,
            "fields": ["federal_action_obligation", "action_date", "action_date_fiscal_year", "awarding_agency_name", "contract_transaction_unique_key"],
            "sample_question": "某财年某授标机构的联邦合同义务额合计是多少？",
            "query_pattern": "SELECT fiscal_year, awarding_agency_name, SUM(federal_action_obligation) FROM dwd_contract_txn WHERE correction_delete_ind='' AND quality_status='clean' AND fiscal_year=? GROUP BY 1,2",
            "verify": ["先剔除 correction/delete 与 quarantine", "明确是 transaction 级义务额还是 award 级总额（current/potential value）", "负义务/零义务需分列，不能默认正数平均"],
            "requires_human": "大额更正/删除、跨年调整或口径争议时",
        },
        {
            "id": "public_usaspending_award_drilldown",
            "category": "公开合同-合同主从钻取",
            "title": "合同授予 → 修改/交易下钻",
            "source": "usaspending_contracts",
            "evidence_rows": raw,
            "fields": ["contract_award_unique_key", "contract_transaction_unique_key", "award_id_piid", "modification_number", "transaction_number", "federal_action_obligation"],
            "sample_question": f"某合同（PIID）历史修改与义务金额明细是什么？",
            "query_pattern": "SELECT modification_number, transaction_number, action_date, federal_action_obligation FROM dwd_contract_txn WHERE award_id_piid=? AND quality_status='clean' ORDER BY action_date, modification_number",
            "verify": ["award 与 transaction 是 1:N，合同数用 distinct award_key", "按修改时间/版本处理删除与更正语义", "交易义务额求和 ≠ 合同总价值"],
            "requires_human": "状态合并、最新版本口径或删除语义冲突时",
        },
        {
            "id": "public_usaspending_pricing_competition",
            "category": "公开合同-分类画像",
            "title": "合同类型 / 定价方式 / 竞争方式分布",
            "source": "usaspending_contracts",
            "evidence_rows": raw,
            "top_contract_type": top_type,
            "sample_question": f"按合同类型统计，义务金额和交易数量各是多少？",
            "query_pattern": "SELECT contract_type, COUNT(*), SUM(federal_action_obligation) FROM dwd_contract_txn WHERE quality_status='clean' GROUP BY 1",
            "verify": ["unknown 类型单列，不混入其他", "金额与笔数同时看，避免大额少数合同误导"],
            "requires_human": "unknown 占比较高或分类口径变化时",
        },
        {
            "id": "public_usaspending_zero_negative",
            "category": "公开合同-异常金额",
            "title": "零义务/负义务（冲销）交易分析",
            "source": "usaspending_contracts",
            "evidence_rows": raw,
            "top_bucket": top_bucket,
            "sample_question": "某财年负义务交易有多少笔？主要集中在哪些机构？",
            "query_pattern": "SELECT awarding_agency_name, COUNT(*), SUM(federal_action_obligation) FROM dwd_contract_txn WHERE obligation_direction='negative' GROUP BY 1 ORDER BY 3",
            "verify": ["负义务是合规冲销，不当作脏数据直接删除", "与正义务净额/总额两种口径都报告"],
            "requires_human": "异常大额冲销或疑似重复修正时",
        },
        {
            "id": "public_usaspending_assistance_type",
            "category": "公开援助-分类统计",
            "title": "联邦援助类型/金额依据分析",
            "source": "usaspending_assistance",
            "evidence_rows": raw,
            "top_assistance_type": top_assist,
            "sample_question": "某财年直接支付/赠款/贷款担保各占多少？",
            "query_pattern": "SELECT assistance_type, COUNT(*), SUM(federal_action_obligation) FROM dwd_assistance_txn WHERE correction_delete_ind='' AND quality_status='clean' GROUP BY 1",
            "verify": ["援助与合同不混算", "correction/delete 记录先隔离", "区分 award_amount_basis（金额依据）"],
            "requires_human": "援助类型 unknown 或金额依据缺失时",
        },
    ]


def chatbi_online_templates() -> list[dict]:
    return [
        {
            "id": "chatbi_contract_change_latest_amount",
            "category": "CHATBI在线业务-合同变更",
            "title": "合同变更后金额（每份合同取最新版本）",
            "source": "chatbi_demo_mysql(合成演示数据)",
            "tables": ["contract_main_tb", "contract_change_tb"],
            "pattern": "按合同分组取最新 change_date/change_no 的 new_amount；禁止把多次变更 new_amount 直接求和",
            "sample_question": "天晟大楼租赁项目变更后合同金额合计是多少？",
            "verify": ["SQL 查库真值", "变更前后金额勾稽", "输出口径/来源表/数据截止/SQL"],
            "requires_human": "金额汇总异常或跨表口径争议时",
        },
        {
            "id": "chatbi_payment_stage_sum",
            "category": "CHATBI在线业务-付款/收款",
            "title": "合同付款/收款阶段累计",
            "source": "chatbi_demo_mysql(合成演示数据)",
            "tables": ["contract_main_tb", "contract_pay_stage_tb", "contract_receive_stage_tb", "payment_tb"],
            "pattern": "优先按阶段子表 SUM，明确口径与来源表，不用同构模糊表替代",
            "sample_question": "HT-2026-001 合同在付款阶段一共付了多少钱？",
            "verify": ["SQL 查库真值", "不叠加同构汇总表", "四件套完整"],
            "requires_human": "大额或跨表口径争议时",
        },
        {
            "id": "chatbi_approval_rule",
            "category": "CHATBI在线业务-审批规则",
            "title": "审批流规则链（确定性规则引擎）",
            "source": "chatbi_rule_engine(规则表)",
            "tables": ["approval_rules"],
            "pattern": "金额/业务类型解析后走确定性规则引擎，不让 LLM 猜审批人",
            "sample_question": "经营性支出超过 50 万元需要谁审批？",
            "verify": ["规则引擎命中", "金额阈值核对", "来源标注规则引擎"],
            "requires_human": "最终审批/签批必须人工",
        },
        {
            "id": "chatbi_contract_risk_review",
            "category": "CHATBI在线业务-合同审查",
            "title": "合同审查 Agent",
            "source": "chatbi_demo_mysql(合成演示数据)",
            "tables": ["contract_main_tb", "contract_change_tb", "contract_acceptance_tb", "contract_pay_stage_tb"],
            "pattern": "定位合同 → 拉业务数据 → 规则体检 → 制度取证 → 风险报告",
            "sample_question": "审查 HT-2026-007 合同",
            "verify": ["确定性规则为主", "LLM 评语默认关闭", "高风险必须人工复核"],
            "requires_human": "合同风险结论必须人工复核",
        },
        {
            "id": "chatbi_policy_rag_evidence",
            "category": "CHATBI在线业务-制度问答",
            "title": "制度问答（带证据段 + 数字落地校验）",
            "source": "chatbi_rag_index(制度语料)",
            "tables": ["rag_index"],
            "pattern": "FAISS + BM25 → RRF → 轻量 rerank → top4 → LLM；答案带来源与数字落地校验",
            "sample_question": "对甲签证为什么要三方确认？",
            "verify": ["证据段命中", "数字可在原文找到", "无依据拒答"],
            "requires_human": "制度适用性争议/无依据时",
        },
    ]


def render_templates_md(payload: dict) -> str:
    lines = [
        "# 场景模板库 v2（全量数据画像驱动）",
        "",
        f"- 生成时间：{payload['generated_at']}",
        f"- 规则版本：`{payload['rules_version']}`",
        f"- 模板总数：{len(payload['templates'])}；来源分布：{json.dumps(payload['category_counts'], ensure_ascii=False)}",
        "- 说明：模板由全量清洗/画像统计 + CHATBI 现有业务模板共同归纳；证据行数为全量扫描统计，不是抽样外推。",
        "",
    ]
    by_cat = defaultdict(list)
    for t in payload["templates"]:
        by_cat[t["category"]].append(t)
    for cat, items in by_cat.items():
        lines += [f"## {cat}", ""]
        for t in items:
            lines += [
                f"### {t['title']}",
                "",
                f"- id：`{t['id']}`",
                f"- 来源：{t.get('source', '')}",
            ]
            if t.get("evidence_rows") is not None:
                lines.append(f"- 全量证据行数：{t['evidence_rows']:,}" +
                             (f"（占比 {t['evidence_share_pct']}%）" if t.get("evidence_share_pct") is not None else ""))
            if t.get("fields"):
                lines.append("- 关键字段：" + ", ".join(t["fields"]))
            if t.get("tables"):
                lines.append("- 使用表：" + ", ".join(t["tables"]))
            if t.get("pattern"):
                lines.append("- 处理模式：" + t["pattern"])
            if t.get("query_pattern"):
                lines.append(f"- 查询模板：`{t['query_pattern']}`")
            if t.get("sample_question"):
                lines.append(f"- 示例问法：{t['sample_question']}")
            if t.get("verify"):
                lines.append("- 校验点：" + "；".join(t["verify"]))
            if t.get("requires_human"):
                lines.append(f"- 人工确认触发：{t['requires_human']}")
            lines.append("")
    return "\n".join(lines)


def render_improvements_md(summary: dict, generic: dict, alias: dict, templates: dict) -> str:
    s = summary.get("sources", {})
    fsds = s.get("sec_fsds", {})
    cf = s.get("sec_companyfacts", {})
    sm = s.get("sec_submissions", {})
    usa = s.get("usaspending", {})
    c_fsds = fsds.get("counts", {})
    c_cf = cf.get("counts", {})
    c_sm = sm.get("counts", {})
    c_usa = usa.get("counts", {})
    f_fsds = fsds.get("quality_flags", {})
    f_cf = cf.get("quality_flags", {})
    f_sm = sm.get("quality_flags", {})
    f_usa = usa.get("quality_flags", {})
    fsds_raw = c_fsds.get("raw_rows", 0) or 0
    cf_raw = c_cf.get("raw_rows", 0) or 0
    sm_raw = c_sm.get("raw_rows", 0) or 0
    usa_raw = c_usa.get("raw_rows", 0) or 0
    unclassified = ((fsds.get("distributions") or {}).get("statement_type") or {}).get("UN", 0)
    unknown_usd = ((usa.get("distributions") or {}).get("currency") or {})
    corr = ((usa.get("distributions") or {}).get("correction_delete_ind") or {})
    zero_bucket = ((usa.get("distributions") or {}).get("obligation_bucket") or {}).get("zero", 0)
    neg_bucket = ((usa.get("distributions") or {}).get("obligation_bucket") or {}).get("deobligation", 0)

    lines = [
        "# 从全量公开数据吸收到 CHATBI 财务方向的改进清单",
        "",
        f"- 生成时间：{datetime.now(timezone.utc).isoformat()}",
        f"- 数据依据：全量扫描 SEC FSDS / companyfacts / submissions / USAspending Contracts+Assistance（规则版本 `{RULES_VERSION}`）；所有标签为规则预标注，不是人工金标",
        "",
        "## 一、数据体量与质量发现（证据）",
        "",
        "| 数据集 | 全量原始行 | clean | quarantine | 主要质量标记 |",
        "|---|---:|---:|---:|---|",
        f"| SEC FSDS | {fsds_raw:,} | {c_fsds.get('clean_rows', 0):,} | {c_fsds.get('quarantine_rows', 0):,} | {json.dumps(dict(sorted(f_fsds.items(), key=lambda kv: kv[1], reverse=True)[:4]), ensure_ascii=False)} |",
        f"| SEC companyfacts | {cf_raw:,} | {c_cf.get('clean_rows', 0):,} | {c_cf.get('quarantine_rows', 0):,} | {json.dumps(dict(sorted(f_cf.items(), key=lambda kv: kv[1], reverse=True)[:4]), ensure_ascii=False)} |",
        f"| SEC submissions | {sm_raw:,} | {c_sm.get('clean_rows', 0):,} | {c_sm.get('quarantine_rows', 0):,} | {json.dumps(dict(sorted(f_sm.items(), key=lambda kv: kv[1], reverse=True)[:4]), ensure_ascii=False)} |",
        f"| USAspending | {usa_raw:,} | {c_usa.get('clean_rows', 0):,} | {c_usa.get('quarantine_rows', 0):,} | {json.dumps(dict(sorted(f_usa.items(), key=lambda kv: kv[1], reverse=True)[:4]), ensure_ascii=False)} |",
        "",
        "关键发现：",
        "",
        f"1. **规则预标注覆盖了全量**：总计约 {fsds_raw + cf_raw + sm_raw + usa_raw:,} 条原始记录完成数值/日期/单位/币种/去重校验与规则标注，异常进隔离层；但人工复核尚未进行，`human_reviewed=false`。",
        f"2. **财报科目命名分散**：FSDS 未分类报表行 UN = {unclassified:,}（占 {_pct(unclassified, fsds_raw):.2f}%）；Top 科目/概念中仍有大量未建中文别名，说明只靠硬编码十几条口径不够，需要 `dim_metric_alias` 维度表。",
        f"3. **多币种是真实存在的**：旧规则把 CAD/EUR/CNY 等当未知单位；全量口径已改为 ISO 币种白名单。任何金额指标都必须带 `currency`/`unit`，不能默认 USD。",
        f"4. **USAspending 交易语义比“合同表”复杂**：零义务交易 {zero_bucket:,} 行、负义务 {neg_bucket:,} 行，correction/delete 分布 {json.dumps(corr, ensure_ascii=False)}；直接对交易行 `SUM(federal_action_obligation)` 或 `COUNT(*)` 当合同数会失真。",
        f"5. **申报事件字段有天然空值**：SEC submissions 中报告期缺失为空是表单特性，需要区分 `report_date_missing` 与 `invalid_report_date`，避免把正常申报误隔离。",
        "",
        "## 二、对 CHATBI 财务方向的改进建议（按优先级）",
        "",
        "### P0：先改数据层与口径，避免“数字算错但看起来对”",
        "",
        "| # | 改进 | 数据依据 | 落点 | 验收标准 |",
        "|---|---|---|---|---|",
        "| 1 | 统一记录模型（canonical record）：金额必须带 unit/currency/period_type/amount_type；原始字段映射、质量标记、规则版本、batch_id/sha256 全保留 | 见 `generic_finance_model.json`；4 源字段各不相同 | 新增 DWD 规范层/导入模板；`docs/` 增加数据字典 | 任一条金额可回溯到源文件+行号+规则版本；禁止无单位/无期间金额入指标 |",
        "| 2 | 质量隔离层 + 人工复核队列：clean / quarantine / human_review_queue 分层；异常不参与在线问答与评测 | 全量 quarantine 计数与 quality_flags；unlabelled/unknown_unit 样本 | 导入/ETL 输出统一字段；在线只读 clean | 问答 SQL 只能查 clean 视图；复核队列可按原因分层抽样 |",
        f"| 3 | 建 `dim_metric_alias` 科目/口径别名表：Top tag/概念 → 中文指标/角色/报表类型；未知项标 candidate 待人工确认 | `dim_metric_alias_candidates.json`：{alias['total_candidates']} 个 Top 候选中仅 {alias['mapped_seed']} 个有种子映射，{alias['candidate_manual_review']} 个待确认 | `metrics.py` / `schema_index.py` / RAG 口径解释 / SQL 生成 | 覆盖 Top 科目主要行；未确认别名不自动并入正式口径 |",
        "| 4 | 金额/日期强类型 + 期间语义：`DECIMAL`、`DATE`、`period_type(instant/duration)`、`fiscal_year/fiscal_period`；禁止时点余额与期间发生额混加 | FSDS qtrs=0 与 qtrs>0 混存；USAspending 联邦财年 10 月起算 | 9 表改造 + 查询护栏 | 查询跨期间/跨币种时护栏拦截或显式换算并展示口径 |",
        "",
        "### P1：合同/付款/审批主数据升级（直接对应老师说的“真实业务 schema 补缺”）",
        "",
        "| # | 改进 | 数据依据 | 落点 | 验收标准 |",
        "|---|---|---|---|---|",
        "| 5 | 增加“交易流水层”：`contract_txn`（award/修改/付款/冲销分类型），合同主表只放当前状态；删除/更正/版本按时间处理 | USAspending 交易级字段（award_key 1:N transaction_key）、correction/delete、负义务冲销 | 新表 `contract_txn_tb` + 视图；付款/核销从流水聚合而非手工快照 | 合同金额、已付、未付可由流水对账；多版本不重复求和 |",
        "| 6 | 合同维度补齐：授标/签约主体、相对方（UEI/名称/母子公司）、机构/部门、NAICS/PSC 行业分类、地区、定价方式、竞争方式、合同类型 | USAspending 分类字段分布（Top 类型/机构/行业见报告） | `contract_main_tb` 扩展维度字段 + 维度表 | 支持“按机构/行业/地区/定价方式”统计合同与义务额 |",
        "| 7 | 待付款/付款计划/核销/审批记录独立建模；汇总字段由流水计算 | 89/94 号调研清单；全量数据体现的 transaction→award 关系 | 新表：付款计划、付款单、核销分配、审批实例/记录、审计日志 | 任一笔已付金额可拆分到付款单与核销；关键审批有人工确认记录 |",
        "| 8 | 币种/汇率字段：`currency`、`exchange_rate`、`base_amount`、`rate_date`；成本/收入类跨币种先换算后汇总 | 全量 FSDS 多币种；旧 v1 规则误判 | 金额表与指标字典 | 跨币种查询必须展示汇率与换算口径；禁止直接相加 |",
        "",
        "### P1：检索、问数模板与评测（对应“通用模板 + 固定测试集 + 独立评审”）",
        "",
        f"| # | 改进 | 数据依据 | 落点 | 验收标准 |",
        "|---|---|---|---|---|",
        f"| 9 | 场景模板库 v2：{len(templates['templates'])} 个模板覆盖公开财报/公司事实/申报/联邦合同/援助 + CHATBI 在线合同/付款/审批/审查/制度问答 | `scenario_templates_v2.json/.md` | 问题理解/路由提示、SQL 模板、RAG 元数据、评测题型 | 每类模板有固定问法、查询模板、校验点、人工确认触发条件 |",
        "| 10 | 公开数据固定评测集：从 clean 层按模板生成固定题目 + SQL/规则真值；与合成演示库 200 题分开报告 | 全量 clean 样本与模板 | `eval_*` 新评测脚本 + 固定 JSONL 题目 | 题目固定不随模型改动；真值来自数据库/规则/SQL，不由 LLM 自评；宣称成绩必须标明数据来源与版本 |",
        "| 11 | 独立复核与人工确认闭环：主生成/复核模型分离、盲评、分歧/高风险 `requires_human=true`；前端/API 提供人工确认队列 | 全量异常/未知项 + 高风险业务（审批、合同审查、金额差异） | `multi_agent.py` + `/api/review`（待建） | 未人工确认的规则标签不得升级为金标；分歧记录可追溯 |",
        "| 12 | RAG/指标口径元数据补齐：语料/指标带来源数据集、期间、币种、适用准则；回答展示证据段与四件套 | 画像中的报表类型/科目/单位维度 | `build_index.py` metadata + 前端溯源卡片 | 任一口径回答可追到指标别名与证据段；无依据拒答 |",
        "",
        "### P2：Spark 分层与规模验证",
        "",
        "| # | 改进 | 数据依据 | 落点 | 验收标准 |",
        "|---|---|---|---|---|",
        "| 13 | 统一 ODS→DWD→DWS/ADS 分层，按财年/数据集分区 Parquet；ADS 对账输出差异表；规则版本/批次写入分区元数据 | 全量清洗、Spark 已有合同实跑 | `scripts/spark_*`、`docs/` | 同一规则版本可复算；ADS 与明细对账差异可解释 |",
        "| 14 | 大文件增量处理与哈希：`manifest.jsonl` + 文件 sha256 + 增量索引/批次；新批次先跑画像和隔离率再决定是否入 clean | 采集 manifest 与哈希增量模块 | 采集/导入/索引管线 | 重复文件不重跑；删除/修改有记录可回滚 |",
        "",
        "## 三、建议落地顺序（先小后大，避免破坏现有 200 题评测）",
        "",
        "1. **先做口径与模板层（不改在线表结构）**：`dim_metric_alias` 候选表 + 场景模板库 + 统一规则版本说明；把新的公开数据评测集与现有合成演示库评测分开。",
        "2. **再做质量隔离与人工复核入口**：导入批次字段（batch_id/sha256/rules_version/quality_flags/human_reviewed），前端或 API 提供人工确认队列；关键字段复核后才标金标。",
        "3. **最后改 9 表 schema 与 Spark DWD**：引入 `contract_txn`、币种/期间字段、付款计划/核销/审批；改完旧 200 题需重跑并更新成绩，不沿用旧数字。",
        "",
        "## 四、边界与不做的事",
        "",
        "- 不把 SEC 美国上市公司财报、USAspending 美国联邦合同/援助称为中国企业内部合同/付款数据；",
        "- 不把规则预标注称为人工金标；不把抽样样例外推成全量逐行落库；",
        "- 不在未人工确认前把 candidate 别名并入正式指标口径；",
        "- 不修改/污染现有封盘评测集；公开数据评测单独建集、单独报告。",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="生成通用财务数据吸收模板与改进清单")
    ap.add_argument("--audit-dir", default=str(DEFAULT_AUDIT))
    ap.add_argument("--out-dir", default="")
    args = ap.parse_args()
    audit_dir = Path(args.audit_dir)
    out_dir = Path(args.out_dir) if args.out_dir else audit_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = audit_dir / "all_summary.json"
    if not summary_path.exists():
        raise SystemExit(f"未找到 {summary_path}，先运行 scripts/audit_full_finance_data.py")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    samples = _load_samples(audit_dir / "clean_samples.jsonl.gz")
    sources = summary.get("sources", {})
    generic = build_generic_model(summary)
    generic["sample_counts_by_source"] = {k: len(v) for k, v in samples.items()}
    alias = build_alias_candidates(summary)

    templates = (
        _tpl_fsds_statements(sources.get("sec_fsds", {}))
        + _tpl_fsds_metrics(sources.get("sec_fsds", {}))
        + _tpl_companyfacts(sources.get("sec_companyfacts", {}))
        + _tpl_submissions(sources.get("sec_submissions", {}))
        + _tpl_usaspending(sources.get("usaspending", {}))
        + chatbi_online_templates()
    )
    cat_counts = Counter(t["category"] for t in templates)
    tpl_payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "rules_version": RULES_VERSION,
        "templates": templates,
        "category_counts": dict(cat_counts),
    }

    (out_dir / "generic_finance_model.json").write_text(
        json.dumps(generic, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "dim_metric_alias_candidates.json").write_text(
        json.dumps(alias, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "scenario_templates_v2.json").write_text(
        json.dumps(tpl_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "scenario_templates_v2.md").write_text(
        render_templates_md(tpl_payload), encoding="utf-8")
    (out_dir / "chatbi_finance_improvements.md").write_text(
        render_improvements_md(summary, generic, alias, tpl_payload), encoding="utf-8")

    print(json.dumps({
        "ok": True,
        "out_dir": str(out_dir),
        "templates": len(templates),
        "categories": dict(cat_counts),
        "alias_candidates": alias["total_candidates"],
        "alias_mapped": alias["mapped_seed"],
        "alias_pending": alias["candidate_manual_review"],
        "sample_counts": generic["sample_counts_by_source"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
