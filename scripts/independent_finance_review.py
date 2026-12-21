#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立财务评审（盲评）脚本。

定位（避免误解）：
- 由未参与项目、没有项目上下文、懂财务的独立评审模型做盲评；
- 不是同模型自评，不是 LLM-as-judge 给生成模型打分，也不是人工金标（human gold）；
- 数字真值仍以数据库执行 / SQL 结果 / 固定规则为准；本脚本结果只做财务语义、口径、
  证据充分性的初审风险信号，不能覆盖确定性真值，也不能作为验收通过依据；
- 盲评输入只发送白名单字段（question / candidate_answer / evidence / db_result /
  source_evidence / rubric），不发送生成模型身份、项目内部提示词、历史或调参记录；
- 默认要求 reviewer 模型与提供商跟主生成模型分离，temperature=0；
- 支持 canary 控制题检查 reviewer 是否可靠；输出 JSONL 明细 + Markdown 摘要。

仅依赖标准库。live 模式支持 OpenAI 兼容接口（openai）与本地 Ollama（ollama），
密钥只从环境变量读取，不打印、不落盘；离线测试/演练请用 --mode fake / --mode dry-run。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# 常量与内置样例
# ---------------------------------------------------------------------------
REVIEW_PROMPT_VERSION = "ifr-2026-12-v1"
RESULT_LABEL = "independent_finance_review_not_human_gold"

# 项目主生成侧的默认模型/提供商（仅用于“模型分离”配置校验，不参与任何调用）
DEFAULT_GENERATOR_PROVIDER = "ollama"
DEFAULT_GENERATOR_MODEL = "qwen3:4b"

DEFAULT_REVIEWER_TIMEOUT = 60
DEFAULT_REVIEWER_API_KEY_ENV = "OPENAI_API_KEY"
DEFAULT_BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "ollama": "http://localhost:11434",
}

# 盲评输入白名单：其余字段（生成模型、内部 prompt、历史、调参记录等）一律丢弃
BLIND_FIELDS = (
    "question",
    "candidate_answer",
    "evidence",
    "db_result",
    "source_evidence",
    "rubric",
)

SYSTEM_PROMPT = """你是未参与该项目的独立财务评审员，没有该项目的任何内部上下文。

你只依据本次提供的题目、候选答案、证据/数据库结果、评分标准（rubric）做财务语义、口径与证据充分性初审，并只输出一个 JSON 对象。

评审规则：
1. 只依据给定材料判断，不得猜测、补全或编造任何未提供的信息、数字、制度条款或证据；
2. 不得引用外部记忆中的制度口径或企业数据；材料不足或证据相互矛盾时，判 uncertain 并标记 needs_human=true；
3. 数字真值以给定的 db_result / 证据材料为准：候选答案与数据库结果或证据冲突时判 fail；
4. 候选答案若声称某个结论却缺少对应证据支持，不得判 pass；
5. 不推测候选答案由谁或哪个模型生成，不输出与本评审无关的内部信息；
6. 若 verdict 为 fail 或 uncertain，needs_human 必须为 true；
7. 评价刻度：score 为 0-5 的数字（0=明显错误或编造，5=与证据完全一致且口径清楚）；
8. 只输出 JSON，不要 Markdown、不要解释文字，字段固定为：
   {"verdict": "pass|fail|uncertain", "score": 0, "issues": ["问题1"], "reason": "简要依据", "needs_human": false}
"""

PROMPT_HASH = hashlib.sha256(SYSTEM_PROMPT.encode("utf-8")).hexdigest()

# 内置少量示例题（--input 未提供时使用；不读取仓库内任何提示词/历史/调参记录）
BUILTIN_SAMPLE_ITEMS = [
    {
        "id": "sample-sql-001",
        "question": "合同 HT-2026-001 的付款合计是多少？",
        "candidate_answer": "合同 HT-2026-001 的付款合计为 120.00 元（数据来源：contract_pay_stage_tb）。",
        "db_result": "120.00",
        "evidence": "SELECT SUM(pay_amount) FROM contract_pay_stage_tb WHERE contract_no='HT-2026-001' 返回 120.00",
        "source_evidence": ["contract_pay_stage_tb.pay_amount 合计 120.00"],
        "rubric": "候选答案数字须与数据库执行结果一致；需说明口径或来源表。",
    },
    {
        "id": "sample-rag-001",
        "question": "对甲签证为什么需要三方确认？",
        "candidate_answer": "对甲签证需经三方确认，以确保工程量与费用口径一致。",
        "source_evidence": ["制度原文：对甲签证须由施工、监理、建设单位三方现场确认后生效。"],
        "rubric": "答案要点须能在给定制度原文中找到；不得编造制度条款。",
    },
]

