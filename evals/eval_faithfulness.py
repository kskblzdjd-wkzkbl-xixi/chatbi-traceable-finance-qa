# -*- coding: utf-8 -*-
"""语义忠实度（faithfulness）评测：回答中的断言是否被引用证据支持。

与 eval_hallucination.py 的区别：
  - eval_hallucination 是整条链路压力集（拒答/数字落地），判分是规则；
  - 本模块只做离线评测：读取样本（question / answer / sources 证据片段），
    用独立 judge LLM 拆 claim 并逐条判 supported / unsupported / uncertain，
    语义分数与启发式指标分开报告，不把规则命中当语义忠实度。

独立 judge 配置（不默认复用被测生成模型/来源）：
  FAITHFULNESS_JUDGE_PROVIDER   openai | ollama（默认 openai）
  FAITHFULNESS_JUDGE_MODEL      必填；未配置则跳过语义 judge
  FAITHFULNESS_JUDGE_BASE_URL   可选；openai 回退 settings.OPENAI_BASE_URL，ollama 回退 settings.OLLAMA_URL
  FAITHFULNESS_JUDGE_API_KEY    可选；openai 未配时回退 OPENAI_API_KEY（只从环境读取，不打印）
  FAITHFULNESS_JUDGE_TIMEOUT    默认 120s

无模型/无 Key：逐条记录 status='skipped'，报告明确写“未执行语义 judge”，
semantic_faithfulness_score=None，绝不伪造分数。确定性兜底指标（证据句重叠/数字落地）
始终单独输出，并明确标注为启发式（heuristic），不与语义分数混淆。

用法：
  python eval_faithfulness.py --samples samples.jsonl
  python eval_faithfulness.py --samples samples.json \\
      --report eval_faithfulness_report.txt --json eval_faithfulness_report.json
"""
from __future__ import annotations


import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter

sys.stdout.reconfigure(encoding='utf-8')

MODULE_VERSION = 'faithfulness-eval-v1'
LABELS = ('supported', 'unsupported', 'uncertain')
DEFAULT_OLLAMA_URL = 'http://127.0.0.1:11434'

JUDGE_SYSTEM_PROMPT = """你是独立的语义忠实度（faithfulness）评审模型。
你的唯一职责：只根据给定的【证据】片段，判断【回答】中的原子事实断言是否被证据支持。
独立性要求：
1. 不得使用证据之外的外部知识，不得因回答来源/语气/格式而偏袒；
2. 证据没有写到的内容不能判定为 supported；
3. 与证据矛盾，或证据中完全没有依据 → unsupported；
4. 证据不足、表述含糊、无法确认支持或不支持 → uncertain；
5. 忽略【参考来源】尾注、客套话、纯引用标记，只评审可验证的事实断言。

把【回答】拆成原子断言，逐条标注 label：
- supported：证据原文或等价表述明确支持
- unsupported：与证据矛盾，或证据中没有任何依据
- uncertain：证据不足以确认

只输出一个 JSON 对象，不要 markdown 代码块、不要额外解释文字。格式：
{"claims":[{"claim":"原子断言原文","label":"supported|unsupported|uncertain","reason":"依据证据编号或简短理由"}]}
如果回答没有任何可验证断言，输出 {"claims": []}。
"""

_LABEL_ALIASES = {
    'supported': 'supported', 'support': 'supported', 'supports': 'supported',
    'entailed': 'supported', 'true': 'supported', '支持': 'supported', '有依据': 'supported',
    'unsupported': 'unsupported', 'not_supported': 'unsupported', 'notsupported': 'unsupported',
    'contradicted': 'unsupported', 'false': 'unsupported', '不支持': 'unsupported',
    '无依据': 'unsupported', '矛盾': 'unsupported', 'unfaithful': 'unsupported',
    'uncertain': 'uncertain', 'unknown': 'uncertain', 'insufficient_evidence': 'uncertain',
    'insufficient': 'uncertain', '不确定': 'uncertain', '无法确认': 'uncertain',
}


