"""Test doubles read the actual human view; no hidden JSON or numeric side channel."""
import json,re

def parse_block(text):
    lines=text.splitlines()
    while lines and not lines[0]:lines.pop(0)
    while lines and not lines[-1]:lines.pop()
    if not lines:return {}
    def read(i,indent):
        if not lines[i].lstrip().startswith(('-', '"')) and ':' not in lines[i]:return json.loads(lines[i].strip()),i+1
        sequence=lines[i][indent:].startswith('-');out=[] if sequence else {}
        while i<len(lines):
            if not lines[i]:i+=1;continue
            level=len(lines[i])-len(lines[i].lstrip(' '))
            if level<indent:break
            assert level==indent,(lines[i],indent)
            line=lines[i][indent:];i+=1
            if sequence:key=None;value=line[1:].strip()
            else:
                key,_,value=line.partition(':');key=json.loads(key) if key.startswith('"') else key;value=value.strip()
            if not value:
                value,i=read(i,indent+2)
            elif value in ('|-','|+'):
                trailing=value=='|+';chunks=[]
                while i<len(lines) and lines[i].startswith(' '*(indent+2)):
                    chunks.append(lines[i][indent+2:]);i+=1
                value='\n'.join(chunks)+('\n' if trailing else '')
            else:value=json.loads(value)
            if sequence:out.append(value)
            else:out[key]=value
        return out,i
    return read(0,0)[0]

def read_context(text):
    parts=re.split(r'^## [^\n]+ \[([a-z_]+)\]\n',text,flags=re.M);out={}
    for i in range(1,len(parts),2):
        key,body=parts[i],parts[i+1]
        if key=='actors':
            actors={};actor=None
            statuses={'仍能行动':'active','未记录失能伤势':'active','昏迷':'unconscious','濒死':'dying','死亡':'dead'}
            for line in body.splitlines():
                m=re.fullmatch(r'(.+)（([a-zA-Z0-9_-]+)）｜(玩家|同伴NPC|敌对NPC)｜(参战|暂不参战)｜([^｜]+)｜(.+)',line)
                if m:
                    name,ref,control,part,status,condition=m.groups()
                    actor={'name':name,'side':'enemy' if control=='敌对NPC' else 'pc',
                           'controller':'player' if control=='玩家' else 'director',
                           'can_participate':part=='参战','status':statuses[status],
                           'condition':condition,'equipment':{'current':'','held':[]}}
                    actors[ref]=actor
                elif actor and line.startswith('- 当前使用：'):actor['equipment']['current']=line.removeprefix('- 当前使用：')
                elif actor and line.startswith('- 另持有：'):
                    text=line.removeprefix('- 另持有：');actor['equipment']['held']=[] if text=='无' else text.split('、')
            out[key]=actors
        elif key in ('opening','history_summary'):out[key]=json.loads(body)
        elif key in ('rules','protocol','request_kind'):out[key]=body.strip('\n')
        else:out[key]=parse_block(body)
    return out

def read_feedback(text):
    marker='# 本次主持更新' if '\n# 本次主持更新\n' in text else '# 本次主持材料'
    basic,sep,current=text.partition(marker)
    out=parse_block(basic.removeprefix('# 工具执行结果\n'))
    if sep:out['update' if marker.endswith('更新') else 'current']=read_context(marker+current)
    return out


def read_messages(messages):
    """Reconstruct the model's view using only the visible wire messages."""
    ctx=read_context(messages[1]['content'])
    for msg in messages[2:]:
        if msg['role']=='user' and msg['content'].startswith('# 本次主持材料'):
            ctx.update(read_context(msg['content']))
            continue
        if msg['role']=='user' and msg['content'].startswith('# 本次主持更新'):
            delta=read_context(msg['content'])
            ctx.setdefault('previous_results',[]).extend(ctx.get('current_command_results',[]))
            ctx['current_command_results']=[]
        elif msg['role']=='tool':
            result=read_feedback(msg['content'])
            if 'current' in result:
                ctx=result['current']
            if 'update' not in result:continue
            delta=result['update']
        else:continue
        if 'actors' not in ctx:continue  # retained history before refreshed snapshot
        ctx['actors'].update(delta.pop('actors',{}))
        ctx['current_command_results'].extend(delta.pop('current_command_results',[]))
        ctx.pop('due_reminders',None)
        key='active_schedules'
        if key in ctx:
            items={v['id']:v for v in ctx[key]}
            for ref in delta.pop('removed_schedules',[]):del items[ref]
            for v in delta.pop(key,[]):items[v['id']]=v
            ctx[key]=list(items.values())
        ctx.update(delta)
        if not ctx.get('unheld_equipment'):ctx.pop('unheld_equipment',None)
    return ctx
