import test from 'node:test';
import assert from 'node:assert/strict';
import {currentSceneLabel, renderCurrentScene} from '../../src_test/front/runtime/current-scene.mjs';

const state = () => ({phase:'room', initialized:true, character:'actor-a', room:{session_id:'room-a',state_version:4},
  dossier:{room:'room-a',character:'actor-a',version:4,status:'ready',data:{current_scene:{location_id:'cemetery',name:'公墓入口与周边'}}}});

test('scene stays at confirmed location during a requested move and changes with its new snapshot', () => {
  const s=state(); s.turn={pending:{public_prompt:'前往图书馆'}};
  assert.equal(currentSceneLabel(s),'公墓入口与周边');
  s.room.state_version=5; assert.equal(currentSceneLabel(s),'正在读取场景……');
  s.dossier={...s.dossier,version:5,data:{current_scene:{location_id:'library',name:'图书馆'}}};
  assert.equal(currentSceneLabel(s),'图书馆');
});
test('a different room or investigator never reuses the previous scene title', () => {
  for(const [key,value] of [['room','room-b'],['character','actor-b']]) {
    const s=state(); s.dossier[key]=value; assert.equal(currentSceneLabel(s),'正在读取场景……');
  }
  const s=state(); s.phase='signed_out'; assert.equal(currentSceneLabel(s),null);
});
test('missing, loading and failed scene records are explicit', () => {
  const s=state(); s.dossier.data.current_scene=null; assert.equal(currentSceneLabel(s),'尚未确认场景');
  s.dossier.data=null; s.dossier.status='loading'; assert.equal(currentSceneLabel(s),'正在读取场景……');
  s.dossier.status='error'; assert.equal(currentSceneLabel(s),'场景暂时无法读取');
});
test('scene text is rendered as text and the badge clears outside the room', () => {
  const strong={textContent:''}; const target={hidden:true,querySelector:()=>strong};
  const s=state(); s.dossier.data.current_scene.name='<img src=x onerror=alert(1)>';
  renderCurrentScene(target,s); assert.equal(strong.textContent,s.dossier.data.current_scene.name); assert.equal(target.hidden,false);
  s.phase='lobby'; renderCurrentScene(target,s); assert.equal(target.hidden,true); assert.equal(strong.textContent,'');
});