# ---------------------------------------------------------------------------
# 样本读取与规范化
# ---------------------------------------------------------------------------
def normalize_sample(raw, index: int = 0) -> dict:
    """规范化为 {id, question, answer, sources:[{text,topic,source}]}"""
    raw = raw or {}
    sources_raw = raw.get('sources')
    if sources_raw is None:
        sources_raw = raw.get('evidence')
    if sources_raw is None:
        sources_raw = raw.get('contexts')
    if sources_raw is None:
        sources_raw = raw.get('context')
    if sources_raw is None:
        sources_raw = []
    if isinstance(sources_raw, str):
        sources_raw = [{'text': sources_raw}]
    sources = []
    for s in sources_raw or []:
        if isinstance(s, str):
            sources.append({'text': s, 'topic': '', 'source': ''})
        elif isinstance(s, dict):
            sources.append({
                'text': str(s.get('text') or s.get('content') or s.get('snippet') or ''),
                'topic': str(s.get('topic') or ''),
                'source': str(s.get('source') or ''),
            })
    return {
        'id': str(raw.get('id') or f'faith-{index + 1:02d}'),
        'question': str(raw.get('question') or raw.get('query') or ''),
        'answer': str(raw.get('answer') or raw.get('response') or raw.get('output') or ''),
        'sources': sources,
    }


def load_samples(path: str) -> list[dict]:
    """读取 JSON（数组/对象）或 JSONL 样本文件"""
    with open(path, encoding='utf-8-sig') as f:
        content = f.read().strip()
    if not content:
        return []
    raw_items = None
    if str(path).lower().endswith('.jsonl'):
        raw_items = [json.loads(line) for line in content.splitlines() if line.strip()]
    else:
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            raw_items = [json.loads(line) for line in content.splitlines() if line.strip()]
        else:
            if isinstance(data, dict):
                raw_items = data.get('samples') or data.get('items') or [data]
            else:
                raw_items = list(data)
    return [normalize_sample(x, i) for i, x in enumerate(raw_items)]


def evidence_text(sample: dict) -> str:
    return '\n'.join(str(s.get('text') or '') for s in (sample.get('sources') or [])
                     if s.get('text'))


def _strip_source_footer(text: str) -> str:
    """去掉回答尾部的【参考来源】标注，避免把来源标签当事实断言"""
    return re.sub(r'\s*【参考来源】.*$', '', str(text or ''), flags=re.S).strip()


# ---------------------------------------------------------------------------
# 确定性启发式兜底指标（明确非语义分数）
# ---------------------------------------------------------------------------
_NUM_RE = re.compile(r'-?\d+(?:,\d{3})*(?:\.\d+)?')
_SENT_SPLIT_RE = re.compile(r'[。！？；;\n]+')
_HEURISTIC_NOTE = '确定性启发式指标，仅作离线兜底参考，不等价于语义 faithfulness 分数'


def _norm_nums(text: str) -> set:
    out = set()
    for m in _NUM_RE.finditer(str(text or '')):
        raw = m.group(0).replace(',', '')
        try:
            out.add('%g' % float(raw))
        except ValueError:
            pass
    return out


def _answer_numbers(text: str) -> list[str]:
    out = []
    for m in _NUM_RE.finditer(str(text or '')):
        raw = m.group(0).replace(',', '')
        if raw not in out:
            out.append(raw)
    return out


def _bigrams(text: str) -> set:
    norm = re.sub(r'[\s\W_]+', '', str(text or ''))
    if len(norm) <= 1:
        return {norm} if norm else set()
    return {norm[i:i + 2] for i in range(len(norm) - 1)}


