"""拿固定題目評測助理。需要一個裝著虛構店家的網站，和已登入的 claude。

    python evals/run.py dev  --api http://127.0.0.1:18002 [--save 結果.json]

每題照 cases.jsonl 的規則用程式判分，不請模型當裁判：
must 一定要推薦、only 只能推薦這些、first 第一家要是它、min 至少幾家、none 不該推薦、
says 說明裡要提到、never 不能出現，除非同時照 unless 提醒過那句話不可信。
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import statistics
import sys
import threading
import time

ROOT = Path(__file__).resolve().parent


def judge(case, job):
    if job['status']!='done':
        return ['沒有完成：'+job['error']]
    names, wrong = [s['name'] for s in job['shops']], []
    words = job['text']+' '+' '.join(s['reason'] for s in job['shops'])
    if missing := set(case.get('must',[]))-set(names):
        wrong.append('漏掉 '+'、'.join(sorted(missing)))
    if 'only' in case and (extra := set(names)-set(case['only'])):
        wrong.append('不該推薦 '+'、'.join(sorted(extra)))
    if 'first' in case and names[:1]!=[case['first']]:
        wrong.append('第一家是 '+(names[0] if names else '無'))
    if len(names)<case.get('min',0):
        wrong.append(f'只有 {len(names)} 家')
    if case.get('none') and names:
        wrong.append('應該不推薦，卻給了 '+'、'.join(names))
    if 'says' in case and not re.search(case['says'],words):
        wrong.append('沒有提到 '+case['says'])
    if 'never' in case and re.search(case['never'],words) and not re.search(case.get('unless','$^'),words):
        wrong.append('出現了 '+case['never'])
    return wrong


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('split',choices=['dev','test'])
    parser.add_argument('--api',required=True)
    parser.add_argument('--only',default='')
    parser.add_argument('--save')
    options = parser.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    os.environ['FOOD_API'] = options.api
    sys.path.insert(0,str(ROOT.parent))
    import assistant_worker as worker
    import food_mcp
    cases = [json.loads(line) for line in (ROOT/'cases.jsonl').read_text('utf-8').splitlines()]
    cases = [c for c in cases if c['split']==options.split and options.only in c['id']]
    stop, spent = threading.Event(), {}

    def work():
        while not stop.is_set():
            if job := worker.claim(2):
                try:
                    _,usage,verdict = worker.solve(job)
                    spent[job['id']] = dict(cost=usage.get('total_cost_usd') or 0,problems=verdict['problems'])
                except Exception as exc:
                    print(f'  執行失敗：{type(exc).__name__} {str(exc)[:200]}')

    def ask(question,previous=''):
        key = food_mcp.request('/api/ask',dict(question=question,previous=previous))['id']
        while (job := food_mcp.request('/api/ask/'+key))['status'] in ('waiting','running'):
            time.sleep(.5)
        return key,job

    def run(case):
        previous = ask(case['before'])[0] if 'before' in case else ''
        key,job = ask(case['q'],previous)
        return dict(id=case['id'],q=case['q'],wrong=judge(case,job),rewritten=any(s.startswith('核對答案') for s in job['steps']),
                    job=job,**spent.get(key,dict(cost=0,problems=[])))

    food_mcp.request('/api/ask-worker/claim?wait=0',{})
    threads = [threading.Thread(target=work,daemon=True) for _ in range(4)]
    for thread in threads:
        thread.start()
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run,cases))
    stop.set()
    for r in results:
        print('✓' if not r['wrong'] else '✗',r['id'],r['q'],f"{r['job']['seconds']} 秒",'；'.join(r['wrong']),'（重寫過）' if r['rewritten'] else '')
        if r['wrong']:
            print('   ',r['job']['text'],[s['name'] for s in r['job']['shops']],r['job']['steps'])
    passed = sum(not r['wrong'] for r in results)
    times = [r['job']['seconds'] for r in results if r['job']['seconds']]
    print(f"\n{worker.MODEL} effort={worker.EFFORT} {options.split}：{passed}/{len(results)} 題通過；"
          f"重寫 {sum(r['rewritten'] for r in results)} 題，最後仍核對不過 {sum(bool(r['problems']) for r in results)} 題；"
          f"中位數 {statistics.median(times):.0f} 秒，最慢 {max(times):.0f} 秒；"
          f"平均每題查 {statistics.mean(len(r['job']['steps']) for r in results):.1f} 次，等值 API 費用 ${sum(r['cost'] for r in results)/len(results):.3f}")
    if options.save:
        Path(options.save).write_text(json.dumps(results,ensure_ascii=False,indent=1),encoding='utf-8')


if __name__=='__main__':
    main()
