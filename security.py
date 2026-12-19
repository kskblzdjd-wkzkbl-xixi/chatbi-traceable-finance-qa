# -*- coding: utf-8 -*-
# 安全层轻量实现（P2）：
#   1) PII 脱敏：日志/审计里把手机号、身份证号、银行卡号打码（不落明文）
#   2) 输出安全过滤：统一把违规/敏感类别词替换为 ***（演示用最小词表；生产接内容安全服务）
import re

_PII_PATTERNS = [
    # 身份证（18 位，保留前 4 后 2）
    (re.compile(r'(?<!\d)(\d{4})\d{10}(\d{2}[\dXx])(?!\d)'), r'\1**********\2'),
    # 手机号（11 位，保留前 3 后 4）
    (re.compile(r'(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)'), r'\1****\2'),
    # 银行卡（16-19 位，保留前 4 后 4）
    (re.compile(r'(?<!\d)(\d{4})\d{8,11}(\d{4})(?!\d)'), r'\1****\2'),
]

# 最小敏感词表（演示：涉及违法/违规内容；生产应接专业内容安全审核服务）
_SENSITIVE_TERMS = ('色情', '赌博', '毒品', '暴力恐怖', '枪支买卖', '洗钱渠道')


def redact_pii(text: str) -> str:
    """日志/审计脱敏：手机号/身份证/银行卡号打码（顺序：先长串后手机号）"""
    if not text:
        return text
    s = str(text)
    for pat, rep in _PII_PATTERNS:
        s = pat.sub(rep, s)
    return s


def filter_output(text: str) -> str:
    """输出安全过滤：命中敏感类别词则打码（不返回具体违规内容）"""
    if not text:
        return text
    s = str(text)
    for w in _SENSITIVE_TERMS:
        if w in s:
            s = s.replace(w, '***')
    return s


def sanitize_output(text: str) -> str:
    return filter_output(redact_pii(text))