def heuristic_metrics(sample: dict) -> dict:
    """确定性兜底指标：证据句覆盖率（字符二元组重叠近似）+ 数字落地校验。
    结果始终带 heuristic=True 和说明，避免与语义 judge 分数混淆。"""
    sample = normalize_sample(sample)
    answer = _strip_source_footer(sample.get('answer', ''))
    evidence = evidence_text(sample)
    ans_sents = [s.strip() for s in _SENT_SPLIT_RE.split(answer) if s.strip()]
    ev_sents = [s.strip() for s in _SENT_SPLIT_RE.split(evidence) if s.strip()]
    ev_bigrams = [_bigrams(s) for s in ev_sents] or [set()]
    covered = 0
    for sent in ans_sents:
        ab = _bigrams(sent)
        if not ab:
            continue
        best = max((len(ab & eb) / len(ab) for eb in ev_bigrams), default=0.0)
        if best >= 0.5:
            covered += 1
    allowed = _norm_nums(evidence)
    nums = _answer_numbers(answer)
    bad = []
    seen_bad = set()
    for n in nums:
        key = '%g' % float(n)
        if key not in allowed and key not in seen_bad:
            seen_bad.add(key)
            bad.append(n)
    return {
        'heuristic': True,
        'note': _HEURISTIC_NOTE,
        'answer_sentence_count': len(ans_sents),
        'evidence_sentence_count': len(ev_sents),
        'sentence_overlap_ratio': round(covered / len(ans_sents), 4) if ans_sents else None,
        'answer_numbers': nums,
        'ungrounded_numbers': bad,
        'numeric_grounding_rate': round((len(nums) - len(bad)) / len(nums), 4) if nums else None,
    }


# ---------------------------------------------------------------------------
# 独立 judge prompt / 输出解析
# ---------------------------------------------------------------------------
def build_judge_prompt(sample: dict) -> str:
    sample = normalize_sample(sample)
    ev_lines = []
    for i, s in enumerate(sample.get('sources') or [], 1):
        meta = ' / '.join(x for x in (s.get('topic'), s.get('source')) if x)
        head = f'[证据{i}' + (f' {meta}' if meta else '') + ']'
        ev_lines.append(f'{head} {s.get("text", "")}')
    if not ev_lines:
        ev_lines = ['（无证据片段）']
    return (
        f'【问题】{sample.get("question", "")}\n'
        '【证据】\n' + '\n'.join(ev_lines) + '\n'
        f'【回答】\n{_strip_source_footer(sample.get("answer", ""))}\n\n'
        '请严格按系统要求只输出 JSON：'
        '{"claims":[{"claim":"...","label":"supported|unsupported|uncertain","reason":"..."}]}'
    )


def normalize_label(value) -> str | None:
    s = str(value or '').strip().lower().replace('-', '_').replace(' ', '_')
    return _LABEL_ALIASES.get(s)


def _extract_json_object(raw):
    if isinstance(raw, dict):
        return raw, None
    if raw is None:
        return None, 'judge 输出为空'
    text = str(raw).strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text, flags=re.I)
        text = re.sub(r'\s*```$', '', text)
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj, None
        return None, '顶层不是 JSON 对象'
    except Exception:
        pass
    start, end = text.find('{'), text.rfind('}')
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            if isinstance(obj, dict):
                return obj, None
            return None, '顶层不是 JSON 对象'
        except Exception as e:
            return None, f'JSON 解析失败: {type(e).__name__}'
    return None, '未找到 JSON 对象'


def _empty_semantic(parse_error: str) -> dict:
    return {
        'parse_error': parse_error,
        'claims': [],
        'label_counts': {k: 0 for k in LABELS},
        'total_claims': 0,
        'supported_rate': None,
        'unsupported_rate': None,
        'uncertain_rate': None,
        'sample_verdict': 'parse_error',
        'unknown_labels': [],
    }


def _sample_verdict(counts: dict, total: int) -> str:
    if total == 0:
        return 'no_claims'
    if counts.get('unsupported', 0) > 0:
        return 'unfaithful'
    if counts.get('uncertain', 0) > 0:
        return 'uncertain'
    return 'faithful'


