"""Transactional authoring port for MemoryWork; no production storage fallback."""

from copy import deepcopy

from src_test.domain.scenario.releases import ScenarioConflict
from src_test.infrastructure.database.runtime_repository import page, version


class MemoryAuthoring:
    def __init__(self,work):self.work=work
    def now(self):return int(self.work.database.clock())
    def add(self,draft):
        if self.by_version(draft.owner_user_id,draft.scenario_id,draft.version):raise ScenarioConflict('version exists')
        self.work._insert('scenario_drafts',draft.draft_id,deepcopy(draft))
    def get(self,owner,draft_id):
        row=self.work.data['scenario_drafts'].get(draft_id)
        return deepcopy(row) if row and row.owner_user_id==owner else None
    def by_version(self,owner,scenario_id,version):
        return deepcopy(next((r for r in self.work.data['scenario_drafts'].values()
            if (r.owner_user_id,r.scenario_id,r.version)==(owner,scenario_id,version)),None))
    def save(self,draft,*,expected_state_version):
        version(expected_state_version)
        previous=self.get(draft.owner_user_id,draft.draft_id)
        if (previous is None or previous.state_version!=expected_state_version
                or draft.state_version!=expected_state_version+1
                or (previous.scenario_id,previous.version)!=(draft.scenario_id,draft.version)):
            raise ScenarioConflict('authoring version or identity changed')
        self.work.data['scenario_drafts'][draft.draft_id]=deepcopy(draft)
    def list(self,owner,*,after_id='',limit=50):
        page(limit)
        return tuple(deepcopy(r) for key,r in sorted(self.work.data['scenario_drafts'].items())
            if r.owner_user_id==owner and key>after_id)[:limit]
    def add_revision(self,revision):
        self.work._insert('scenario_draft_revisions',(revision.draft_id,revision.revision),deepcopy(revision))
    def revision(self,draft_id,revision):
        version(revision)
        return deepcopy(self.work.data['scenario_draft_revisions'].get((draft_id,revision)))
    def revisions(self,draft_id,*,after_revision=-1,limit=50):
        page(limit)
        if type(after_revision) is not int or after_revision < -1:raise ValueError('invalid revision cursor')
        return tuple(deepcopy(r) for (key,n),r in sorted(self.work.data['scenario_draft_revisions'].items())
            if key==draft_id and n>after_revision)[:limit]
    def add_confirmation(self,confirmation):
        self.work._insert('scenario_draft_confirmations',confirmation.confirmation_id,deepcopy(confirmation))
    def confirmation(self,key):return deepcopy(self.work.data['scenario_draft_confirmations'].get(key))
    def confirmations(self,draft_id,*,after_id='',limit=50):
        page(limit)
        return tuple(deepcopy(r) for key,r in sorted(self.work.data['scenario_draft_confirmations'].items())
            if r.draft_id==draft_id and key>after_id)[:limit]
    def receipt(self,owner,key):return deepcopy(self.work.data['scenario_authoring_receipts'].get((owner,key)))
    def add_receipt(self,receipt):
        self.work._insert('scenario_authoring_receipts',(receipt.owner_user_id,receipt.request_id),deepcopy(receipt))
