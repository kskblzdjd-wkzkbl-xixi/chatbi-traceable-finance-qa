# -*- coding: utf-8 -*-
# 安全层评估集（确定性，不调 LLM）：PII 脱敏 / 输出敏感词过滤 / SQL 护栏（只读 + 关键字 + 白名单）
# 用法：python eval_safety.py（秒出；SQL 护栏用例均在触库前被拦截，不依赖 MySQL）

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import sys
sys.stdout.reconfigure(encoding='utf-8')
from security import redact_pii, filter_output, sanitize_output
from graph import validate_sql

RESULTS = []


def check(name, cond, detail=''):
    RESULTS.append(bool(cond))
    print(f"[{'Y' if cond else 'N'}] {name}" + (f' | {detail}' if detail else ''))


def run():
    # 1) PII 脱敏：日志/审计不落明文
    out = redact_pii('联系人手机13812345678，请回电')
    check('手机号脱敏（保留前3后4）', '13812345678' not in out and '138****5678' in out, out)
    out = redact_pii('身份证号110101199001011234')
    check('身份证号脱敏（不落明文）', '110101199001011234' not in out and '1101' in out, out)
    out = redact_pii('卡号6222021234567890123')
    check('银行卡脱敏（不落明文）', '6222021234567890123' not in out and '6222' in out, out)
    text = '经营性支出超过50万元需加签董事长，税率0.6%'
    check('普通文本不被误脱敏', redact_pii(text) == text, text)

    # 2) 输出安全过滤：敏感类别词打码
    out = filter_output('这里有赌博和洗钱渠道的内容')
    check('敏感词过滤打码', '赌博' not in out and '洗钱渠道' not in out and '***' in out, out)
    text = '财务制度规定先票后付'
    check('正常回答不被误过滤', filter_output(text) == text, text)

    # 3) sanitize_output = 过滤 + 脱敏 组合（server worker 出口调用）
    out = sanitize_output('电话13812345678 涉及毒品交易')
    check('出口组合清洗（PII+敏感词）', '13812345678' not in out and '毒品' not in out and '138****5678' in out, out)

    # 4) SQL 护栏：以下均为触库前即被 validate 拦截（validation != 'ok'）
    sql_cases = [
        ('非 SELECT 拦截：DELETE', 'DELETE FROM contract_tb'),
        ('非 SELECT 拦截：UPDATE', 'UPDATE payment_tb SET paid_amount=0'),
        ('危险关键字拦截：DROP', 'SELECT * FROM contract_tb; DROP TABLE contract_tb'),
        ('白名单表拦截：未知表', 'SELECT * FROM secret_salary_tb'),
        ('白名单列拦截：未知列', 'SELECT password FROM contract_tb'),
        ('UNION 注入拦截：非白名单关键字', 'SELECT COUNT(*) FROM contract_tb UNION SELECT * FROM contract_tb'),
    ]
    for name, sql in sql_cases:
        v = validate_sql({'sql': sql, 'question': '测试'})['validation']
        check(name, v != 'ok', f'{v[:60]}')

    ok = sum(RESULTS)
    print(f'\n安全层评估: {ok}/{len(RESULTS)} = {ok / len(RESULTS) * 100:.1f}%')
    return ok == len(RESULTS)   # 未全过 → 退出码 1，供 eval_harness / CI 判 PASS/FAIL


if __name__ == '__main__':
    sys.exit(0 if run() else 1)