def parse_judge_output(raw) -> dict:
    """解析 judge JSON，输出逐 claim 标签、计数与样本判定；解析失败不抛异常，返回 parse_error"""
    obj, err = _extract_json_object(raw)
    if obj is None:
        return _empty_semantic(err or '无法解析')
    claims_raw = obj.get('claims')
    if not isinstance(claims_raw, list):
        return _empty_semantic('缺少 claims 数组')
    claims = []
    counts = {k: 0 for k in LABELS}
    unknown_labels = []
    for item in claims_raw:
        if isinstance(item, str):
            text, raw_label, reason = item, '', ''
        elif isinstance(item, dict):
            text = item.get('claim') or item.get('text') or item.get('statement') or ''
            raw_label = item.get('label') if item.get('label') is not None else item.get('verdict', '')
            reason = str(item.get('reason') or '')
        else:
            continue
        label = normalize_label(raw_label)
        if label is None:
            label = 'uncertain'
            unknown_labels.append(str(raw_label))
        counts[label] += 1
        claims.append({'claim': str(text), 'label': label, 'reason': reason})
    total = len(claims)
    return {
        'parse_error': None,
        'claims': claims,
        'label_counts': counts,
        'total_claims': total,
        'supported_rate': round(counts['supported'] / total, 4) if total else None,
        'unsupported_rate': round(counts['unsupported'] / total, 4) if total else None,
        'uncertain_rate': round(counts['uncertain'] / total, 4) if total else None,
        'sample_verdict': _sample_verdict(counts, total),
        'unknown_labels': unknown_labels,
    }


# ---------------------------------------------------------------------------
# 独立 judge LLM 调用（openai 兼容 / ollama；仅标准库 HTTP）
# ---------------------------------------------------------------------------
class HttpJudge:
    """最小独立 judge HTTP 客户端：temperature=0，密钥不打印、不写入报告"""

    def __init__(self, provider: str, model: str, base_url: str,
                 api_key: str = '', timeout: int = 120):
        self.provider = provider
        self.model = model
        self.base_url = str(base_url or '').rstrip('/')
        self.api_key = api_key
        self.timeout = int(timeout)

    def __call__(self, system_prompt: str, user_prompt: str) -> str:
        if self.provider == 'openai':
            return self._call_openai(system_prompt, user_prompt)
        if self.provider == 'ollama':
            return self._call_ollama(system_prompt, user_prompt)
        raise RuntimeError(f'不支持的 judge provider: {self.provider}')

    def _post_json(self, url: str, body: dict, headers: dict) -> dict:
        req = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
            headers=headers,
            method='POST',
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f'judge 接口 HTTP {exc.code}') from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f'judge 接口网络不可用: {exc.reason}') from exc

    def _call_openai(self, system_prompt: str, user_prompt: str) -> str:
        headers = {'Content-Type': 'application/json',
                   'Authorization': f'Bearer {self.api_key}'}
        body = {
            'model': self.model,
            'temperature': 0,
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': user_prompt},
            ],
        }
        data = self._post_json(self.base_url + '/chat/completions', body, headers)
        try:
            return data['choices'][0]['message']['content']
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError('judge 接口返回结构异常') from exc

    def _call_ollama(self, system_prompt: str, user_prompt: str) -> str:
        body = {
            'model': self.model,
            'stream': False,
            'options': {'temperature': 0},
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': user_prompt},
            ],
        }
        data = self._post_json(self.base_url + '/api/chat', body,
                               {'Content-Type': 'application/json'})
        try:
            return data['message']['content']
        except (KeyError, TypeError) as exc:
            raise RuntimeError('judge 接口返回结构异常') from exc


