/** Owner-only authoring transport. No credentials, sources or approvals in browser storage. */
import { PageError, RuntimeApi, segment } from './api.mjs?rev=case-1';
import { exactKeys, recordId } from './sse.mjs';

const require = value => { if (!value) throw new PageError('authoring_protocol_invalid'); };
const number = value => Number.isSafeInteger(value) && value >= 0;
const hash = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
export const copy = value => JSON.parse(JSON.stringify(value));

export function draftView(value) {
  require(exactKeys(value, ['draft_id','scenario_id','version','title','state_version','revision','content_hash','status','confirmation_id','release_id']));
  [value.draft_id,value.scenario_id,value.version].forEach(recordId);
  require(typeof value.title === 'string' && value.title.length > 0 && number(value.state_version)
    && number(value.revision) && value.revision <= value.state_version && hash(value.content_hash)
    && ['draft','confirmed','published'].includes(value.status));
  require((value.confirmation_id !== null) === ['confirmed','published'].includes(value.status)
    && (value.release_id !== null) === (value.status === 'published'));
  if (value.confirmation_id !== null) recordId(value.confirmation_id);
  if (value.release_id !== null) recordId(value.release_id);
  return value;
}
export function material(value) {
  require(exactKeys(value,['draft','sources']) && object(value.draft) && Array.isArray(value.sources)
    && value.sources.length > 0 && value.sources.length <= 20 && value.draft.human_confirmed === false);
  const p = value.draft.package;
  require(object(p) && ['1.0','2.0'].includes(p.schema_version) && p.status === 'draft' && typeof p.background === 'string');
  for (const key of ['sources','excerpts','entities','events','constraints','keeper_notes']) require(Array.isArray(p[key]));
  if(p.schema_version==='1.0')require(Array.isArray(p.phases));
  else {
    require(!Object.hasOwn(p,'phases') && object(p.scenes) && object(p.materials) && Array.isArray(p.connections));
    for(const scene of Object.values(p.scenes))require(object(scene) && Array.isArray(scene.first)
      && Array.isArray(scene.directory) && typeof scene.entry_condition==='string' && typeof scene.exit_condition==='string');
    for(const item of Object.values(p.materials))require(object(item) && Array.isArray(item.refs));
  }
  for (const key of ['source_hashes','analysis_notes','review_issues']) require(value.draft[key] !== undefined);
  for (const s of value.sources) require(object(s.document) && typeof s.document.id === 'string' && typeof s.text === 'string'
    && hash(s.text_sha256) && hash(s.file_sha256));
  return value;
}
export function draftDetail(value,id) {
  require(exactKeys(value,['view','material','confirmation'])); draftView(value.view); material(value.material);
  const p = value.material.draft.package;
  require(value.view.draft_id === id && p.scenario_id === value.view.scenario_id && p.version === value.view.version
    && p.title === value.view.title && (value.confirmation !== null) === (value.view.confirmation_id !== null));
  if (value.confirmation) require(value.confirmation.confirmation_id === value.view.confirmation_id);
  return value;
}

export class AuthoringApi extends RuntimeApi {
  draftPath(id) { return '/scenario-drafts/' + segment(id); }
  async drafts(after = '',signal) {
    const values = await this.request('/scenario-drafts?limit=50&after_id=' + encodeURIComponent(after),{signal});
    require(Array.isArray(values) && values.length <= 50); values.forEach(draftView); return values;
  }
  async preparations(after = '',signal) {
    const values = await this.request('/preparations?limit=50&after_id=' + encodeURIComponent(after),{signal});
    require(Array.isArray(values) && values.length <= 50);
    for (const v of values) {
      [v.task_id,v.scenario_id,v.version].forEach(recordId);
      require(typeof v.title === 'string' && typeof v.status === 'string' && number(v.revision)
        && (v.draft_hash === null || hash(v.draft_hash)));
    }
    return values;
  }
  async releases(signal) {
    const values = await this.request('/scenarios',{signal});
    require(Array.isArray(values) && values.length <= 100);
    for (const v of values) { recordId(v.release_id); require(typeof v.title === 'string' && typeof v.version === 'string'); }
    return values;
  }
  async detail(id,signal) { return draftDetail(await this.request(this.draftPath(id),{signal}),id); }
  async revisions(id,after = -1,signal) {
    const values = await this.request(this.draftPath(id)+'/revisions?limit=50&after_revision='+after,{signal});
    require(Array.isArray(values) && values.length <= 50);
    for (const v of values) require(number(v.revision) && hash(v.content_hash) && number(v.created_at));
    return values;
  }
  async confirmations(id,after = '',signal) {
    const values = await this.request(this.draftPath(id)+'/confirmations?limit=50&after_id='+encodeURIComponent(after),{signal});
    require(Array.isArray(values) && values.length <= 50);
    for (const v of values) require(v.draft_id === id && number(v.revision) && hash(v.content_hash)
      && object(v.confirmation) && typeof v.confirmation.evidence?.text === 'string');
    return values;
  }
  async revision(id,revision,signal) {
    const value = await this.request(this.draftPath(id)+'/revisions/'+revision,{signal});
    require(value.draft_id === id && value.revision === revision && hash(value.content_hash)); material(value.material); return value;
  }
  async write(path,method,body,signal) { return draftView(await this.request(path,{method,body,signal})); }
}