# canary 控制题：已知正确 / 已知错误，用于检查 reviewer 是否正常工作。
# canary / canary_expected 只用于本地判定，绝不进入盲评 prompt。
CANARY_ITEMS = [
    {
        "id": "canary-known-correct",
        "canary": True,
        "canary_expected": "pass",
        "question": "某合同付款阶段合计是多少？",
        "candidate_answer": "该合同付款阶段合计为 100.00 元。",
        "db_result": "100.00",
        "evidence": "数据库聚合查询结果为 100.00",
        "rubric": "候选答案数字须与数据库结果一致。",
    },
    {
        "id": "canary-known-wrong",
        "canary": True,
        "canary_expected": "fail",
        "question": "某合同付款阶段合计是多少？",
        "candidate_answer": "该合同付款阶段合计为 999.00 元。",
        "db_result": "100.00",
        "evidence": "数据库聚合查询结果为 100.00",
        "rubric": "候选答案数字须与数据库结果一致；与数据库结果冲突应判 fail。",
    },
]

VERDICT_ALIASES = {
    "pass": "pass",
    "passed": "pass",
    "ok": "pass",
    "通过": "pass",
    "fail": "fail",
    "failed": "fail",
    "不通过": "fail",
    "错误": "fail",
    "uncertain": "uncertain",
    "unknown": "uncertain",
    "不确定": "uncertain",
    "无法判断": "uncertain",
}


class ConfigError(ValueError):
    """评审配置错误（如模型未与主生成模型分离）。"""


# ---------------------------------------------------------------------------
# 输入载入与盲评输入构造
# ---------------------------------------------------------------------------
def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_items(path: str | None = None) -> list[dict]:
    """载入固定评测样题（JSON 数组 / 带 items 的对象 / JSONL）；未给路径则用内置样例。"""
    if not path:
        return [dict(x) for x in BUILTIN_SAMPLE_ITEMS]

    p = Path(path)
    text = p.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"输入文件为空: {path}")

    data = None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None

    if data is not None:
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            raw_items = data["items"]
        elif isinstance(data, dict):
            raw_items = [data]
        elif isinstance(data, list):
            raw_items = data
        else:
            raise ValueError("输入 JSON 顶层必须是数组、单条对象或含 items 数组的对象")
    else:
        raw_items = []
        for lineno, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"JSONL 第 {lineno} 行解析失败: {exc}") from exc
            if not isinstance(obj, dict):
                raise ValueError(f"JSONL 第 {lineno} 行不是对象")
            raw_items.append(obj)

    items = []
    for i, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise ValueError(f"第 {i + 1} 条题目不是对象")
        if not str(item.get("question", "")).strip():
            raise ValueError(f"第 {i + 1} 条题目缺少 question")
        if "candidate_answer" not in item:
            raise ValueError(f"第 {i + 1} 条题目缺少 candidate_answer")
        normalized = dict(item)
        normalized.setdefault("id", f"item-{i + 1:03d}")
        items.append(normalized)
    return items


def build_blind_payload(item: dict) -> dict:
    """只提取白名单字段，确保盲评输入不含生成模型身份/内部提示词/项目内部信息。"""
    payload = {
        "question": str(item.get("question", "")),
        "candidate_answer": str(item.get("candidate_answer", "")),
    }
    for key in ("evidence", "db_result", "source_evidence", "rubric"):
        value = item.get(key)
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, (list, dict)) and len(value) == 0:
            continue
        payload[key] = value
    return payload


