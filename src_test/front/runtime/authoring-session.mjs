/** Explicit save/review/publish lifecycle; no semantic approval or plot decisions. */
import { AuthoringApi, copy } from './authoring-api.mjs?rev=case-1';
import { PageError } from './api.mjs?rev=case-1';

const empty = () => ({identity:null,busy:false,error:null,notice:null,drafts:[],preparations:[],releases:[],detail:null,
  editor:null,editorVersion:0,dirty:false,review:null,conflict:false,remote:null,revisions:[],confirmations:[],historical:null,
  pending:null,moreDrafts:false,morePreparations:false});
export const binding = view => ({expected_state_version:view.state_version,expected_content_hash:view.content_hash});
export const statusLabel = status => ({draft:'待审核',confirmed:'已确认',published:'已发布',awaiting_review:'准备完成',
  queued:'等待准备',processing:'正在准备',failed:'准备已暂停',cancelled:'已取消'}[status] || '等待处理');

export class AuthoringSession {
  constructor({changed = () => {},apiFactory = server => new AuthoringApi(server),newId = () => crypto.randomUUID()} = {}) {
    this.changed=changed; this.apiFactory=apiFactory; this.newId=newId; this.generation=0; this.state=empty();
  }
  emit() { this.changed(this.state); }
  clear() { this.generation++; this.controller?.abort(); this.api?.clear(); this.state=empty(); this.emit(); }
  check(epoch) { if (this.generation !== epoch || this.controller?.signal.aborted) throw new PageError('page_cancelled'); }
  guard() { if (this.state.busy) throw new PageError('authoring_busy'); if (this.state.pending) throw new PageError('authoring_pending'); }
  fail(error) {
    if (error?.code === 'page_cancelled') return;
    if ([401,403].includes(error?.status)) { this.clear(); this.state.error='page_access_lost'; }
    else this.state.error=error?.code || 'page_request_failed';
    this.emit();
  }
  async run(action) {
    const epoch=this.generation; this.state.busy=true; this.state.error=null; this.emit();
    try { const result=await action(epoch); this.check(epoch); return result; }
    catch (error) { this.fail(error); return null; }
    finally { if (this.generation === epoch) { this.state.busy=false; this.emit(); } }
  }
  async login(server,login,password) {
    this.clear(); this.api=this.apiFactory(server); this.controller=new AbortController();
    return this.run(async epoch => {
      const identity=await this.api.login(login,password,this.controller.signal); this.check(epoch);
      this.state.identity=identity; await this.catalog(epoch);
    });
  }
  async logout() { const request=this.api?.request('/auth/logout',{method:'POST'}); this.clear(); try { await request; } catch { /* Already locally cleared. */ } }
  async catalog(epoch) {
    const [drafts,preparations,releases]=await Promise.all([this.api.drafts('',this.controller.signal),
      this.api.preparations('',this.controller.signal),this.api.releases(this.controller.signal)]);
    this.check(epoch); Object.assign(this.state,{drafts,preparations,releases,moreDrafts:drafts.length===50,morePreparations:preparations.length===50});
  }
  async refresh() { this.guard(); return this.run(epoch => this.catalog(epoch)); }
  async more(kind) {
    this.guard(); return this.run(async epoch => {
      const old=this.state[kind],key=kind === 'drafts'?'draft_id':'task_id';
      const rows=await this.api[kind](old.at(-1)?.[key] || '',this.controller.signal); this.check(epoch);
      const seen=new Set(old.map(r=>r[key])); this.state[kind]=[...old,...rows.filter(r=>!seen.has(r[key]))];
      this.state[kind === 'drafts'?'moreDrafts':'morePreparations']=rows.length===50;
    });
  }
  setDetail(detail) {
    Object.assign(this.state,{detail,editor:copy(detail.material.draft.package),editorVersion:this.state.editorVersion+1,
      dirty:false,review:null,conflict:false,remote:null,revisions:[],confirmations:[],historical:null});
  }
  discardEdits() { this.guard(); if (this.state.detail) { this.setDetail(this.state.detail); this.emit(); } }
  async open(id,{discard=false} = {}) {
    this.guard(); if (this.state.dirty && !discard) throw new PageError('authoring_unsaved');
    return this.run(async epoch => { const detail=await this.api.detail(id,this.controller.signal); this.check(epoch); this.setDetail(detail); });
  }
  edit(change,{rebuild=false} = {}) {
    this.guard(); if (!this.state.editor || this.state.detail.view.status === 'published') throw new PageError('authoring_readonly');
    change(this.state.editor); this.state.dirty=true; this.state.review=null; this.state.notice=null;
    if (rebuild) this.state.editorVersion++; this.emit();
  }
  prepareReview() {
    this.guard(); const view=this.state.detail?.view;
    if (!view || this.state.dirty || this.state.conflict || view.status !== 'draft') throw new PageError('authoring_save_first');
    this.state.review={draft_id:view.draft_id,...binding(view)}; this.emit();
  }
  cancelReview() { this.state.review=null; this.emit(); }
  async save() {
    this.guard(); const view=this.state.detail?.view;
    if (!view || !this.state.dirty || view.status === 'published') throw new PageError('authoring_save_first');
    return this.start('save',this.api.draftPath(view.draft_id),'PUT',{...binding(view),package:copy(this.state.editor)});
  }
  async confirm(scope,statement) {
    this.guard(); const v=this.state.detail?.view,r=this.state.review;
    if (!v || !r || this.state.dirty || this.state.conflict || r.draft_id!==v.draft_id
        || r.expected_state_version!==v.state_version || r.expected_content_hash!==v.content_hash) throw new PageError('authoring_review_changed');
    return this.start('confirm',this.api.draftPath(v.draft_id)+'/confirm','POST',{...r,scope,review_statement:statement.trim()},['draft_id']);
  }
  async publish() {
    this.guard(); const v=this.state.detail?.view;
    if (!v || this.state.dirty || this.state.conflict || v.status!=='confirmed') throw new PageError('authoring_confirm_first');
    return this.start('publish',this.api.draftPath(v.draft_id)+'/publish','POST',{...binding(v),confirmation_id:v.confirmation_id});
  }
  async fork(version) {
    this.guard(); const v=this.state.detail?.view;
    if (!v || this.state.dirty) throw new PageError('authoring_save_first');
    return this.start('fork',this.api.draftPath(v.draft_id)+'/fork','POST',{...binding(v),new_version:version.trim()});
  }
  async deriveRelease(release,version) {
    this.guard(); if (this.state.dirty) throw new PageError('authoring_unsaved');
    return this.start('derive','/scenario-drafts','POST',{source_kind:'release',release_id:release.release_id,new_version:version.trim()});
  }
  async importPrepared(preparation) {
    this.guard(); if (this.state.dirty) throw new PageError('authoring_unsaved');
    if (preparation.status!=='awaiting_review' || !preparation.draft_hash) throw new PageError('authoring_not_ready');
    return this.start('import','/scenario-drafts','POST',{source_kind:'preparation',preparation_task_id:preparation.task_id,
      preparation_draft_hash:preparation.draft_hash});
  }
  async start(kind,path,method,body,exclude=[]) {
    const data=copy(body); for (const key of exclude) delete data[key];
    this.state.pending={kind,path,method,body:{...data,request_id:this.newId()},receipt:null}; this.state.review=null;
    return this.resume();
  }
  async retry() {
    if (this.state.busy || !this.state.pending) throw new PageError('authoring_no_pending');
    return this.resume();
  }
  async resume() {
    return this.run(async epoch => {
      const pending=this.state.pending;
      if (!pending.receipt) {
        try { pending.receipt=await this.api.write(pending.path,pending.method,pending.body,this.controller.signal); }
        catch (error) {
          this.check(epoch);
          if (error.status >= 400 && error.status < 500) {
            this.state.pending=null; this.state.conflict=error.status === 409;
            if (this.state.conflict) error=new PageError('authoring_conflict',409);
          }
          throw error;
        }
      }
      this.check(epoch);
      const detail=await this.api.detail(pending.receipt.draft_id,this.controller.signal); this.check(epoch);
      await this.catalog(epoch); this.check(epoch);
      this.state.pending=null; this.setDetail(detail);
      this.state.notice=({save:'修改已保存，请重新审核当前稿。',confirm:'当前保存稿已确认，可以单独发布。',publish:'版本已发布，可用于新的跑团。',
        fork:'新版本已建立，请重新审核。',derive:'修订版已建立，没有继承旧确认。',import:'准备结果已加入草稿库，等待审核。'})[pending.kind];
    });
  }
  async compareRemote() {
    this.guard(); const id=this.state.detail?.view.draft_id;
    return this.run(async epoch => { const detail=await this.api.detail(id,this.controller.signal); this.check(epoch); this.state.remote=detail; });
  }
  loadRemote() { this.guard(); if (this.state.remote) { this.setDetail(this.state.remote); this.emit(); } }
  async history({more=false} = {}) {
    this.guard(); const id=this.state.detail?.view.draft_id;
    return this.run(async epoch => {
      const [revisions,confirmations]=await Promise.all([this.api.revisions(id,more?(this.state.revisions.at(-1)?.revision ?? -1):-1,this.controller.signal),
        this.api.confirmations(id,more?(this.state.confirmations.at(-1)?.confirmation_id || ''):'',this.controller.signal)]);
      this.check(epoch);
      this.state.revisions=more?[...this.state.revisions,...revisions]:revisions;
      this.state.confirmations=more?[...this.state.confirmations,...confirmations]:confirmations;
    });
  }
  async inspectRevision(revision) {
    this.guard(); const id=this.state.detail?.view.draft_id;
    return this.run(async epoch => { const value=await this.api.revision(id,revision,this.controller.signal); this.check(epoch); this.state.historical=value; });
  }
  restoreHistorical() {
    this.guard(); if (!this.state.historical || this.state.detail.view.status==='published') throw new PageError('authoring_readonly');
    this.edit(p=>{
      const historical=copy(this.state.historical.material.draft.package);
      if (!Object.hasOwn(historical,'hidden_checks')) delete p.hidden_checks;
      Object.assign(p,historical);
    },{rebuild:true});
    this.state.historical=null; this.emit();
  }
}
