import { EffectQueue, resources, loadPreferences, savePreferences } from "./effects.mjs?rev=case-1";
const levels={critical:"大成功",extreme:"极难成功",hard:"困难成功",regular:"常规成功",failure:"失败",fumble:"大失败"};
const kinds={dice:"骰子结果",percentile:"百分骰检定",sanity:"理智检定",magic_spend:"魔法消耗"};
const noteKinds={observation:"观察",npc_statement:"人物说法",player_hypothesis:"待核实推测",rule_result:"规则记录",world_change:"变化记录",mixed:"综合记录"};
const node=(tag,cls,text)=>{ const e=document.createElement(tag);e.className=cls;e.textContent=text;return e; };
export function createEffectsView(app,storage) {
  const $=id=>document.getElementById(id), media=matchMedia("(prefers-reduced-motion: reduce)");
  let scope=null, audio=null, prefs=loadPreferences(storage), animations=new Set(), recordCount=0, knowledgeCard=null, knowledgeCount=0;
  function recordSummary() {
    const panel=$("effect-records-panel");
    if (!panel) return;
    panel.hidden=recordCount===0 && knowledgeCount===0;
    $("effect-records-count").textContent=[recordCount ? recordCount+" 次检定" : "",
      knowledgeCount ? knowledgeCount+" 条相关记录" : ""].filter(Boolean).join(" · ");
  }
  const tone=()=>{
    if (prefs.muted || document.hidden) return;
    try {
      if (!audio || audio.state!=="running") return;
      const o=audio.createOscillator(),gain=audio.createGain();o.connect(gain);gain.connect(audio.destination);
      o.frequency.value=196;gain.gain.setValueAtTime(.035,audio.currentTime);gain.gain.exponentialRampToValueAtTime(.001,audio.currentTime+.18);
      o.start();o.stop(audio.currentTime+.2);
    } catch { /* Sound is optional. */ }
  };
  const queue=new EffectQueue({
    staticEffect:e=>{
      if (e.kind==="scene") { $("play").dataset.scene=e.resource_id;$("scene-resource").textContent=resources[e.resource_id]; return; }
      if(e.kind==="knowledge" && knowledgeCard){
        knowledgeCard.dataset.effectId=e.effect_id;
        knowledgeCard.querySelector('button').textContent="调查笔记 · "+(++knowledgeCount)+" 条相关记录";
        recordSummary();
        return;
      }
      const card=node("article","effect-card","");card.dataset.effectId=e.effect_id;
      if(e.kind==="dice") {
        card.append(node("span","effect-caption",kinds[e.check_kind]),node("strong","effect-value",e.value),
          node("span","effect-result",[levels[e.level],e.loss===null?null:"理智损失 "+e.loss].filter(Boolean).join(" · ")));
      } else {
        knowledgeCount=1;knowledgeCard=card;
        const button=node("button","effect-note","调查笔记 · 1 条相关记录");button.type="button";
        button.addEventListener("click",()=>document.querySelector('[data-workspace="notes"]').click());card.append(button);
      }
      const scroll=$("story-scroll"),following=scroll.scrollHeight-scroll.clientHeight-scroll.scrollTop<90;
      $("effect-records").append(card);
      if(e.kind==='dice' && ++recordCount>12){const oldest=[...$("effect-records").children].find(n=>n!==knowledgeCard);oldest?.remove();recordCount--;}
      recordSummary();
      if(following)scroll.scrollTop=scroll.scrollHeight;
    },
    play:async(e,signal)=>{
      if(document.hidden||signal.aborted)return;
      const target=e.kind==="scene"?$("current-scene"):[...$("effect-records").children].find(n=>n.dataset.effectId===e.effect_id);
      if(!target?.animate)return;
      const motion=target.animate(e.kind==="dice"?[{opacity:.4,transform:"translateY(5px)"},{opacity:1,transform:"translateY(0)"}]:[{opacity:.4},{opacity:1}],{duration:e.kind==="scene"?500:360,easing:"ease-out"});
      animations.add(motion);const abort=()=>motion.cancel();signal.addEventListener("abort",abort,{once:true});tone();
      try{await motion.finished;}catch{}finally{animations.delete(motion);signal.removeEventListener("abort",abort);}
    }
  });
  function preferences(){
    queue.setReduced(prefs.reduced||media.matches);$("effects-reduced").checked=prefs.reduced;$("effects-muted").checked=prefs.muted;
    $("effects-preference-note").textContent=media.matches?"已遵循系统的减少动态设置。":"可跳过效果，结果仍会保留。";
    for(const motion of animations)if(queue.reduced)motion.cancel();
  }
  const settings = $("game-settings");
  settings?.addEventListener("keydown", event => {
    if (event.key !== "Escape" || !settings.open) return;
    settings.open = false; settings.querySelector("summary").focus(); event.preventDefault();
  });
  document.addEventListener("pointerdown", event => {
    if (settings?.open && !settings.contains(event.target)) settings.open = false;
  });
  $("effects-skip").addEventListener("click",()=>queue.skip());
  $("effects-retry").addEventListener("click",()=>app.retryPresentations());
  for(const [id,key] of [["effects-muted","muted"],["effects-reduced","reduced"]])$(id).addEventListener("change",()=>{
    prefs[key]=$(id).checked;
    if(!prefs.muted){try{audio ||= new AudioContext();void audio.resume();}catch{}}
    const saved=savePreferences(storage,prefs);preferences();if(!saved)$("effects-preference-note").textContent="设置仅在当前页面生效。";
  });
  media.addEventListener("change",preferences);document.addEventListener("visibilitychange",()=>{if(document.hidden)queue.skip();});preferences();
  return state=>{
    const next=state.phase==="room"?JSON.stringify([app.api.server,state.identity.user_id,state.room.session_id,state.character]):null;
    if(scope!==next){queue.clear();scope=next;recordCount=0;knowledgeCard=null;knowledgeCount=0;$("effect-records").replaceChildren();const panel=$("effect-records-panel");if(panel)panel.open=false;recordSummary();delete $("play").dataset.scene;$("scene-resource").textContent="";}
    if(!next)return;
    $("effects-error").hidden=!state.presentationError;$("effects-error-text").textContent=state.presentationError||"";
    for(const item of state.presentations?.values()||[])for(const effect of item.data.effects){
      try{queue.add(effect,{live:item.live});}catch{queue.skip();$("effects-error").hidden=false;$("effects-error-text").textContent="效果记录已达容量或内容不一致，请重新进入房间。";}
    }
  };
}
