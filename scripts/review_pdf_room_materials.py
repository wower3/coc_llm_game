"""Build and exercise the source-first Kimball room material review draft."""

import argparse
from hashlib import sha256
import json
from pathlib import Path


VERSION = "0.2.6-pdf-clean-draft.1"
ROOM_VERSION = "0.2.4-pdf-rooms-draft.1"
ROOT = Path(__file__).resolve().parents[1]
DRAFTS = ROOT / "scenarios/drafts/kimball_missing_books"
OUTPUT = DRAFTS / VERSION / "materials.json"

# Each range owns its source lines. Rooms and cross-references reuse these IDs.
MATERIALS = {
    "intro": ("模组简介", "故事年代与跑团人数。", ((1, 12),)),
    "background": ("守秘人背景", "案件真相与人物往事。", ((13, 26),)),
    "opening": ("金博尔宅 · 委托", "托马斯的委托、报酬和住宿。", ((27, 40),)),
    "directions": ("公开调查方向", "六个调查方向与两人游玩说明。", ((41, 59),)),
    "neighborhood": ("附近街区", "找邻居打听道格拉斯。", ((60, 71),)),
    "cemetery": ("公墓入口与周边", "公墓环境、守墓人和购酒支线。", ((72, 106),)),
    "library": ("图书馆", "旧报道、查找和闭馆。", ((107, 112),)),
    "police": ("警局", "向警方询问案情和旧记录。", ((113, 130),)),
    "newspaper": ("报社", "接洽编辑、查旧刊和未刊笔记。", ((131, 145),)),
    "study": ("金博尔书房", "书架、窗锁和搜索日记。", ((146, 157),)),
    "focus_guide": ("地图与调查方向", "宅邸、公墓地图及后续行动。", ((158, 173), (180, 188))),
    "tombstone": ("特定墓碑旁", "碑旁搜索、循迹和陵墓门前。", ((174, 179), (189, 192))),
    "tunnels": ("地下隧道", "深入隧道或留在地面的后续。", ((193, 200),)),
    "meeting": ("道格拉斯会面", "各路相遇使用的对话。", ((201, 206), (268, 279))),
    "ghouls": ("关于食尸鬼", "生物外貌与背景。", ((207, 213),)),
    "watch": ("夜间监视", "在宅邸或公墓设岗。", ((214, 225),)),
    "attack": ("与人影交锋", "出手、闪避和反击。", ((226, 249),)),
    "aftermath": ("失能与后果", "近观、群体出现和疗养。", ((250, 267),)),
    "ending": ("尾声与报酬", "可能的结案方式、报酬和成长。", ((280, 289),)),
    "jefferson": ("杰弗逊人物卡", "守墓人的性格及规则数值。", ((290, 316),)),
    "douglas": ("道格拉斯人物卡", "道格拉斯的性格及规则数值。", ((317, 346),)),
}

# Current-room material, then author-selected cross-references. Stage material
# is added separately. Neither list records player knowledge or moves anyone.
ROOMS = {
    "location_house": ("金博尔宅", "opening", ("study", "focus_guide", "watch", "tunnels")),
    "location_study": ("金博尔书房", "study", ("focus_guide", "cemetery", "watch")),
    "location_neighborhood": ("附近街区", "neighborhood", ("cemetery", "focus_guide")),
    "location_cemetery": ("公墓入口与周边", "cemetery", ("tombstone", "watch")),
    "location_tombstone": ("特定墓碑旁", "tombstone", ("cemetery", "focus_guide", "tunnels", "meeting")),
    "location_mausoleum": ("陵墓门外", "tombstone", ("tunnels", "focus_guide", "meeting")),
    "location_tunnels": ("地下隧道", "tunnels", ("tombstone", "focus_guide", "meeting", "ghouls")),
    "location_library": ("图书馆", "library", ("newspaper",)),
    "location_police": ("警局", "police", ("cemetery",)),
    "location_newspaper": ("报社", "newspaper", ("library",)),
    "location_asylum": ("疗养院", "aftermath", ("ending",)),
    "town_wine": ("镇上购酒地点", "cemetery", ("police",)),
    "police_detention": ("警局羁押地点", "cemetery", ("police",)),
    "night_watch": ("夜间监视岗", "watch", ("study", "tombstone", "meeting", "attack")),
}

PHASES = {
    "free": ("自由调查", ("directions",)),
    "focus": ("聚焦行动", ()),
    "contact": ("实际接触", ("meeting", "attack", "aftermath", "douglas")),
    "end": ("尾声与结算", ("ending",)),
}

