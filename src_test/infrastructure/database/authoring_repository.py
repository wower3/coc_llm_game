"""Owner-scoped draft heads and append-only content, confirmation and request records."""

from src_test.domain.scenario.authoring import AuthoringDraft, AuthoringReceipt, DraftConfirmation, DraftRevision
from src_test.domain.scenario.releases import ScenarioConflict
from .runtime_repository import Repository, decode, encode, operation, page, version


class MySQLAuthoring(Repository):
    def _one(self,model,sql,params):
        rows=self._execute(sql,params,fetch=True)
        return model.model_validate(decode(rows[0]['payload'])) if rows else None

    @operation
    def now(self):return int(self._execute('SELECT UNIX_TIMESTAMP() AS now',fetch=True)[0]['now'])

    @operation
    def add(self,draft):
        self._execute('INSERT INTO coc_scenario_drafts '
            '(draft_id,owner_user_id,scenario_id,scenario_version,state_version,payload) VALUES (%s,%s,%s,%s,%s,%s)',
            (draft.draft_id,draft.owner_user_id,draft.scenario_id,draft.version,draft.state_version,encode(draft.model_dump(mode='json'))))

    @operation
    def get(self,owner,draft_id):
        return self._one(AuthoringDraft,'SELECT payload FROM coc_scenario_drafts '
            'WHERE owner_user_id=%s AND draft_id=%s FOR UPDATE',(owner,draft_id))

    @operation
    def by_version(self,owner,scenario_id,version):
        return self._one(AuthoringDraft,'SELECT payload FROM coc_scenario_drafts '
            'WHERE owner_user_id=%s AND scenario_id=%s AND scenario_version=%s FOR UPDATE',(owner,scenario_id,version))

    @operation
    def save(self,draft,*,expected_state_version):
        version(expected_state_version)
        if draft.state_version!=expected_state_version+1:raise ScenarioConflict('authoring version must advance once')
        count,_=self._execute('UPDATE coc_scenario_drafts SET state_version=%s,payload=%s '
            'WHERE draft_id=%s AND owner_user_id=%s AND scenario_id=%s AND scenario_version=%s AND state_version=%s',
            (draft.state_version,encode(draft.model_dump(mode='json')),draft.draft_id,draft.owner_user_id,
             draft.scenario_id,draft.version,expected_state_version))
        if count!=1:raise ScenarioConflict('authoring version or identity changed')

    @operation
    def list(self,owner,*,after_id='',limit=50):
        page(limit)
        rows=self._execute('SELECT payload FROM coc_scenario_drafts WHERE owner_user_id=%s AND draft_id>%s '
            'ORDER BY draft_id LIMIT %s',(owner,after_id,limit),fetch=True)
        return tuple(AuthoringDraft.model_validate(decode(r['payload'])) for r in rows)

    @operation
    def add_revision(self,revision):
        self._execute('INSERT INTO coc_scenario_draft_revisions (draft_id,revision,content_hash,payload) VALUES (%s,%s,%s,%s)',
            (revision.draft_id,revision.revision,revision.content_hash,encode(revision.model_dump(mode='json'))))

    @operation
    def revision(self,draft_id,revision):
        version(revision)
        return self._one(DraftRevision,'SELECT payload FROM coc_scenario_draft_revisions '
            'WHERE draft_id=%s AND revision=%s',(draft_id,revision))

    @operation
    def revisions(self,draft_id,*,after_revision=-1,limit=50):
        page(limit)
        if type(after_revision) is not int or after_revision < -1:raise ValueError('invalid revision cursor')
        rows=self._execute('SELECT payload FROM coc_scenario_draft_revisions WHERE draft_id=%s AND revision>%s '
            'ORDER BY revision LIMIT %s',(draft_id,after_revision,limit),fetch=True)
        return tuple(DraftRevision.model_validate(decode(r['payload'])) for r in rows)

    @operation
    def add_confirmation(self,confirmation):
        self._execute('INSERT INTO coc_scenario_draft_confirmations (confirmation_id,draft_id,revision,payload) VALUES (%s,%s,%s,%s)',
            (confirmation.confirmation_id,confirmation.draft_id,confirmation.revision,encode(confirmation.model_dump(mode='json'))))

    @operation
    def confirmation(self,confirmation_id):
        return self._one(DraftConfirmation,'SELECT payload FROM coc_scenario_draft_confirmations WHERE confirmation_id=%s',
            (confirmation_id,))

    @operation
    def confirmations(self,draft_id,*,after_id='',limit=50):
        page(limit)
        rows=self._execute('SELECT payload FROM coc_scenario_draft_confirmations '
            'WHERE draft_id=%s AND confirmation_id>%s ORDER BY confirmation_id LIMIT %s',
            (draft_id,after_id,limit),fetch=True)
        return tuple(DraftConfirmation.model_validate(decode(r['payload'])) for r in rows)

    @operation
    def receipt(self,owner,request_id):
        return self._one(AuthoringReceipt,'SELECT payload FROM coc_scenario_authoring_receipts '
            'WHERE owner_user_id=%s AND request_id=%s',(owner,request_id))

    @operation
    def add_receipt(self,receipt):
        self._execute('INSERT INTO coc_scenario_authoring_receipts (owner_user_id,request_id,request_hash,payload) VALUES (%s,%s,%s,%s)',
            (receipt.owner_user_id,receipt.request_id,receipt.request_hash,encode(receipt.model_dump(mode='json'))))
