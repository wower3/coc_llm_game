import { DossierSession } from "./dossier-session.mjs?rev=case-1";
import { HistoryFeedClient as FeedClient } from "./history-client.mjs?rev=case-1";
import { validatePresentation } from "./effects.mjs?rev=case-1";
import { segment } from "./api.mjs?rev=case-1";
import { validatePlayView } from "./play-view.mjs?rev=case-1";
import { validateEntryView } from "./entry-view.mjs?rev=case-1";
import { readHistory } from "./history-view.mjs?rev=case-1";
import { ReadRetryApi } from "./read-retry-api.mjs?rev=case-1";

export class EffectsSession extends DossierSession {
  constructor(options = {}) {
    let owner;
    const make = options.feedFactory || (opts => new FeedClient(opts));
    super({ ...options, apiFactory: options.apiFactory || ((server,fetch)=>new ReadRetryApi(server,fetch)), feedFactory: opts => make({ ...opts, consume: async message => {
      const existed = owner.state.story.items.has(message.message_id);
      await opts.consume(message);
      owner.schedulePresentation(message, !existed);
    } }) });
    owner = this; this.fxRead = new Map(); this.fxChain = Promise.resolve();
  }
  stop() { super.stop(); this.fxRead = new Map(); this.fxChain = Promise.resolve(); }
  async readHistory(room,cursor,signal) { return readHistory(this.api,room,cursor,signal); }
  async readRoom(room,user,signal) {
    const value=await this.api.request(this.api.roomPath(room)+"/entry-view",{signal});
    return validateEntryView(value,room,user);
  }
  async readCurrent(room,character,signal) {
    if(!character){
      const [session,,,,caseStatus] = await this.readRoom(room,this.state.identity.user_id,signal);
      return [session,{busy:false,turn:null},caseStatus];
    }
    const value=await this.api.request(this.api.actorPath(room,character)+"/play-view",{signal});
    return validatePlayView(value,room,character);
  }
  async loadHistory(generation = this.generation) {
    await super.loadHistory(generation); this.check(generation);
    // A bounded latest history window restores static cards, never animation.
    for (const message of [...this.state.story.items.values()].slice(-20)) this.schedulePresentation(message, false);
  }
  schedulePresentation(message, live) {
    if (!this.state.character || this.fxRead.has(message.message_id) || this.fxRead.size >= 2000) return;
    this.fxRead.set(message.message_id,true);
    const generation=this.generation, character=this.state.character, room=this.state.room.session_id, signal=this.roomAbort.signal;
    this.fxChain=this.fxChain.then(async () => {
      this.check(generation);
      const value=await this.api.request(this.api.actorPath(room,character)+"/presentation/"+segment(message.message_id),{signal});
      this.check(generation); if (this.state.character !== character) return;
      const data=validatePresentation(value,{room,character,message});
      this.state.presentations ||= new Map(); this.state.presentations.set(message.message_id,{data,live});
      this.state.presentationError=null; this.emit();
    }).catch(error => {
      if (this.generation !== generation) return;
      if ([401,403].includes(error.status)) { this.fail(error); return; }
      this.state.presentationError="效果资料暂时无法读取；叙述和已结算结果不受影响。"; this.emit();
    });
  }
  retryPresentations() {
    this.fxRead.clear();
    for (const message of [...this.state.story.items.values()].slice(-20)) this.schedulePresentation(message,false);
  }
}
