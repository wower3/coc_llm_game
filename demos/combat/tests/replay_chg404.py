"""Offline audit of CHG402 request captures. No model, cookies, or DB access."""
from collections import Counter
from pathlib import Path
import json
from demos.combat.src.context_view import render_feedback
from demos.combat.tests.text_input import read_context,read_feedback,read_messages


def canonical(ctx):
    ctx=dict(ctx)
    for key in ('active_situations','active_schedules'):
        ctx[key]=sorted(ctx[key],key=lambda item:item['id'])
    return ctx


def audit(path):
    packet=json.loads(path.read_text(encoding='utf8'))
    messages=packet['messages']
    before=read_context(messages[1]['content'])
    rebuilt=[]
    counts=Counter()
    for msg in messages:
        if msg['role']=='tool':
            result=read_feedback(msg['content'])
            wire=render_feedback(result,previous=before)
            counts['old']+=len(msg['content'])
            counts['new']+=len(wire)
            counts['tools']+=1
            assert '# 本次主持材料' not in wire
            if 'current' in result:
                before=result['current']
            msg={**msg,'content':wire}
        rebuilt.append(msg)
    after=canonical(read_messages(rebuilt))
    expect=canonical(before)
    if after!=expect:
        keys={k for k in set(after)|set(expect) if after.get(k)!=expect.get(k)}
        raise AssertionError((path.name,sorted(keys)))
    # Compare like-for-like compact JSON. Character counts are not token bills.
    def size(payload):
        return len(json.dumps(payload,ensure_ascii=False,separators=(',',':')))
    counts['packet_before']=size(packet)
    counts['packet_after']=size({**packet,'messages':rebuilt})
    return counts


if __name__=='__main__':
    local=Path(__file__).resolve().parents[1]/'results'/'local'
    for game,total in [('duel',25),('squad',75)]:
        folders=sorted(local.glob(f'CHG402_{game}_api_*/summary.json'))
        folder=next(f.parent for f in reversed(folders)
                    if json.loads(f.read_text(encoding='utf8')).get('summary',{}).get('passed')==1)
        rows=[audit(folder/f'request_{i:02}.json') for i in range(1,total+1)]
        print(game,len(rows),dict(sum(rows,Counter())))
        if game=='squad':
            print('requests 42-56',dict(sum(rows[41:56],Counter())))
            print('request 56',dict(rows[55]))
