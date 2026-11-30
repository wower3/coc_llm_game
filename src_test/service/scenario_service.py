"""Immutable release registry; player routes only return safe summaries."""

from uuid import uuid4

from src_test.domain.game.access import AccessDenied
from src_test.domain.scenario.releases import ConfirmedScenario, ScenarioConflict, ScenarioRelease, ScenarioSummary


class ScenarioService:
    def __init__(self,work_factory):
        self.work_factory=work_factory

    @staticmethod
    def summary(release):
        definition=release.bundle.definition
        return ScenarioSummary(scenario_id=definition.scenario_id,version=definition.version,title=definition.title,
            scope=release.scope,release_id=release.release_id,published_at=release.published_at)

    @staticmethod
    def account(work,actor, *, exclusive=False):
        account=work.accounts.get(actor.user_id,for_update=exclusive)
        if account is None or not account.active:
            raise AccessDenied("access denied")

    @staticmethod
    def require_owned_release(work,actor,scenario_id,version):
        release=work.releases.get(actor.user_id,scenario_id,version)
        if release is None:
            raise AccessDenied("access denied")
        return release

    def import_confirmed(self,actor,bundle:ConfirmedScenario):
        """Trusted maintenance entry; ordinary authoring uses exact saved confirmation."""
        bundle=ConfirmedScenario.model_validate(bundle.model_dump())
        with self.work_factory() as work:
            release=self.import_confirmed_in(work,actor,bundle)
            work.commit()
            return self.summary(release)

    @classmethod
    def import_confirmed_in(cls,work,actor,bundle:ConfirmedScenario):
        """Internal atomic publication; the caller owns the transaction and commit."""
        bundle=ConfirmedScenario.model_validate(bundle.model_dump())
        cls.account(work,actor,exclusive=True)
        definition=bundle.definition
        existing=work.releases.get(actor.user_id,definition.scenario_id,definition.version)
        if existing is not None:
            if existing.bundle_hash!=bundle.bundle_hash:
                raise ScenarioConflict('published version cannot be replaced')
            return existing
        release=ScenarioRelease(release_id='release-'+uuid4().hex,imported_by_user_id=actor.user_id,
            published_at=work.releases.now(),bundle_hash=bundle.bundle_hash,bundle=bundle)
        work.releases.add(release)
        return release

    def list(self,actor, *, limit=100):
        with self.work_factory() as work:
            self.account(work,actor)
            return tuple(self.summary(r) for r in work.releases.list(actor.user_id,limit=limit))

    def get(self,actor,scenario_id,version):
        with self.work_factory() as work:
            self.account(work,actor)
            return self.summary(self.require_owned_release(work,actor,scenario_id,version))

    @staticmethod
    def bound_release(work,session):
        """Server-only GM material; caller holds room authority in this same UoW."""
        binding=work.session_bindings.get(session.session_id)
        if binding is None or (binding.scenario_id,binding.scenario_version,binding.rules_version)!=(
                session.scenario_id,session.scenario_version,session.rules_version):
            raise ScenarioConflict("room has no matching published binding")
        release=work.releases.by_id(binding.release_id)
        if (release is None or release.bundle_hash!=binding.bundle_hash or release.imported_by_user_id!=binding.owner_user_id
                or (release.bundle.definition.scenario_id,release.bundle.definition.version)!=(session.scenario_id,session.scenario_version)):
            raise ScenarioConflict("published room binding changed")
        return release
