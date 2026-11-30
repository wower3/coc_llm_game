"""Append-only reviewed definitions and bindings; no filesystem dependency at runtime."""

from src_test.domain.scenario.releases import ScenarioRelease, SessionBinding
from .runtime_repository import Repository, decode, encode, operation, page


class MySQLReleases(Repository):
    release_type = ScenarioRelease

    @operation
    def now(self):
        return int(self._execute("SELECT UNIX_TIMESTAMP() AS now",fetch=True)[0]["now"])

    @operation
    def add(self,release):
        if type(release) is not self.release_type:
            raise ValueError("release does not belong in this registry")
        definition=release.bundle.definition
        self._execute("INSERT INTO coc_scenario_releases "
            "(release_id,imported_by_user_id,scenario_id,scenario_version,bundle_hash,published_at,payload) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (release.release_id,release.imported_by_user_id,definition.scenario_id,definition.version,release.bundle_hash,
             release.published_at,encode(release.model_dump(mode="json"))))

    @operation
    def get(self,owner,scenario_id,version):
        rows=self._execute("SELECT payload FROM coc_scenario_releases WHERE imported_by_user_id=%s "
            "AND scenario_id=%s AND scenario_version=%s LOCK IN SHARE MODE",(owner,scenario_id,version),fetch=True)
        return self.release_type.model_validate(decode(rows[0]["payload"])) if rows else None

    @operation
    def by_id(self,release_id):
        rows=self._execute("SELECT payload FROM coc_scenario_releases WHERE release_id=%s LOCK IN SHARE MODE",(release_id,),fetch=True)
        return self.release_type.model_validate(decode(rows[0]["payload"])) if rows else None

    @operation
    def list(self,owner, *, limit=100):
        page(limit)
        rows=self._execute("SELECT payload FROM coc_scenario_releases WHERE imported_by_user_id=%s "
            "ORDER BY scenario_id,scenario_version LIMIT %s",(owner,limit),fetch=True)
        return tuple(self.release_type.model_validate(decode(row["payload"])) for row in rows)


class MySQLSessionBindings(Repository):
    @operation
    def add(self,binding):
        row=binding.model_dump()
        keys=tuple(row)
        self._execute("INSERT INTO coc_session_bindings ("+",".join(keys)+") VALUES ("+",".join(["%s"]*len(keys))+")",
                      tuple(row[key] for key in keys))

    @operation
    def get(self,session_id):
        rows=self._execute("SELECT session_id,owner_user_id,request_id,request_hash,release_id,bundle_hash,scenario_id,scenario_version,rules_version "
            "FROM coc_session_bindings WHERE session_id=%s LOCK IN SHARE MODE",(session_id,),fetch=True)
        return SessionBinding.model_validate(rows[0]) if rows else None

    @operation
    def by_request(self,owner,request_id):
        rows=self._execute("SELECT session_id,owner_user_id,request_id,request_hash,release_id,bundle_hash,scenario_id,scenario_version,rules_version "
            "FROM coc_session_bindings WHERE owner_user_id=%s AND request_id=%s FOR UPDATE",(owner,request_id),fetch=True)
        return SessionBinding.model_validate(rows[0]) if rows else None
