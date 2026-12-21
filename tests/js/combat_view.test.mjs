import test from "node:test";
import assert from "node:assert/strict";
import { choices, mountCombat } from "../../src_test/front/runtime/combat-view.mjs";

test("only offer legal combat actions and bind each target", () => {
  const actions = choices({allowed:["attack","pass"], targets:[{ref:"1",name:"甲"},{ref:"2",name:"乙"}]});
  assert.deepEqual(actions.map(([,c])=>c), [
    {action:"attack",target_ref:"1"}, {action:"attack",target_ref:"2"}, {action:"pass"}]);
  assert.deepEqual(choices({ended:true,allowed:["pass"]}),[]);
});

test("only an unrolled and modifiable confirmation can be cancelled", () => {
  const confirmation={ref:"r",modifiable:true};
  assert.deepEqual(choices({confirmation}).map(([,c])=>c),[
    {action:"confirm",confirmation_ref:"r"},{action:"modify",confirmation_ref:"r"}]);
  confirmation.roll_saved=true;
  assert.equal(choices({confirmation}).length,1);
  assert.deepEqual(choices({paused:true,work_ref:"p",confirmation})[0][1],{action:"continue",work_ref:"p"});
});

class Element {
  constructor(){this.children=[];this.handlers={};this.value="";}
  append(...items){this.children.push(...items);}
  querySelector(){return null;}
  replaceChildren(...items){this.children=items;}
  addEventListener(kind,fn){this.handlers[kind]=fn;}
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const room={phase:"room",identity:{user_id:"u"},room:{session_id:"s",state_version:2},
  initialized:true,story:{items:new Map()},character:"c",connection:"live"};
const battle={status:"active",id:"key",version:1,combat:{actors:[{id:"0",name:"林岚",hp:10,max_hp:10}],
  history:[],rolls:[],allowed:["pass"],decision:"轮到你",round:1,can_question:true}};

function fixture(t,request){
  const elements={};
  const get=id=>elements[id]??=new Element();
  globalThis.document={getElementById:get,createElement:()=>new Element()};
  t.after(()=>{delete globalThis.document;});
  return [get,mountCombat({api:{server:"local",actorPath:()=>"/room",request}})];
}

test("published room switches once, asks without submitting an action, and clears on exit",async t=>{
  const calls=[];
  const [el,sync]=fixture(t,async(path,options)=>{
    calls.push([path,options]);
    return calls.length===1?{status:"pending",id:"key"}:battle;
  });
  sync(room);await tick();sync(room);await tick();
  assert.deepEqual(calls.map(c=>c[0]),["/room/combat","/room/combat/key/prepare"]);
  assert.equal(el("action-form").hidden,true);
  assert.equal(el("combat-form").hidden,false);
  el("combat-text").value="可以闪避吗？";
  el("combat-text").handlers.keydown({key:"Enter",isComposing:true});
  assert.equal(calls.length,2);
  el("combat-ask").handlers.click();await tick();
  assert.equal(calls[2][0],"/room/combat/key/commands");
  assert.equal(calls[2][1].body.request_kind,"question");
  assert.equal(calls[2][1].body.expected_version,1);
  sync({phase:"login"});
  assert.equal(el("combat-form").hidden,true);
  assert.equal(el("combat-log").children.length,0);
});

test("late response from the previous character cannot mount a battle",async t=>{
  let resolve;
  const [el,sync]=fixture(t,()=>new Promise(r=>{resolve=r;}));
  sync(room);sync({phase:"login"});resolve(battle);await tick();
  assert.equal(el("combat-form").hidden,true);
  assert.equal(el("action-form").hidden,false);
});
