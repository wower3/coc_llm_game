"""Render ordered model-facing text from already authorized turn material."""

from .model_messages import encoded


CHECKS_HEADING = "## 本轮已执行的检定"


def check_line(result):
    parts = [f"[{result['check_id']}] {result['text']}"]
    if "roll" in result:
        parts.append(f"实际骰点或数值 {encoded(result['roll'])}")
    if "passed" in result:
        parts.append("成功" if result["passed"] else "失败")
    if "level" in result:
        parts.append(f"结果等级 {result['level']}")
    parts.extend(f"{key}：{encoded(result[key])}" for key in ("operation", "details", "opportunity_id") if key in result)
    return "；".join(parts)


def director_input(packet, catalog, *, semantic):
    scene = dict(packet)
    player = scene.pop("untrusted_player_input")
    combat = scene.pop("combat_return",None)
    sections = [catalog] if catalog else []
    if not semantic:
        sections.append("## 当前场景资料\n" + encoded(scene))
    else:
        guide = scene.pop("scenario_guide_not_history")
        excerpts = scene.pop("original_material_not_history", [])
        hidden_checks = scene.pop("authorized_hidden_checks", [])
        notes = scene.pop("keeper_notes_not_history", [])
        current = scene.pop("runtime_confirmed")
        checks = scene.pop("current_calculations_pending_settlement", [])
        room_directory = scene.pop("room_material_directory", None)
        sections.append("## 主持参考（剧本资料）\n" + "\n\n".join([guide, *excerpts, *hidden_checks]))
        if notes:
            sections.append("## 主持备注\n" + "\n".join(notes))
        sections.append("## 当前状态快照（程序已确认）\n" + current)
        for key, title in (("recent_occurrences", "已发生的相关记录"),
                           ("active_character_knowledge", "当前调查员已获知"),
                           ("investigator_value_reads", "本轮已读取的单项角色数值（自动送审）")):
            lines = scene.pop(key, [])
            if lines:
                sections.append(f"## {title}\n" + "\n".join(lines))
        if checks:
            sections.append(CHECKS_HEADING + "\n" + "\n".join(map(check_line, checks)))
        references = scene.pop("references", {})
        directory = references.get("directory")
        if directory:
            title = "当前可查询引用" if room_directory is None else "本轮可查的状态和事件"
            sections.append(f"## {title}\n" + "\n".join(directory))
            references = {key: value for key, value in references.items() if key != "directory"}
        remembered = scene.pop("derived_memory_not_facts", [])
        if remembered:
            sections.append("## 历史摘要（按来源核对）\n" + "\n".join(
                f"[{row['ref']}] " + "\n".join(row["notes"]) for row in remembered))
        if references:
            sections.append("## 其他可用引用\n" + encoded(references))
        if scene:
            sections.append("## 其他场景资料\n" + encoded(scene))
        if room_directory is not None:
            if "current_scene" in room_directory:
                sections.append("## 本轮结束场景与连接\n" + room_directory.get("scene_field", "scene_after") + "每轮必填实际结束场景的完整中文名。\n"
                    "当前已确认场景：" + room_directory["current_scene"] +
                    ("\n当前场景的离开条件：" + room_directory["exit_condition"] if "exit_condition" in room_directory else "") +
                    "\n直接相连的场景及条件：\n" +
                    ("\n".join(room_directory["connected_scenes"]) or "暂无已配置的相连场景。") +
                    "\n连接仅提供路线依据，是否满足条件并实际抵达由导演及审阅判断。可查材料不表示可以直接移动。")
            if "scene_names" in room_directory:
                sections.append("## 换场使用的中文场景名\nmove_to填写完整中文场景名，由程序映射；查材料仍用材料引用。\n"
                    "本轮目录涉及：" + "、".join(room_directory["scene_names"]) +
                    "。这些名称不表示已经满足进入条件；依据剧本与本局事实判断是否实际抵达。")
            if room_directory.get("cross_scene_destinations"):
                boundary = ("本目录只列已访问且非当前、非邻接的场景；过去访问不表示现在条件满足、秘密已知或已经抵达。"
                            if room_directory.get("cross_scene_visited_only") else
                            "目录存在不表示已访问、已知入口、条件满足或已抵达。")
                sections.append("## 可跨越访问的场景\n" + "\n".join(room_directory["cross_scene_destinations"]) +
                    "\n先按语义核对邻接场景；没有对应或语义相近目标时才查看本目录。需要前往时调用find_scene_route，传完整场景名。" + boundary)
            lines = ["## 本轮可查剧本材料", "首包中的可引用摘录可以直接使用。",
                     "确有需要时调用 read_scenario，ref 填方括号内的编号。"]
            if room_directory["linked"]:
                lines.extend(("当轮关联材料", *room_directory["linked"]))
            if room_directory["destinations"]:
                heading = "公开地点材料（准备换场时查阅）" if "scene_names" in room_directory or "current_scene" in room_directory else "公开目的地（准备换场时查阅）"
                lines.extend((heading, "、".join(room_directory["destinations"]),
                              "实际到达以本局结算为准。"))
            if not (room_directory["linked"] or room_directory["destinations"]):
                lines.append("可用正文已在首包。")
            sections.append("\n".join(lines))
    if combat:
        sections.append("## 最近已发布的守秘人正文\n" + combat["reply"])
    if combat and combat.get("resume"):
        sections.append("## 战后已保存状态\n" + combat["status"])
        sections.append("## 系统自动续接任务\n" + player)
    else:
        sections.append("## 玩家本轮原话\n" + player)
    return "\n\n".join(sections)


def review_notice(feedback):
    sections = ["## 独立审阅退回本轮候选", *feedback["issues"]]
    candidate = feedback.get("rejected_candidate")
    if candidate is not None:
        sections.extend(["### 被退回的候选（待修改）", *candidate["ordered_steps"],
                         *candidate.get("program_operations", ()), *candidate["player_text"]])
    sections.append(feedback["instruction"])
    return "\n\n".join(sections)
