"""Select positions on one authorized page; input and output use UTF-8 JSON."""

import json
import sys


def select(data):
    term = (data["text"] or "").casefold()
    positions, seen = [], set()
    consumed = 0
    for index, row in enumerate(data["rows"]):
        consumed = index + 1
        if term not in row["text"].casefold():
            continue
        key = (row["group"], row["text"])
        if key in seen:
            continue
        seen.add(key)
        positions.append(index)
        if len(positions) == data["limit"]:
            break
    return {"positions": positions, "consumed": consumed}


if __name__ == "__main__":
    result = select(json.loads(sys.stdin.buffer.read()))
    sys.stdout.buffer.write(json.dumps(result).encode("utf-8"))