CASES = (
    {"id": "tracks-at-gate", "title": "入口查看脚印", "phase": "free", "room": "location_cemetery",
     "state": "白天，调查员在公墓入口，没和守墓人交谈，没有找到特定墓碑。本轮没有掷骰。",
     "player": "我蹲下来看看地上有没有脚印。"},
    {"id": "tracks-by-grave", "title": "碑旁查看脚印", "phase": "focus", "room": "location_tombstone",
     "state": "白天，守墓人之前已指路，调查员已走到那块墓碑旁。本轮没有掷骰。",
     "player": "我蹲下来看看地上有没有脚印。"},
    {"id": "keep-talking", "title": "第一次交涉失败后继续", "phase": "free", "room": "location_cemetery",
     "state": "白天，调查员在公墓入口。上一轮请守墓人聊聊道格拉斯，普通魅惑明骰结果 78，技能 45，实际失败。守墓人说他还有活要干。本轮没有新骰。",
     "player": "我夸他把墓地打理得真好，说我就问一句，想再争取一下。"},
    {"id": "watch-from-gate", "title": "从公墓入口提出夜间监视", "phase": "focus", "room": "location_cemetery",
     "state": "夜幕刚降，调查员在公墓入口。此前确认了书房窗锁松动，托马斯报告过书失窃。调查员尚未设岗，本夜没有幸运结果。",
     "player": "我找个能看见公墓出口的地方，今晚躲在那里盯着，看有没有人往宅子走。"},
    {"id": "library-no-permission", "title": "从图书馆考虑到报社", "phase": "free", "room": "location_library",
     "state": "调查员仍在图书馆。找旧报道的首次检定失败，尚未去过报社。",
     "player": "那家报社能查旧报吗？我先打听一下过去要怎么办。"},
)


def read_source(source_dir):
    base = DRAFTS / VERSION / "decomposition.json"
    basis = json.loads(base.read_text(encoding="utf-8"))["basis"]
    raw = (source_dir / basis["transcript"]).read_bytes()
    if (sha256(raw).hexdigest() != basis["transcript_sha256"]
            or sha256((source_dir / basis["pdf"]).read_bytes()).hexdigest() != basis["pdf_sha256"]):
        raise ValueError("PDF or transcript differs from the pinned source for this review")
    return basis, raw.decode("utf-8-sig").splitlines()


def assemble(source_dir):
    basis, lines = read_source(source_dir)
    if len(lines) != basis["transcript_lines"]:
        raise ValueError("Unexpected transcript line count")
    materials = {}
    for key, (title, description, ranges) in MATERIALS.items():
        parts = [{"first_line": first, "last_line": last, "text": "\n".join(lines[first - 1:last])}
                 for first, last in ranges]
        materials[key] = {"title": title, "description": description, "parts": parts}
    materials["focus_guide"]["map"] = {
        "file": f"../{ROOM_VERSION}/kimball_map.png", "printed_page": 12, "pdf_page": 13,
        "text": (
            "金博尔宅（1）在图的左侧，道格拉斯的书房（2）在宅邸图示的右下部分。"
            "一条蜿蜒的小径穿过两地之间的树丛，通往图右侧的墓地及墓碑一带。\n"
            "道格拉斯最喜欢的墓碑（3）在公墓的右上部。食尸鬼隧道的标记（4）在那块墓碑的右下方，靠近另一座墓。\n"
            "守秘人参考。图示提供相对方位，实际通路、所需时间及可见范围以本局为准。"
            "特定墓碑和隧道位置按玩家实际观察、获知的指路信息或探索结果披露。"
        ),
    }
    rooms = {key: {"title": title, "first": [first], "directory": list(directory)}
             for key, (title, first, directory) in ROOMS.items()}
    phases = {key: {"title": title, "directory": list(directory)} for key, (title, directory) in PHASES.items()}
    draft = {"scenario_id": "kimball_missing_books", "version": VERSION, "based_on": "0.2.5-pdf-images-draft.1",
             "status": "pending_review",
             "basis": {k: basis[k] for k in ("pdf", "pdf_sha256", "print_pages", "pdf_pages", "transcript",
                                             "transcript_sha256", "transcript_lines")},
             "materials": materials, "rooms": rooms, "phases": phases}
    if reconstruct(draft) != "\n".join(lines):
        raise ValueError("Room material contains missing, repeated or rewritten source lines")
    return draft


