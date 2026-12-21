# -*- coding: utf-8 -*-
"""RAG 内容增长边界测试：来源白名单 / 明细拒绝 / 长度限制 / 上下文预算 /
语料 diff → 受影响检索评测题 / CLI 校验。"""
import json
import subprocess
import sys
from pathlib import Path

import rag_policy
from rag_corpus import CORPUS

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_rag_ingest.py"


def test_current_corpus_passes_policy():
    report = rag_policy.validate_corpus(CORPUS)
    assert report["ok"], report["violations"]
    assert report["count"] == len(CORPUS) == 118
    assert report["per_domain"] == {"财务制度": 33, "项目云手册": 85}
    assert set(report["per_source"]).issubset(set(rag_policy.ALLOWED_SOURCES))


def test_rejects_raw_detail_and_bad_chunks():
    ok = {"text": "付款核心原则是先票后付，付款前须取得合规发票。", "source": "57号口径", "topic": "付款"}
    assert rag_policy.validate_chunk(ok) == []

    cases = [
        {"text": "x" * 50, "source": "sec_fsds_clean", "topic": "revenue"},          # 原始数据来源
        {"text": "x" * 50, "source": "usaspending_contracts", "topic": "contract"},
        {"text": "x" * 50, "source": "自造来源", "topic": "背景"},                    # 不在白名单
        {"text": "太短", "source": "57号口径", "topic": "签证"},                      # 过短
        {"text": "长" * (rag_policy.MAX_CHUNK_CHARS + 1), "source": "57号口径", "topic": "签证"},
        {"text": "a\tb\tc\t这是一行制表符分隔的原始明细数据", "source": "57号口径", "topic": "签证"},
        {"text": "一段正常长度以上的知识文本内容。", "source": "57号口径"},           # 缺 topic
        {"text": "一段正常长度以上的知识文本内容。", "topic": "签证"},               # 缺 source
        {"text": "一段正常长度以上的知识文本内容。", "source": "57号口径", "topic": "签证",
         "source_row_hash": "a" * 64, "idempotency_key": "k"},                    # 明细元数据
    ]
    for bad in cases:
        errs = rag_policy.validate_chunk(bad)
        assert errs, f"未拦截: {bad}"

    report = rag_policy.validate_corpus([ok, cases[0]])
    assert report["ok"] is False
    assert len(report["violations"]) == 1
    assert report["violations"][0]["index"] == 1


def test_context_budget_is_bounded_by_top_k():
    chunks = ["知识块" * 20] * 4
    assert rag_policy.validate_context_budget(chunks, top_k=4) == []
    errs = rag_policy.validate_context_budget(chunks + ["多出来的一块"], top_k=4)
    assert any("top_k" in e for e in errs)
    budget = rag_policy.context_budget(4)
    assert budget == {"top_k": 4, "max_chunks": 4, "max_chars": 4 * rag_policy.MAX_CHUNK_CHARS}
    over_errs = rag_policy.validate_context_budget(
        ["x" * (rag_policy.MAX_CHUNK_CHARS + 1)] * 4, top_k=4
    )
    assert any("预算" in e for e in over_errs)
    # 库变大不改变上下文预算：预算只由 top_k 决定，与语料库总块数无关
    assert rag_policy.context_budget(4)["max_chars"] == 4 * rag_policy.MAX_CHUNK_CHARS


def test_diff_snapshots_and_eval_case_mapping():
    base = [
        {"text": "对甲签证采用三方确认：甲方、乙方、监理方共同确认合同外工程量增减。", "source": "57号口径", "topic": "签证"},
        {"text": "付款核心原则是先票后付；借款、水电费可预付。", "source": "50号调研", "topic": "付款"},
    ]
    snap0 = rag_policy.snapshot_corpus(base)
    assert rag_policy.diff_snapshots(snap0, snap0) == {
        "added": 0, "removed": 0, "affected_topics": [], "trigger_retrieval_eval": False,
    }

    new = base + [{"text": "新增知识块：项目周报须按里程碑汇报健康度。", "source": "外部素材·项目云手册", "topic": "项目智能助理"}]
    diff = rag_policy.diff_snapshots(snap0, rag_policy.snapshot_corpus(new))
    assert diff["added"] == 1 and diff["removed"] == 0
    assert diff["trigger_retrieval_eval"] is True
    assert diff["affected_topics"] == ["项目智能助理"]

    cases = [
        ("智能项目周报能自动做什么？", ["项目智能助理"]),
        ("对甲签证为什么要三方确认？", ["签证"]),
    ]
    matched = rag_policy.affected_eval_cases(diff["affected_topics"], cases)
    assert matched == [("智能项目周报能自动做什么？", ["项目智能助理"])]
    assert rag_policy.affected_eval_cases([], cases) == []


def test_cli_validates_and_reports_affected_eval_cases(tmp_path):
    snap = tmp_path / "rag_snapshot.json"
    r1 = subprocess.run(
        [sys.executable, str(SCRIPT), "--snapshot-out", str(snap)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    assert r1.returncode == 0, r1.stdout + r1.stderr
    assert "[check_rag_ingest] PASS" in r1.stdout
    assert "chunks=118" in r1.stdout

    r2 = subprocess.run(
        [sys.executable, str(SCRIPT), "--prev-snapshot", str(snap)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    assert r2.returncode == 0
    assert "新增 0 / 移除 0" in r2.stdout
    assert "需重跑检索评测=False" in r2.stdout

    # 人为从旧快照删掉 topic=签证 的块 → 当前语料相对它“新增”签证主题
    data = json.loads(snap.read_text(encoding="utf-8"))
    data = [x for x in data if x["topic"] != "签证"]
    snap.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    r3 = subprocess.run(
        [sys.executable, str(SCRIPT), "--prev-snapshot", str(snap), "--json"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    assert r3.returncode == 0, r3.stdout + r3.stderr
    out = json.loads(r3.stdout)
    assert out["diff"]["added"] == 2 and out["diff"]["removed"] == 0
    assert "签证" in out["diff"]["affected_topics"]
    assert any("签证" in c["question"] for c in out["affected_eval_cases"])
