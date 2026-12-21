"""boardgame.io computes flow; Python remains the single authority."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from .contracts import DemoError
from .storage import packed

BASE = Path(__file__).resolve().parents[1]

class Flow:
    def __init__(self):
        self.node = os.environ.get("COC_COMBAT_NODE") or shutil.which("node")
        if not self.node and Path("D:/software/NodeJS/node.exe").is_file():
            self.node = "D:/software/NodeJS/node.exe"
        if not self.node or not (BASE / "node_modules/boardgame.io").is_dir():
            raise RuntimeError("战斗Demo需要已安装的Node和boardgame.io依赖")

    def run(self, payload):
        try:
            process = subprocess.run([self.node, str(BASE / "src/flow.cjs")], input=packed(payload)+"\n",
                capture_output=True, text=True, encoding="utf-8", timeout=10,
                creationflags=0x08000000 if os.name == "nt" else 0)
            result = json.loads(process.stdout)
            if process.returncode or not result.get("ok"):
                raise ValueError()
            return result["state"]
        except (ValueError, OSError, subprocess.SubprocessError):
            raise DemoError("战斗流程暂未完成，保留当前操作后继续。", 503) from None

    def initial(self, actors, *, opening=False, lots=None, skills=None):
        # Draw once before calling the pure JS reducer. The saved order survives reloads.
        if lots is None:
            import secrets
            ids = list(actors)
            secrets.SystemRandom().shuffle(ids)
            lots = {key: index for index,key in enumerate(ids)}
        if skills is None:
            skills = {key:a.get("skills",{}).get("brawl",0) for key,a in actors.items()}
        return self.run({"op":"initial", "opening":opening, "participants":[
            {"id":key,"dex":a["dex"],"side":a["side"],"combatSkill":skills[key],
             "lot":lots[key],"can_participate":a.get("can_participate",a.get("status","active")=="active")}
            for key,a in actors.items()]})

    def move(self, state, player, move, *args):
        return self.run({"op":"move","state":state,"player":player,"move":move,"args":args})