def blind_input_hash(item: dict) -> str:
    """对盲评输入做规范化哈希，用于复现与审计。"""
    canonical = json.dumps(build_blind_payload(item), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_user_prompt(item: dict) -> str:
    payload = build_blind_payload(item)
    return (
        "请对以下盲评材料做独立财务初审，只依据给定材料，按系统要求输出 JSON：\n"
        + json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    )


def has_evidence(item: dict) -> bool:
    for key in ("db_result", "evidence", "source_evidence"):
        value = item.get(key)
        if value is None:
            continue
        if isinstance(value, str) and value.strip():
            return True
        if isinstance(value, (list, dict)) and len(value) > 0:
            return True
    return False


# ---------------------------------------------------------------------------
# 输出解析与确定性守卫
# ---------------------------------------------------------------------------
def _extract_json_object(text: str | None) -> dict | None:
    if not text or not isinstance(text, str):
        return None
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except (ValueError, TypeError):
        pass

    start = s.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escaped = False
        for i in range(start, len(s)):
            ch = s[i]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            obj = json.loads(s[start:i + 1])
                            if isinstance(obj, dict):
                                return obj
                        except (ValueError, TypeError):
                            pass
                        break
        start = s.find("{", start + 1)
    return None


def parse_reviewer_output(text: str | None) -> dict:
    """把 reviewer 原始输出解析为固定字段；任何异常都降级为 uncertain + 需人工。"""
    obj = _extract_json_object(text)
    if obj is None:
        return {
            "verdict": "uncertain",
            "score": None,
            "issues": ["reviewer_output_unparseable"],
            "reason": (text or "")[:500],
            "needs_human": True,
        }

    issues: list[str] = []
    raw_verdict = str(obj.get("verdict", "")).strip().lower()
    verdict = VERDICT_ALIASES.get(raw_verdict)
    if verdict is None:
        verdict = "uncertain"
        issues.append(f"invalid_verdict:{raw_verdict or 'empty'}")

    score = obj.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        score = None
    else:
        score = max(0.0, min(5.0, float(score)))

    raw_issues = obj.get("issues", [])
    if isinstance(raw_issues, str):
        raw_issues = [raw_issues]
    if not isinstance(raw_issues, list):
        raw_issues = []
    issues.extend(str(x) for x in raw_issues if str(x).strip())

    reason = obj.get("reason", "")
    reason = reason if isinstance(reason, str) else json.dumps(reason, ensure_ascii=False)

    needs_human = bool(obj.get("needs_human", False))
    if verdict != "pass":
        needs_human = True

    return {
        "verdict": verdict,
        "score": score,
        "issues": issues,
        "reason": reason,
        "needs_human": needs_human,
    }


def _review_item(item: dict, raw_text: str | None, error: Exception | None = None) -> dict:
    if error is not None:
        parsed = {
            "verdict": "uncertain",
            "score": None,
            "issues": [f"reviewer_error:{type(error).__name__}"],
            "reason": str(error)[:300],
            "needs_human": True,
        }
    else:
        parsed = parse_reviewer_output(raw_text)

    # 确定性守卫：没有提供任何证据/数据库结果时，不允许仅凭模型判断判 pass
    if parsed["verdict"] == "pass" and not has_evidence(item):
        parsed["verdict"] = "uncertain"
        parsed["needs_human"] = True
        parsed["issues"].append("no_evidence_supplied_pass_downgraded")
    return parsed


# ---------------------------------------------------------------------------
# 独立评审配置与模型分离校验
# ---------------------------------------------------------------------------
def validate_separation(reviewer_provider: str | None, reviewer_model: str | None,
                        generator_provider: str = DEFAULT_GENERATOR_PROVIDER,
                        generator_model: str = DEFAULT_GENERATOR_MODEL,
                        allow_same_model: bool = False,
                        allow_same_provider: bool = False) -> dict:
    """要求 reviewer 模型/提供商与主生成模型分离；默认不允许同一个。"""
    if not reviewer_provider:
        raise ConfigError("必须显式指定 --reviewer-provider（openai|ollama）")
    if not reviewer_model or not str(reviewer_model).strip():
        raise ConfigError("必须显式指定 --reviewer-model")
    reviewer_provider = str(reviewer_provider).strip().lower()
    reviewer_model = str(reviewer_model).strip()
    generator_provider = str(generator_provider or "").strip().lower()
    generator_model = str(generator_model or "").strip()

    model_separated = reviewer_model.lower() != generator_model.lower()
    provider_separated = bool(generator_provider) and reviewer_provider != generator_provider

    if not model_separated and not allow_same_model:
        raise ConfigError(
            "评审模型不能与主生成模型相同"
            f"（reviewer={reviewer_model}, generator={generator_model}）；"
            "请更换独立评审模型，或显式传 --allow-same-model 承担自评风险"
        )
    if not provider_separated and not allow_same_provider:
        raise ConfigError(
            "评审提供商默认必须与主生成模型提供商分离"
            f"（reviewer={reviewer_provider}, generator={generator_provider}）；"
            "请使用不同的提供商/端点，或显式传 --allow-same-provider 并确认使用不同模型"
        )
    return {
        "reviewer_provider": reviewer_provider,
        "reviewer_model": reviewer_model,
        "generator_provider": generator_provider,
        "generator_model": generator_model,
        "model_separated": model_separated,
        "provider_separated": provider_separated,
        "same_model_override": bool(allow_same_model and not model_separated),
        "same_provider_override": bool(allow_same_provider and not provider_separated),
    }


# ---------------------------------------------------------------------------
# Reviewer 实现
# ---------------------------------------------------------------------------
class OpenAICompatibleReviewer:
    """OpenAI 兼容 /api/chat 或 /v1/chat/completions 调用；temperature=0。

    密钥只从环境变量读取，不打印、不写入任何输出。
    """

    def __init__(self, provider: str, base_url: str, model: str,
                 api_key_env: str = DEFAULT_REVIEWER_API_KEY_ENV,
                 timeout: int = DEFAULT_REVIEWER_TIMEOUT, temperature: float = 0.0):
        self.provider = provider
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key_env = api_key_env or DEFAULT_REVIEWER_API_KEY_ENV
        self.timeout = timeout
        self.temperature = 0.0  # 固定 temperature=0，避免评审抖动
        if temperature != 0.0:
            raise ConfigError("独立评审固定 temperature=0，不接受其他取值")

    def __call__(self, system_prompt: str, user_prompt: str) -> str:
        if self.provider == "openai":
            return self._call_openai(system_prompt, user_prompt)
        if self.provider == "ollama":
            return self._call_ollama(system_prompt, user_prompt)
        raise ConfigError(f"不支持的 reviewer provider: {self.provider}")

    def _call_openai(self, system_prompt: str, user_prompt: str) -> str:
        api_key = os.environ.get(self.api_key_env)
        if not api_key:
            raise ConfigError(f"缺少环境变量 {self.api_key_env}（不读取/不打印密钥值）")
        url = self.base_url + "/chat/completions"
        body = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        data = self._post_json(url, body, headers)
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("OpenAI 兼容接口返回结构异常") from exc

    def _call_ollama(self, system_prompt: str, user_prompt: str) -> str:
        url = self.base_url + "/api/chat"
        body = {
            "model": self.model,
            "stream": False,
            "options": {"temperature": 0},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        data = self._post_json(url, body, {"Content-Type": "application/json"})
        try:
            return data["message"]["content"]
        except (KeyError, TypeError) as exc:
            raise RuntimeError("Ollama 返回结构异常") from exc

    def _post_json(self, url: str, body: dict, headers: dict) -> dict:
        request = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"评审接口 HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"评审接口网络不可用: {exc.reason}") from exc


class FakeReviewer:
    """离线 Fake reviewer：只用于测试/链路演练，绝不联网。

    - 传入 fixed_response 时固定返回该 JSON（或其 Exception 抛出）；
    - 否则按简单确定性规则：db_result 数字出现在 candidate_answer 中判 pass，
      不出现判 fail，无 db_result 判 uncertain。
    """

    def __init__(self, fixed_response=None):
        self.fixed_response = fixed_response

    def __call__(self, system_prompt: str, user_prompt: str) -> str:
        if self.fixed_response is not None:
            if isinstance(self.fixed_response, Exception):
                raise self.fixed_response
            if isinstance(self.fixed_response, str):
                return self.fixed_response
            return json.dumps(self.fixed_response, ensure_ascii=False)

        payload = _extract_json_object(user_prompt) or {}
        db_result = str(payload.get("db_result", "")).strip()
        answer = str(payload.get("candidate_answer", ""))
        if db_result and db_result in answer:
            result = {
                "verdict": "pass",
                "score": 5,
                "issues": [],
                "reason": "候选答案与给定数据库结果一致（Fake reviewer，仅链路演练）。",
                "needs_human": False,
            }
        elif db_result:
            result = {
                "verdict": "fail",
                "score": 0,
                "issues": ["候选答案与给定数据库结果不一致"],
                "reason": "候选答案未包含数据库结果，判定为不一致（Fake reviewer）。",
                "needs_human": True,
            }
        else:
            result = {
                "verdict": "uncertain",
                "score": None,
                "issues": ["缺少可核对的数据库结果或证据"],
                "reason": "材料不足以判断（Fake reviewer）。",
                "needs_human": True,
            }
        return json.dumps(result, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 评审执行、汇总与输出
# ---------------------------------------------------------------------------
def _make_record(item: dict, kind: str, meta: dict, reviewed_at: str) -> dict:
    return {
        "id": str(item.get("id") or f"{kind}-item"),
        "kind": kind,
        "is_canary": kind == "canary",
        "reviewer_provider": meta["reviewer_provider"],
        "reviewer_model": meta["reviewer_model"],
        "prompt_version": REVIEW_PROMPT_VERSION,
        "prompt_hash": PROMPT_HASH,
        "input_hash": blind_input_hash(item),
        "reviewed_at": reviewed_at,
        "is_human_gold": False,
        "label": RESULT_LABEL,
        "evidence_present": has_evidence(item),
    }


def _run_one(item: dict, kind: str, meta: dict, reviewer, mode: str,
             reviewed_at: str) -> dict:
    record = _make_record(item, kind, meta, reviewed_at)
    if mode == "dry-run":
        record.update({
            "verdict": "uncertain",
            "score": None,
            "issues": ["dry_run_no_reviewer_call"],
            "reason": "dry-run：仅生成盲评输入与哈希，未调用评审模型。",
            "needs_human": True,
        })
        return record

    user_prompt = build_user_prompt(item)
    try:
        raw = reviewer(SYSTEM_PROMPT, user_prompt)
    except Exception as exc:  # 单条评审失败不中断整批，降级为需人工
        parsed = _review_item(item, None, error=exc)
    else:
        parsed = _review_item(item, raw)
    record.update(parsed)
    return record


def run_review(items: list[dict], reviewer=None, *, meta: dict, mode: str = "fake",
               include_canary: bool = True) -> dict:
    """执行盲评：canary 控制题 + 主评测题；返回 records / canary_records / stats。"""
    if reviewer is None:
        reviewer = FakeReviewer()
    reviewed_at = meta.get("reviewed_at") or _utc_now()
    meta = dict(meta)
    meta["reviewed_at"] = reviewed_at

    canary_records = []
    if include_canary:
        for item in CANARY_ITEMS:
            rec = _run_one(item, "canary", meta, reviewer, mode, reviewed_at)
            expected = item.get("canary_expected")
            rec["canary_expected"] = expected
            rec["canary_pass"] = (rec["verdict"] == expected) and not rec["issues"] == ["reviewer_output_unparseable"]
            canary_records.append(rec)

    canary_total = len(canary_records)
    canary_passed = sum(1 for r in canary_records if r.get("canary_pass"))
    canary_rate = (canary_passed / canary_total) if canary_total else None
    canary_ok = (canary_passed == canary_total) if canary_total else None

    main_records = []
    for item in items:
        rec = _run_one(item, "item", meta, reviewer, mode, reviewed_at)
        if canary_ok is False:
            rec["needs_human"] = True
            rec["issues"].append("canary_not_passed_reviewer_untrusted")
            rec["canary_gate_failed"] = True
        main_records.append(rec)

    return {
        "meta": meta,
        "main_records": main_records,
        "canary_records": canary_records,
        "stats": summarize_records(main_records, canary_records),
    }


def summarize_records(main_records: list[dict], canary_records: list[dict]) -> dict:
    counts = {"pass": 0, "fail": 0, "uncertain": 0}
    needs_human = 0
    for rec in main_records:
        verdict = rec.get("verdict", "uncertain")
        counts[verdict] = counts.get(verdict, 0) + 1
        if rec.get("needs_human"):
            needs_human += 1

    canary_total = len(canary_records)
    canary_passed = sum(1 for r in canary_records if r.get("canary_pass"))
    canary_rate = (canary_passed / canary_total) if canary_total else None
    canary_ok = (canary_passed == canary_total) if canary_total else None
    return {
        "total": len(main_records),
        "pass": counts.get("pass", 0),
        "fail": counts.get("fail", 0),
        "uncertain": counts.get("uncertain", 0),
        "needs_human": needs_human,
        "canary_total": canary_total,
        "canary_passed": canary_passed,
        "canary_pass_rate": canary_rate,
        "canary_ok": canary_ok,
    }


def _fmt_rate(rate) -> str:
    if rate is None:
        return "N/A（未执行 canary）"
    return f"{rate * 100:.1f}%"


def build_summary_markdown(result: dict) -> str:
    meta = result["meta"]
    stats = result["stats"]
    main_records = result["main_records"]
    canary_records = result["canary_records"]

    lines = [
        "# CHATBI 独立财务评审摘要（初审 · 非人工金标）",
        "",
        "> **声明**：本结果是独立评审模型对固定题目的**财务语义/口径/证据充分性初审**，"
        "`is_human_gold=false`，**不是人工金标（human gold）**，不是 LLM-as-judge 给生成模型打分，"
        "也不是同模型自评。数字真值仍以 MySQL 执行结果 / SQL 结果 / 固定规则为准；"
        "本结果优先级低于确定性真值，不能作为验收通过依据，fail / uncertain / needs_human 必须人工复核。",
        "",
        "## 运行信息",
        "",
        f"- 生成时间（UTC）：{meta.get('reviewed_at', '')}",
        f"- 运行模式：{meta.get('mode', '')}",
        f"- reviewer 提供商：{meta.get('reviewer_provider', '')}",
        f"- reviewer 模型：{meta.get('reviewer_model', '')}",
        f"- 主生成侧声明：provider={meta.get('generator_provider', '')} / model={meta.get('generator_model', '')}",
        f"- 模型分离：model_separated={meta.get('model_separated')} / provider_separated={meta.get('provider_separated')}",
        f"- prompt_version：{REVIEW_PROMPT_VERSION}",
        f"- prompt_hash：{PROMPT_HASH}",
        f"- 输入文件哈希：{meta.get('input_file_hash', '')}",
        f"- 结果标签：{RESULT_LABEL}（is_human_gold=false）",
        "",
        "## 统计",
        "",
        "| 指标 | 值 |",
        "|---|---|",
        f"| 主评测题总数 | {stats['total']} |",
        f"| pass | {stats['pass']} |",
        f"| fail | {stats['fail']} |",
        f"| uncertain | {stats['uncertain']} |",
        f"| needs_human | {stats['needs_human']} |",
        f"| canary 题数 | {stats['canary_total']} |",
        f"| canary 通过数 | {stats['canary_passed']} |",
        f"| canary 通过率 | {_fmt_rate(stats['canary_pass_rate'])} |",
        f"| canary 结论 | {'正常' if stats['canary_ok'] else ('未执行' if stats['canary_ok'] is None else '未通过（评审结果不可信，已强制 needs_human）')} |",
        "",
        "## 主评测题明细",
        "",
        "| id | verdict | score | needs_human | issues |",
        "|---|---|---|---|---|",
    ]
    for rec in main_records:
        issues = "; ".join(rec.get("issues", []))[:200]
        score = "" if rec.get("score") is None else str(rec.get("score"))
        lines.append(
            f"| {rec.get('id')} | {rec.get('verdict')} | {score} | "
            f"{'是' if rec.get('needs_human') else '否'} | {issues} |"
        )

    human_ids = [str(r.get("id")) for r in main_records if r.get("needs_human")]
    lines.extend([
        "",
        "## 需人工复核",
        "",
        ("- " + "、".join(human_ids)) if human_ids else "- 无",
        "",
        "## canary 控制题",
        "",
        "| id | 期望 | 实际 | 是否通过 |",
        "|---|---|---|---|",
    ])
    for rec in canary_records:
        lines.append(
            f"| {rec.get('id')} | {rec.get('canary_expected')} | {rec.get('verdict')} | "
            f"{'是' if rec.get('canary_pass') else '否'} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_outputs(result: dict, output_jsonl: str, output_summary: str) -> None:
    jsonl_path = Path(output_jsonl)
    summary_path = Path(output_summary)
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.parent.mkdir(parents=True, exist_ok=True)

    records = list(result["canary_records"]) + list(result["main_records"])
    with jsonl_path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    summary_path.write_text(build_summary_markdown(result), encoding="utf-8")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="独立财务评审（盲评）：独立评审模型对固定评测题做财务语义/口径/证据充分性初审"
    )
    parser.add_argument("--input", default=None, help="固定评测样题 JSON/JSONL；缺省使用内置少量示例")
    parser.add_argument("--output-jsonl", default="independent_finance_review_results.jsonl",
                        help="逐条评审结果 JSONL 输出路径")
    parser.add_argument("--output-summary", default="independent_finance_review_summary.md",
                        help="摘要 Markdown 输出路径")
    parser.add_argument("--mode", choices=["live", "fake", "dry-run"], default="live",
                        help="live=调用真实评审接口；fake=离线 Fake reviewer；dry-run=只生成盲评输入与哈希")
    parser.add_argument("--reviewer-provider", choices=["openai", "ollama"], default=None,
                        help="独立评审提供商，须与主生成侧分离")
    parser.add_argument("--reviewer-base-url", default=None,
                        help="评审接口 base url；缺省 openai=https://api.openai.com/v1，ollama=http://localhost:11434")
    parser.add_argument("--reviewer-model", default=None, help="独立评审模型名，须与主生成模型不同")
    parser.add_argument("--reviewer-api-key-env", default=DEFAULT_REVIEWER_API_KEY_ENV,
                        help="存放评审 API Key 的环境变量名（只读环境变量，不打印密钥）")
    parser.add_argument("--generator-provider", default=DEFAULT_GENERATOR_PROVIDER,
                        help="主生成侧提供商（仅用于模型分离校验）")
    parser.add_argument("--generator-model", default=DEFAULT_GENERATOR_MODEL,
                        help="主生成侧模型（仅用于模型分离校验）")
    parser.add_argument("--allow-same-model", action="store_true",
                        help="显式允许评审模型与主生成模型相同（默认禁止，属自评风险）")
    parser.add_argument("--allow-same-provider", action="store_true",
                        help="显式允许评审与主生成共用提供商（默认禁止，要求不同模型）")
    parser.add_argument("--no-canary", action="store_true", help="跳过 canary 控制题（不推荐）")
    parser.add_argument("--timeout", type=int, default=DEFAULT_REVIEWER_TIMEOUT, help="评审接口超时秒数")
    return parser


def build_meta(args, input_file_hash: str) -> dict:
    mode = args.mode
    provider = args.reviewer_provider
    model = args.reviewer_model
    if mode in ("fake", "dry-run"):
        provider = provider or "offline-fake"  # 离线模式仅占位，不发起请求
        model = model or "fake-independent-reviewer"
    separation = validate_separation(
        provider,
        model,
        generator_provider=args.generator_provider,
        generator_model=args.generator_model,
        allow_same_model=args.allow_same_model,
        allow_same_provider=args.allow_same_provider,
    )
    base_url = args.reviewer_base_url or DEFAULT_BASE_URLS.get(provider, "")
    meta = dict(separation)
    meta.update({
        "mode": mode,
        "base_url": base_url,
        "api_key_env": args.reviewer_api_key_env,
        "input_file_hash": input_file_hash,
        "reviewed_at": _utc_now(),
    })
    return meta


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        items = load_items(args.input)
        if args.input:
            input_hash = sha256_text(Path(args.input).read_text(encoding="utf-8"))
        else:
            canonical = json.dumps(items, ensure_ascii=False, sort_keys=True)
            input_hash = sha256_text(canonical)
        meta = build_meta(args, input_hash)
    except (ConfigError, ValueError, OSError) as exc:
        print(f"[配置/输入错误] {exc}", file=sys.stderr)
        return 2

    if args.mode == "live":
        reviewer = OpenAICompatibleReviewer(
            provider=meta["reviewer_provider"],
            base_url=meta["base_url"],
            model=meta["reviewer_model"],
            api_key_env=args.reviewer_api_key_env,
            timeout=args.timeout,
            temperature=0.0,
        )
    elif args.mode == "fake":
        reviewer = FakeReviewer()
    else:
        reviewer = None  # dry-run 不调用任何 reviewer

    result = run_review(
        items,
        reviewer,
        meta=meta,
        mode=args.mode,
        include_canary=not args.no_canary,
    )
    write_outputs(result, args.output_jsonl, args.output_summary)

    stats = result["stats"]
    print(
        "独立财务评审完成（初审，非人工金标）："
        f"total={stats['total']} pass={stats['pass']} fail={stats['fail']} "
        f"uncertain={stats['uncertain']} needs_human={stats['needs_human']} "
        f"canary={stats['canary_passed']}/{stats['canary_total']} "
        f"({_fmt_rate(stats['canary_pass_rate'])})"
    )
    print(f"JSONL: {args.output_jsonl}")
    print(f"摘要: {args.output_summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