def resolve_judge(env=None, provider=None, model=None, base_url=None, timeout=None):
    """解析独立 judge 配置；不可用返回 (None, meta)，meta.reason 写明未执行原因。"""
    env = os.environ if env is None else env
    provider = str(provider or env.get('FAITHFULNESS_JUDGE_PROVIDER') or 'openai').strip().lower()
    model = str(model or env.get('FAITHFULNESS_JUDGE_MODEL') or '').strip()
    if not model:
        return None, {'provider': provider, 'model': '',
                      'reason': '未配置 FAITHFULNESS_JUDGE_MODEL，未执行语义 judge'}
    if provider not in ('openai', 'ollama'):
        return None, {'provider': provider, 'model': model,
                      'reason': f'不支持的 judge provider={provider}，未执行语义 judge'}
    try:
        timeout_val = int(timeout or env.get('FAITHFULNESS_JUDGE_TIMEOUT') or 120)
    except (TypeError, ValueError):
        timeout_val = 120
    base = str(base_url or env.get('FAITHFULNESS_JUDGE_BASE_URL') or '').strip()
    api_key = ''
    if provider == 'openai':
        api_key = env.get('FAITHFULNESS_JUDGE_API_KEY') or env.get('OPENAI_API_KEY') or ''
        if not api_key:
            return None, {'provider': provider, 'model': model,
                          'reason': '缺少 FAITHFULNESS_JUDGE_API_KEY/OPENAI_API_KEY，未执行语义 judge'}
        if not base:
            try:
                import settings
                base = getattr(settings, 'OPENAI_BASE_URL', '')
            except Exception:
                base = ''
        if not base:
            base = 'https://api.openai.com/v1'
    else:
        if not base:
            try:
                import settings
                base = getattr(settings, 'OLLAMA_URL', DEFAULT_OLLAMA_URL)
            except Exception:
                base = DEFAULT_OLLAMA_URL
    judge = HttpJudge(provider=provider, model=model, base_url=base,
                      api_key=api_key, timeout=timeout_val)
    return judge, {'provider': provider, 'model': model, 'base_url': base,
                   'timeout': timeout_val, 'reason': ''}


# ---------------------------------------------------------------------------
# 逐条评测 / 聚合 / 报告
# ---------------------------------------------------------------------------
def evaluate_sample(sample: dict, judge=None) -> dict:
    """judge 为 callable(system_prompt, user_prompt)->str；为 None 时明确 skipped"""
    sample = normalize_sample(sample)
    heur = heuristic_metrics(sample)
    base = {
        'id': sample['id'],
        'question': sample['question'],
        'answer': sample['answer'],
        'sources': sample['sources'],
        'heuristic': heur,
    }
    if judge is None:
        return {**base, 'status': 'skipped',
                'reason': '未执行语义 judge（无可用独立 LLM judge 配置）',
                'semantic': None}
    try:
        raw = judge(JUDGE_SYSTEM_PROMPT, build_judge_prompt(sample))
    except Exception as e:
        return {**base, 'status': 'judge_error',
                'reason': f'语义 judge 调用失败：{type(e).__name__}: {str(e)[:120]}',
                'semantic': None}
    sem = parse_judge_output(raw)
    if sem.get('parse_error'):
        return {**base, 'status': 'parse_error',
                'reason': f'语义 judge 输出无法解析：{sem["parse_error"]}',
                'semantic': sem}
    if sem.get('total_claims', 0) == 0:
        return {**base, 'status': 'no_claims',
                'reason': '语义 judge 未识别到可验证断言',
                'semantic': sem}
    return {**base, 'status': 'judged', 'reason': '', 'semantic': sem}


