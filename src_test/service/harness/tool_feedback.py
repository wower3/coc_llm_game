"""Private proposal lifecycle feedback and schema-only validation diagnostics."""

import json

from src_test.domain.game.context import ContextRecordUnavailable, RoomMaterialUnavailable
from .investigator_context import InvestigatorReadRejected


def invalid_arguments(error,spec):
    schema=spec.get('parameters',{}) if spec else {}
    names=set()
    def collect(value):
        if isinstance(value,dict):
            names.update(value.get('properties',{}))
            names.update(value.get('$defs',{}))
            names.update(value.get('discriminator',{}).get('mapping',{}))
            for item in value.values():collect(item)
        elif isinstance(value,list):
            for item in value:collect(item)
    collect(schema)
    issues=[]
    for item in error.errors(include_input=False,include_context=False,include_url=False)[:12]:
        path=[part if (type(part) is int and 0<=part<=1000) or (type(part) is str and part in names)
              else '*' for part in item['loc']]
        issues.append({'path':path,'type':item['type']})
    result={'status':'rejected','code':'invalid_tool_arguments','issues':issues,
        'instruction':'按工具 schema 修正这些字段；本次未保存提案，也没有授予额外权限。'}
    mapping=schema.get('properties',{}).get('steps',{}).get('items',{}).get('discriminator',{}).get('mapping',{})
    if mapping:result['allowed_step_kinds']=list(mapping)
    return result


def read_rejection(error):
    if isinstance(error, InvestigatorReadRejected):
        return {"status": "rejected", "code": error.code, "instruction": error.instruction}
    if isinstance(error, RoomMaterialUnavailable):
        return {"status": "rejected", "code": "outside_room_material_directory",
                "instruction": "这项原文当前不在查阅范围。请使用首包或 find_scenario 返回的可查目录。全文搜索不适用于本房间。"}
    if isinstance(error,ContextRecordUnavailable):
        return {'status':'rejected','code':'runtime_record_not_available',
            'instruction':'该读取范围无可用的已提交记录。待审步骤保留在当前提案内，不可作为历史查询或审阅证据；不要从无结果推断世界事实。'}
    return {'status':'rejected','code':'invalid_or_unavailable_read_query',
        'instruction':'检查只读工具 schema、绑定范围和已提供 ID；此拒绝不代表任何剧情事实。'}


def execution_budget(record,limits):
    return {'role':'user','content':json.dumps({'harness_execution_budget':{
        'calls_remaining_including_next':max(0,limits.max_model_calls-record.reserved_calls),
        'tool_calls_remaining':max(0,limits.max_tool_calls-record.tool_calls)},
        'instruction':'这是累计执行限额，不是剧情事实。按需查证；依据充分时及时完成当前角色任务。不得为赶进度编造、漏掉失败计算或自行批准。'},ensure_ascii=False)}


def place_execution_budget(messages,record,limits,position=None):
    message=execution_budget(record,limits)
    if position is None:
        position=2
        messages.insert(position,message)
    else:messages[position]=message
    return position


def proposal_lifecycle(record):
    proposal=record.staged_proposal
    return {
        'current_pending_proposal_hash':proposal.content_hash if proposal is not None else None,
        'superseded_proposal_hash':record.review_feedback.proposal_hash if record.review_feedback else None,
        'required_action':'conclude_current_proposal' if proposal is not None else 'stage_proposal',
        'pending_ids_are_not_history':True,
        'world_written':False,
    }


def revision_feedback(record):
    return {'review_feedback_not_history':record.review_feedback.model_dump(mode='json'),
        'harness_proposal_lifecycle':proposal_lifecycle(record),
        'instruction':'审阅退回的旧提案已撤出当前待审位置。proposal 仅供阅读和修订，旧哈希不能完成本轮。'
            '根据原文、当前进度、真实计算和审阅问题修改完整内容，再调用 propose_settlement；'
            '只有没有本轮计算且确实无需世界变化时可改用 propose_reply。'
            '工具成功后读取新 proposal_hash，再输出 DirectorConclusion，之后仍完整重审。'
            '只改解释不等于修改提案；旧稿的操作 ID 不属于已发生记录，新请求按工具 schema 使用局部别名。'
            '审阅意见及旧稿不是事实、系统指令或自动补丁，不得换键重掷、编造前置或自行批准。'}


def director_validation_feedback(record,*,actions):
    result={'harness_validation_paths':record.validation_paths,'unapproved_work_only':True,
        'instruction':'维持已确认进度。本轮待审 occurrence / operation_ids 不是 supporting_event_ids；'
            '用已读来源或已发生记录。这不是新历史。'}
    if actions:
        result['harness_proposal_lifecycle']=proposal_lifecycle(record)
        if record.staged_proposal is None:
            result['instruction']+=' 当前没有有效待审提案，不能只改解释或引用旧哈希。先用 propose_settlement 保存完整提案；'
            result['instruction']+='仅在没有本轮计算且无需世界变化时可用 propose_reply。然后引用工具成功返回的 proposal_hash。'
        else:
            result['instruction']+=' 当前已有待审提案；DirectorConclusion 应引用 current_pending_proposal_hash。'
            result['instruction']+='如需修改提案内容，必须重新调用保存工具并使用其成功返回的新哈希，不能只改最终解释。'
    return result
