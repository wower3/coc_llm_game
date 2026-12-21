"""Room-only end proposal and append-only review. The standalone Demo is unchanged."""
from copy import deepcopy
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from demos.combat.src import runtime
from demos.combat.src.contracts import DemoError, Finish
from demos.combat.src.storage import fingerprint, packed

REVIEW = """你是战斗结束审阅人。核对本版结束申请、F 和 P。结合玩家选择、战斗记录与程序结果，判断冲突是否已经结束，是否还有待处理的攻防或判定。核对 F 和 P 是否如实承接结果，是否遗漏影响后续的事实、虚构关键线索或替玩家作出决定。允许合理演绎。不能公开主持私有数值。参战标记只说明当前能否参战。
只返回 JSON，禁止调用工具。通过时返回 {"verdict":"approve"}。需要修改时返回 {"verdict":"revise","feedback":"具体应修改的内容或仍需处理的冲突"}。"""
FACTS = "仅在 end_combat=true 时必填。简要记录战斗结果、重要行为和说法，以及影响后续剧情的变化。省略逐次攻防和骰点。"


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: Literal["approve", "revise"]
    feedback: str = Field(default="", max_length=1600)


def action_tools():
    tools = deepcopy(runtime.TOOL_SETS["action"])
    finish = next(t["function"] for t in tools if t["function"]["name"] == "finish_combat_reply")
    finish["parameters"]["properties"]["facts"] = {
        "type":"string", "minLength":1, "maxLength":700, "description":FACTS}
    finish["description"] += " 申请结束时同时提交 facts 与 reply，等待独立审阅。"
    return tools


TOOLS = action_tools()


def review_messages(state, job):
    messages = list(job["messages"])
    # Close every tool call, including earlier actions in this same assistant response.
    for call in messages[-1]["tool_calls"]:
        outcome = "已登记待审，尚未结束。" if call["function"]["name"] == "finish_combat_reply" else "已处理，见本版终局状态。"
        messages.append({"role":"tool","tool_call_id":call["id"],"content":outcome})
    actors = [{k:a[k] for k in ("name","side","hp","max_hp","status","major_wound","can_participate")}
              for a in state["actors"].values()]
    final = {"人物":actors, "物品":[{"名称":v["name"],"持有人":state["actors"][v["holder"]]["name"]
             if v.get("holder") in state["actors"] else None} for v in state["objects"].values()],
             "待处理结果":state.get("resolution"), "最近规则事件":state["events"][-10:]}
    messages.append({"role":"user","content":"本版程序终局状态（主持私有）\n"+packed(final)+"\n\n"+REVIEW})
    return messages


class RoomCombat(runtime.Combat):
    def __init__(self, store, *, agent, reviewer):
        super().__init__(store,agent=agent)
        self.reviewer = reviewer

    def _review(self, sid, state, job, op):
        messages = review_messages(state,job)
        slot = "ending_" + op
        shape = [messages, self.agent.profile, getattr(self.reviewer,"configuration_hash","")]
        saved = self.store._get("evidence",slot)
        if saved:
            if saved["shape"] != fingerprint(shape):
                raise DemoError("战斗结束审阅版本已变更。",503)
            return Verdict.model_validate(saved["value"])
        self.store.reserve(job)
        try:
            reply = self.reviewer.respond(messages, TOOLS)
            if reply.tool_calls:
                raise ValueError("review cannot execute tools")
            decision = Verdict.model_validate_json(reply.content)
            if decision.verdict == "revise" and not decision.feedback.strip():
                raise ValueError("missing feedback")
        except Exception as exc:
            raise DemoError("战斗结束审阅暂未完成，可以继续处理。",503) from exc
        self.store.once(sid,slot,shape,decision.model_dump)
        return decision

    def _tool(self,sid,s,w,name,args,op):
        if name != "finish_combat_reply" or w["request_kind"] != "action" or not isinstance(args,dict):
            return super()._tool(sid,s,w,name,args,op)
        params = dict(args)
        facts = params.pop("facts",None)
        form = Finish.model_validate(params)
        if not form.end_combat:
            if facts is not None:
                raise DemoError("仅结束战斗时填写 facts。",422)
            return super()._tool(sid,s,w,name,params,op)
        if (not isinstance(facts,str) or not 1 <= len(facts.strip()) <= 700
                or not form.reply.strip() or form.rule_refs):
            raise DemoError("结束时请以 facts 提交简短事实（1–700字），reply 提交结尾正文。",422)
        self._check_presented_decision(s,w)
        if (s.get("prelude") and s["prelude"]["stage"] != "outcome"
                or s["steps"] or s["exchange"] and not s["resolution"]):
            raise DemoError("仍有开场、交锋或强制判定待处理。",422)
        decision = self._review(sid,s,w,op)
        if decision.verdict == "revise":
            raise DemoError("结束申请退回。已结算的动作无需重做。修正事实和正文，若仍在交战则继续主持。"+decision.feedback,422)
        result = super()._tool(sid,s,w,name,params,op)
        s["approved_ending"] = {"facts":facts.strip(), "reply":form.reply, "operation":op}
        return result