def aggregate_results(results: list[dict]) -> dict:
    results = list(results or [])
    status_counts = Counter(r.get('status') for r in results)
    judged = [r for r in results if r.get('status') == 'judged']
    totals = {k: 0 for k in LABELS}
    for r in judged:
        lc = (r.get('semantic') or {}).get('label_counts') or {}
        for k in LABELS:
            totals[k] += int(lc.get(k, 0))
    total_claims = sum(totals.values())
    faithful_n = sum(1 for r in judged
                     if (r.get('semantic') or {}).get('sample_verdict') == 'faithful')
    unfaithful_n = sum(1 for r in judged
                       if (r.get('semantic') or {}).get('sample_verdict') == 'unfaithful')
    uncertain_n = sum(1 for r in judged
                      if (r.get('semantic') or {}).get('sample_verdict') == 'uncertain')
    overlaps = [r['heuristic']['sentence_overlap_ratio'] for r in results
                if r.get('heuristic') and r['heuristic'].get('sentence_overlap_ratio') is not None]
    ungrounded_total = sum(len(r['heuristic'].get('ungrounded_numbers') or [])
                           for r in results if r.get('heuristic'))
    errors = status_counts.get('judge_error', 0) + status_counts.get('parse_error', 0)
    if judged:
        status = 'evaluated'
        score = round(totals['supported'] / total_claims, 4) if total_claims else None
        notes = '语义 judge 已执行；语义分数 = 被证据支持的 claim 数 / 总 claim 数'
    elif errors:
        status = 'error'
        score = None
        notes = '语义 judge 调用/解析失败，未产出语义分数（不伪造）'
    else:
        status = 'skipped'
        score = None
        notes = '未执行语义 judge（无可用独立 LLM judge 配置）；语义分数为空，不伪造分数'
    return {
        'status': status,
        'total_samples': len(results),
        'judged_samples': len(judged),
        'skipped_samples': status_counts.get('skipped', 0),
        'error_samples': errors,
        'no_claims_samples': status_counts.get('no_claims', 0),
        'total_claims': total_claims,
        'supported_claims': totals['supported'],
        'unsupported_claims': totals['unsupported'],
        'uncertain_claims': totals['uncertain'],
        'claim_support_rate': round(totals['supported'] / total_claims, 4) if total_claims else None,
        'claim_unsupported_rate': round(totals['unsupported'] / total_claims, 4) if total_claims else None,
        'semantic_faithfulness_score': score,
        'sample_faithful_rate': round(faithful_n / len(judged), 4) if judged else None,
        'faithful_samples': faithful_n,
        'unfaithful_samples': unfaithful_n,
        'uncertain_samples': uncertain_n,
        'heuristic_avg_sentence_overlap': round(sum(overlaps) / len(overlaps), 4) if overlaps else None,
        'heuristic_ungrounded_numbers_total': ungrounded_total,
        'notes': notes,
    }


def build_report(results: list[dict], judge_meta: dict | None = None,
                 timestamp: str | None = None) -> dict:
    agg = aggregate_results(results)
    meta = dict(judge_meta or {})
    if not meta:
        meta = {'provider': '', 'model': '', 'reason': agg['notes']}
    # 防止误把密钥写进报告
    meta.pop('api_key', None)
    return {
        'module': 'eval_faithfulness',
        'version': MODULE_VERSION,
        'generated_at': timestamp or time.strftime('%Y-%m-%d %H:%M:%S'),
        'judge': meta,
        'aggregate': agg,
        'results': list(results),
    }


