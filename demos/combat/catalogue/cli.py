"""Explicit reference-table setup/query. No model or game-room operations."""
import argparse
import json
from pathlib import Path
from .repository import WeaponCatalogue, connection, install, load_document, DATA

def main():
    p=argparse.ArgumentParser(description='CoC武器战斗属性资料表：安装/查询/取当前人物技能')
    p.add_argument('operation',choices=('install','verify','search','get','check-inputs','export'))
    p.add_argument('query',nargs='?')
    p.add_argument('--data',type=Path,default=DATA)
    p.add_argument('--actor',type=Path,help='当前人物JSON，含skills；不从聊天读取凭据')
    p.add_argument('--mode',help='武器已登记的攻击模式；不同模式可能使用不同专长')
    p.add_argument('--output',type=Path)
    args=p.parse_args()
    with connection(readonly=args.operation!='install') as db:
        repo=WeaponCatalogue(db)
        if args.operation=='install':result=install(db,load_document(args.data))
        elif args.operation=='verify':
            doc=load_document(args.data);rows=repo.all()
            expected=sorted(doc['profiles'],key=lambda x:x['weapon_id'])
            if rows!=expected:raise ValueError('数据库与导出资料不一致。')
            result={'table':'combat_weapon_profiles','rows':len(rows),'matches_export':True}
        elif args.operation=='search':result=repo.search(args.query or '')
        elif args.operation=='get':result=repo.get(args.query or '')
        elif args.operation=='check-inputs':
            if not args.actor:raise ValueError('请通过--actor指定当前人物资料。')
            result=repo.check_inputs(args.query or '',json.loads(args.actor.read_text(encoding='utf-8')),mode=args.mode)
        else:
            if not args.output:raise ValueError('export需要--output指定新文件。')
            if args.output.exists():raise ValueError('输出已存在，不覆盖旧资料。')
            doc=load_document(args.data);rows=repo.all();doc['profiles']=rows
            from .definitions import digest
            doc['profiles_sha256']=digest(rows)
            args.output.parent.mkdir(parents=True,exist_ok=True)
            args.output.write_text(json.dumps(doc,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
            result={'rows':len(rows),'output':str(args.output)}
    print(json.dumps(result,ensure_ascii=False,indent=2,default=str))

if __name__=='__main__':
    try:main()
    except Exception as error:
        # Do not expose DSNs or unsanitized database/connection exceptions.
        if isinstance(error,ValueError):raise SystemExit(str(error)) from None
        raise SystemExit('资料操作未完成；错误类型：'+type(error).__name__+'。原表及游戏数据未作变更。') from None
