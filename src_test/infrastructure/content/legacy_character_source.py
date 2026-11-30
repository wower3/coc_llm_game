"""Read-only, minimal legacy sheet import. No ownership or publication approval."""

from hashlib import sha256
import json
import re

from src_test.domain.game.room_state import CharacterBaseline, CharacterSheet, Vitals


ATTRIBUTES = ("strength", "constitution", "size", "dexterity", "appearance",
              "education", "intelligence", "willpower")


class LegacyCharacterSource:
    def __init__(self, connection_factory, *, table_prefix=""):
        # Maintenance/test configuration only, never a player or Agent argument.
        if table_prefix and not re.fullmatch(r"[a-z][a-z0-9_]{0,30}_", table_prefix):
            raise ValueError("invalid legacy source table prefix")
        self.factory = connection_factory
        self._players = "`" + table_prefix + "players`"
        self._skills = "`" + table_prefix + "skills`"

    def get(self, source_id: str) -> CharacterBaseline | None:
        connection = self.factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cursor.execute("START TRANSACTION READ ONLY")
                # Static column list. Source ID is always a bound value.
                cursor.execute("SELECT id,name,strength,constitution,size,dexterity,appearance,education,"
                               "intelligence,willpower,hit_points,magic_points,sanity,luck "
                               "FROM " + self._players + " WHERE id=%s", (source_id,))
                row = cursor.fetchone()
                if row is None:
                    return None
                cursor.execute("SELECT * FROM " + self._skills + " WHERE id=%s", (source_id,))
                skills = cursor.fetchone()
                if skills is None:
                    raise ValueError("legacy skill sheet is missing; no defaults invented")
            sheet = CharacterSheet(name=row["name"], attributes={key: row[key] for key in ATTRIBUTES},
                skills={key: value for key, value in skills.items()
                        if re.fullmatch(r"skill_\d{3}", key) and value is not None},
                vitals=Vitals(**{key: row[key] for key in ("hit_points", "magic_points", "sanity", "luck")}))
            content = json.dumps(sheet.model_dump(mode="json"), sort_keys=True,
                                 ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            return CharacterBaseline(source_id=source_id,
                source_revision="sha256:" + sha256(content.encode("utf-8")).hexdigest(), sheet=sheet)
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()
