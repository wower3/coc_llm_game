"""Read only the weapon catalogue using existing local configuration.

Never read player/room rows, write MySQL, or print/save connection credentials.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
import pymysql
from src_test.config.settings import load_settings

COLUMNS = ("id", "name", "skill_used", "damage", "use_range", "penetration", "ammo_capacity", "malfunction_rating")


def capture(output):
    if output.exists():
        raise SystemExit("快照已存在，请通过--output指定新的文件；现有证据保持。")
    s = load_settings().database
    s.require_connection()
    with pymysql.connect(host=s.host, port=s.port, user=s.user, password=s.password,
            database=s.database, charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
            connect_timeout=5, read_timeout=10) as db:
        try:
            with db.cursor() as cursor:
                cursor.execute("START TRANSACTION READ ONLY")
                cursor.execute("SELECT id,name,skill_used,damage,use_range,penetration,ammo_capacity,malfunction_rating FROM weapons ORDER BY id")
                rows = cursor.fetchall()
                cursor.execute("SELECT column_name,column_comment FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name=%s ORDER BY ordinal_position", ("weapons",))
                comments = cursor.fetchall()
        finally:
            db.rollback()
    data = {"source": "read_only_MySQL_weapons_catalog", "fetched_at": datetime.now(timezone.utc).isoformat(),
            "columns": COLUMNS, "rows": rows, "column_comments": comments,
            "rows_sha256": hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode()).hexdigest()}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"rows": len(rows), "path": str(output), "rows_sha256": data["rows_sha256"]}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "demos/combat/results/local/CHG316_weapons_catalog.json")
    args = parser.parse_args()
    try:
        capture(args.output)
    except (pymysql.Error, ValueError) as error:
        raise SystemExit("只读目录查询未完成，请检查本机配置；错误类型：" + type(error).__name__) from None
