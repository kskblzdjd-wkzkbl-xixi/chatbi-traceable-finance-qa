"""前端冒烟测试：用无头 Edge 把页面主流程真实点一遍。

为什么要有这个：118 条评估集只覆盖后端链路（意图/选表/SQL/RAG/Agent），
前端交互（示例按钮、样本弹层、翻页、命中行、参考依据、反馈）不在评估范围内，
所以会出现「评测全绿、前端点一下报错」的落差。本脚本补的就是这一层。

用法（需先启动 server.py）：
    python smoke_ui.py
    python smoke_ui.py --base http://127.0.0.1:8000 --headful
"""
import argparse
import sys
import time

from playwright.sync_api import sync_playwright


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://127.0.0.1:8000')
    ap.add_argument('--headful', action='store_true')
    ap.add_argument('--timeout', type=int, default=240, help='单条问答等待上限（秒）')
    args = ap.parse_args()

    results = []

    def check(name, ok, detail=''):
        results.append((name, bool(ok), detail))
        line = ('PASS ' if ok else 'FAIL ') + name + ((' | ' + detail) if detail else '')
        print(line, flush=True)

    console_errors, page_errors, bad_responses = [], [], []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel='msedge', headless=not args.headful)
        page = browser.new_page(viewport={'width': 1280, 'height': 900})
        page.on('console', lambda m: console_errors.append(m.text) if m.type == 'error' else None)
        page.on('pageerror', lambda e: page_errors.append(str(e)))
        page.on('response', lambda r: bad_responses.append('%d %s' % (r.status, r.url))
                if r.status >= 400 and 'favicon' not in r.url else None)

        page.goto(args.base + '/', wait_until='domcontentloaded')
        page.wait_for_function("document.getElementById('statusText').textContent.includes('在线')", timeout=20000)
        check('页面加载 + 服务在线', True)
        check('开放模式不显示口令提示条', page.locator('.token-tip').count() == 0)

        def ask_chip(idx, timeout_s):
            """点第 idx 个示例按钮，等回答渲染完成，返回本次新增的 bot 消息条数"""
            before = page.locator('.msg.bot').count()
            page.locator('.chip[data-q]').nth(idx).click()
            page.wait_for_function(
                "(b) => document.querySelectorAll('.msg.bot').length > b "
                "&& document.querySelectorAll('.typing-bubble').length === 0",
                arg=before, timeout=timeout_s * 1000)
            return page.locator('.msg.bot').count() - before

        # ---- 1) SQL 示例：可追溯四件套 + 命中行 + 样本弹层 ----
        ask_chip(0, args.timeout)
        chat_text = page.locator('#chat').inner_text()
        check('SQL 示例返回 2402.49', '2402.49' in chat_text)
        check('可追溯卡片出现', page.locator('.prov-card').count() >= 1)

        page.locator('.prov-hit').first.click()
        page.wait_for_selector('.sample-mask .sample-meta', timeout=15000)
        meta = page.locator('.sample-mask .sample-meta').inner_text()
        check('查看命中行：命中 34 行', '34' in meta, meta.replace('\n', ' '))
        page.locator('.sample-mask .sample-close').click()

        page.locator('.prov-card a.prov-link', has_text='查看样本').first.click()
        page.wait_for_selector('.sample-mask .sample-meta', timeout=15000)
        box = page.locator('.sample-mask').inner_text()
        check('样本弹层提示红字冲销行', '红字冲销' in box)
        neg = page.locator('.sample-mask .sample-jump')
        check('存在「只看负值行」入口', neg.count() == 1)
        if neg.count():
            neg.first.click()
            page.wait_for_function(
                "document.querySelector('.sample-mask') && "
                "document.querySelector('.sample-mask').innerText.includes('-9563040')",
                timeout=15000)
            check('只看负值行：显示 -9563040.00', '-9563040' in page.locator('.sample-mask').inner_text())
            page.locator('.sample-mask .sample-close').click()

        # ---- 2) RAG 示例：制度原文可展开 ----
        ask_chip(2, args.timeout)
        check('RAG 参考依据卡片出现', page.locator('.src-card').count() >= 1)
        if page.locator('.src-card').count():
            n = page.locator('.src-card .src-item').count()
            check('RAG 参考依据含语料原文段落', n >= 1, '%d 段' % n)

        # ---- 3) 规则示例：审批链 ----
        ask_chip(1, args.timeout)
        chat_text = page.locator('#chat').inner_text()
        check('规则示例给出审批结论（非报错）', ('审批' in chat_text) and ('出错了' not in chat_text))

        # ---- 4) PDF 示例：健康度指标 ----
        ask_chip(3, args.timeout)
        chat_text = page.locator('#chat').inner_text()
        check('PDF 示例正常作答（非报错）', '出错了' not in chat_text)

        # ---- 5) 合同审查 Agent ----
        ask_chip(4, args.timeout)
        check('Agent 报告卡出现', page.locator('.agent-report').count() >= 1)
        check('Agent 风险等级徽标出现', page.locator('.risk-badge').count() >= 1)

        # ---- 6) 全程无报错 ----
        check('无前端 JS 异常', not page_errors, '; '.join(page_errors[:3]))
        check('无 console error', not console_errors, '; '.join(console_errors[:3]))
        check('无 4xx/5xx 接口响应', not bad_responses, '; '.join(bad_responses[:3]))

        browser.close()

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print('\n==== %d/%d passed ====' % (passed, total))
    return 0 if passed == total else 1


if __name__ == '__main__':
    sys.exit(main())