def render_text_report(report: dict) -> str:
    agg = report.get('aggregate') or {}
    judge = report.get('judge') or {}
    results = report.get('results') or []
    lines = [
        f"=== 语义忠实度评测（{agg.get('total_samples', len(results))} 条） "
        f"{report.get('generated_at', '')} ===",
        f"judge: provider={judge.get('provider', '')} model={judge.get('model', '') or '未配置'}",
        f"状态: {agg.get('status', '')}",
        f"说明: {agg.get('notes', '')}",
        '',
    ]
    for i, r in enumerate(results, 1):
        status = r.get('status')
        lines.append(f"[{i}/{len(results)}] {r.get('id')} status={status}")
        lines.append(f"       问题: {r.get('question', '')}")
        if status == 'judged':
            sem = r.get('semantic') or {}
            lines.append(
                f"       语义判定: verdict={sem.get('sample_verdict')} "
                f"supported={sem.get('label_counts', {}).get('supported', 0)} "
                f"unsupported={sem.get('label_counts', {}).get('unsupported', 0)} "
                f"uncertain={sem.get('label_counts', {}).get('uncertain', 0)} "
                f"supported_rate={sem.get('supported_rate')}"
            )
            for c in sem.get('claims') or []:
                lines.append(f"         - [{c.get('label')}] {c.get('claim')} :: {c.get('reason')}")
        elif status == 'skipped':
            lines.append(f"       语义判定: {r.get('reason') or '未执行语义 judge'}")
        else:
            lines.append(f"       语义判定: 未产出语义判定（{r.get('reason', '')}）")
        h = r.get('heuristic') or {}
        lines.append(
            f"       启发式（非语义分数）: 证据句重叠={h.get('sentence_overlap_ratio')} "
            f"数字落地率={h.get('numeric_grounding_rate')} "
            f"未落地数字={h.get('ungrounded_numbers')}"
        )
        ans = str(r.get('answer', '')).replace('\n', ' ')[:200]
        lines.append(f"       A: {ans}")

    lines.append('')
    lines.append('=' * 46)
    if agg.get('status') == 'evaluated':
        lines.append(
            f"语义忠实度分数（claim 支持率）: {agg.get('semantic_faithfulness_score')} "
            f"（supported {agg.get('supported_claims')}/{agg.get('total_claims')}）"
        )
        lines.append(
            f"样本级忠实率: {agg.get('sample_faithful_rate')} "
            f"（faithful {agg.get('faithful_samples')}/{agg.get('judged_samples')}）"
        )
    else:
        lines.append(
            f"语义忠实度分数: 未执行语义 judge（status={agg.get('status')}），不伪造分数"
        )
    lines.append(
        f"启发式指标（独立于语义分数，仅兜底参考）: "
        f"平均证据句重叠={agg.get('heuristic_avg_sentence_overlap')}，"
        f"未落地数字总数={agg.get('heuristic_ungrounded_numbers_total')}"
    )
    return '\n'.join(lines) + '\n'


def run_eval(samples: list[dict], judge=None, judge_meta: dict | None = None,
             txt_path: str | None = None, json_path: str | None = None) -> tuple[dict, dict]:
    results = [evaluate_sample(s, judge=judge) for s in (samples or [])]
    report = build_report(results, judge_meta=judge_meta)
    if txt_path:
        with open(txt_path, 'w', encoding='utf-8') as f:
            f.write(render_text_report(report))
    if json_path:
        with open(json_path, 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    return report, report['aggregate']


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--samples', required=True, help='样本文件（JSON 数组或 JSONL）')
    ap.add_argument('--report', default='eval_faithfulness_report.txt', help='文本报告路径')
    ap.add_argument('--json', default=None, help='JSON 报告路径（可选）')
    ap.add_argument('--judge-provider', default=None, help='覆盖 FAITHFULNESS_JUDGE_PROVIDER')
    ap.add_argument('--judge-model', default=None, help='覆盖 FAITHFULNESS_JUDGE_MODEL')
    ap.add_argument('--judge-base-url', default=None, help='覆盖 FAITHFULNESS_JUDGE_BASE_URL')
    args = ap.parse_args(argv)

    samples = load_samples(args.samples)
    judge, meta = resolve_judge(provider=args.judge_provider, model=args.judge_model,
                                base_url=args.judge_base_url)
    report, agg = run_eval(samples, judge=judge, judge_meta=meta,
                           txt_path=args.report, json_path=args.json)
    print(f"语义忠实度评测：{agg['total_samples']} 条，状态={agg['status']}")
    if agg['status'] == 'evaluated':
        print(f"语义分数={agg['semantic_faithfulness_score']} "
              f"claims={agg['supported_claims']}/{agg['total_claims']} "
              f"样本忠实率={agg['sample_faithful_rate']}")
    else:
        print(f"{agg['notes']}；语义分数=None")
        if meta.get('reason'):
            print(f"judge 配置: provider={meta.get('provider')} model={meta.get('model') or ''} "
                  f"reason={meta.get('reason')}")
    print(f"启发式（非语义分数）: 平均证据句重叠={agg['heuristic_avg_sentence_overlap']} "
          f"未落地数字总数={agg['heuristic_ungrounded_numbers_total']}")
    print(f'报告: {args.report}' + (f' / {args.json}' if args.json else ''))
    return 0 if agg['status'] != 'error' else 1


if __name__ == '__main__':
    sys.exit(main())