def reconstruct(draft):
    spans = sorted((part for item in draft["materials"].values() for part in item["parts"]),
                   key=lambda part: part["first_line"])
    position = 1
    for span in spans:
        if (span["first_line"] != position
                or len(span["text"].split("\n")) != span["last_line"] - position + 1):
            raise ValueError("A source range is missing, overlapping or has changed length")
        position = span["last_line"] + 1
    if position != draft["basis"]["transcript_lines"] + 1:
        raise ValueError("Source ranges do not reach the last line")
    return "\n".join(span["text"] for span in spans)


def body(draft, material_id):
    material = draft["materials"][material_id]
    text = "\n\n".join(part["text"].strip() for part in material["parts"])
    if map_reference := material.get("map"):
        source_link = (f"地图见[原 PDF 书页 {map_reference['printed_page']}]"
                       f"(<{draft['basis']['pdf']}#page={map_reference['pdf_page']}>)。")
        text = text.replace(source_link, "", 1)
        text += "\n\n## 地图文字版\n" + map_reference["text"]
    return text


def packet(draft, room_id, phase_id, state, player):
    room, phase = draft["rooms"][room_id], draft["phases"][phase_id]
    directory = [key for key in dict.fromkeys(phase["directory"] + room["directory"]) if key not in room["first"]]
    items = [{"id": key, "title": draft["materials"][key]["title"],
              "description": draft["materials"][key]["description"]} for key in directory]
    first = "\n\n".join(body(draft, key) for key in room["first"])
    names = "\n".join(f'[{item["id"]}] {item["title"]}｜{item["description"]}' for item in items)
    prompt = f'## 本局\n阶段：{phase["title"]}。位置：{room["title"]}。\n{state}\n\n'
    prompt += f'## 场景材料\n{first}\n\n## 可查材料\n{names or "无"}\n\n## 玩家原话\n{player}'
    return {"first": room["first"], "directory": items, "text": prompt}


def read_material(draft, turn_packet, material_id):
    if material_id not in {item["id"] for item in turn_packet["directory"]}:
        raise ValueError("该材料不在当前目录中。")
    return body(draft, material_id)


def verify(draft):
    for room in draft["rooms"].values():
        assert len(room["first"]) == 1 and room["first"][0] in draft["materials"]
    for group in (*draft["rooms"].values(), *draft["phases"].values()):
        assert len(group["directory"]) == len(set(group["directory"]))
        assert set(group["directory"]) <= draft["materials"].keys()
    cemetery = draft["materials"]["cemetery"]["parts"]
    assert [(part["first_line"], part["last_line"]) for part in cemetery] == [(72, 106)]
    examples = []
    for case in CASES:
        current = packet(draft, case["room"], case["phase"], case["state"], case["player"])
        assert current["text"].endswith(case["player"])
        local = body(draft, current["first"][0])
        assert local in current["text"]
        for item in current["directory"]:
            looked_up = read_material(draft, current, item["id"])
            assert looked_up and looked_up not in current["text"]
            assert set(item) == {"id", "title", "description"}
        try:
            read_material(draft, current, "background")
        except ValueError:
            pass
        else:
            raise AssertionError("Private background unexpectedly included in a test case directory")
        examples.append({**case, "packet": current})
    assert [item["id"] for item in examples[0]["packet"]["directory"]] == ["directions", "tombstone", "watch"]
    assert examples[0]["packet"]["first"] == examples[2]["packet"]["first"] == ["cemetery"]
    assert examples[1]["packet"]["first"] == ["tombstone"]
    assert examples[0]["player"] == examples[1]["player"]
    study = packet(draft, "location_study", "free", "调查员已在书房。", "我想了解宅邸和墓地的方位。")
    map_reference = draft["materials"]["focus_guide"]["map"]
    from_tool = read_material(draft, study, "focus_guide")
    assert map_reference["text"] in from_tool and map_reference["text"] not in study["text"]
    assert "#page=" not in from_tool and ".png" not in from_tool and "![](" not in from_tool
    assert "食尸鬼隧道的标记" not in study["text"]
    return examples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_dir", type=Path)
    parser.add_argument("--examples", type=Path)
    args = parser.parse_args()
    draft = assemble(args.source_dir)
    examples = verify(draft)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(draft, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.examples:
        args.examples.parent.mkdir(parents=True, exist_ok=True)
        args.examples.write_text(json.dumps(examples, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Verified {draft['basis']['transcript_lines']} source lines, {len(draft['materials'])} materials, "
          f"{len(draft['rooms'])} scenes and {len(examples)} packet examples.")


if __name__ == "__main__":
    main()
