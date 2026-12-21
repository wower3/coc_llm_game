// Opt-in isolated HTTP/Chrome verification. Optional deterministic model fixture.
'use strict';
const fs=require('node:fs'),path=require('node:path'),{spawn}=require('node:child_process');
const WebSocket=require('ws');
const release=JSON.parse(fs.readFileSync(path.join(__dirname,'../package.json'),'utf8')).version;
const task=process.env.COMBAT_BROWSER_TEST_TASK||'CHG323';
const questions=process.env.COMBAT_BROWSER_QUESTIONS==='1';
const base=path.resolve(__dirname,'..'),root=path.resolve(base,'../..');
const stamp=new Date().toISOString().replace(/[:.]/g,'-');
const folder=path.join(base,'results/local',`${task}_ui_${stamp}`);fs.mkdirSync(folder,{recursive:true});
const port=Number(process.env.COMBAT_BROWSER_TEST_PORT||15831),origin=`http://127.0.0.1:${port}`;
const report={task,mode:questions?'rules_and_question_model_double':'rules',actual_provider_calls:0,checks:[],screenshots:[],console_errors:[]};
let server,browser,socket,session,next=0;const pending=new Map();
const delay=ms=>new Promise(r=>setTimeout(r,ms));
function check(name,passed,detail){report.checks.push({name,passed:!!passed,detail});if(!passed)throw Error(name+': '+JSON.stringify(detail));}
function send(method,params={},sid=session){const id=++next;return new Promise((resolve,reject)=>{pending.set(id,{resolve,reject});socket.send(JSON.stringify({id,method,params,...(sid?{sessionId:sid}:{})}));});}
async function evaluate(expression){const r=await send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(r.exceptionDetails)throw Error(r.exceptionDetails.exception?.description||r.exceptionDetails.text);return r.result.value;}
async function ready(expression){for(let i=0;i<120;i++){if(await evaluate(expression))return;await delay(100);}throw Error('UI wait timed out: '+expression);}
async function state(){return evaluate("fetch('/api/state').then(r=>r.json())");}
async function click(selector){await evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);await ready("document.getElementById('busy').hidden");check('no UI error',await evaluate("document.getElementById('error').hidden"));}
async function newSession(scenario,loadout,opening='attack',mode='rules'){await click('#settings-open');await evaluate(`document.getElementById('new-mode').value=${JSON.stringify(mode)};document.getElementById('new-scenario').value=${JSON.stringify(scenario)};document.getElementById('new-loadout').value=${JSON.stringify(loadout)};document.getElementById('new-opening').value=${JSON.stringify(opening)};document.getElementById('new-form').requestSubmit()`);await ready("document.getElementById('busy').hidden&&!document.getElementById('settings').open");}
async function screenshot(name){const r=await send('Page.captureScreenshot',{format:'png',captureBeyondViewport:false});const out=path.join(folder,name+'.png');fs.writeFileSync(out,Buffer.from(r.data,'base64'));report.screenshots.push(path.relative(base,out));}
async function run(){
  let occupied=false;try{await fetch(origin+'/healthz',{signal:AbortSignal.timeout(800)});occupied=true;}catch(_){}
  if(occupied)throw Error('Test port already occupied; existing service left untouched');
  const log=fs.openSync(path.join(folder,'server.log'),'a');
  server=spawn(path.join(root,'venv/Scripts/python.exe'),['-X','utf8',path.join(base,questions?'tests/browser_fixture.py':'src/app.py'),'--port',String(port),'--database',path.join(folder,'browser.sqlite3')],{cwd:root,windowsHide:true,stdio:['ignore',log,log]});
  let health;for(let i=0;i<180;i++){try{const r=await fetch(origin+'/healthz',{signal:AbortSignal.timeout(1000)});if(r.ok){health=await r.json();break;}}catch(_){}if(server.exitCode!==null)break;await delay(200);}
  check('temporary MySQL service started',!!health,health);report.health=health;
  check('current version and source',JSON.stringify(health).includes(release)&&JSON.stringify(health).includes('mysql'),health);
  browser=spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',['--headless=new','--disable-gpu','--no-first-run','--no-default-browser-check','--disable-background-networking','--disable-component-update','--disable-sync','--remote-debugging-port=0','--remote-allow-origins=http://localhost','--user-data-dir='+path.join(folder,'profile'),'about:blank'],{windowsHide:true,stdio:['ignore','ignore','pipe']});
  const wsurl=await new Promise((resolve,reject)=>{let stderr='';browser.stderr.on('data',p=>{stderr+=p;const m=stderr.match(/DevTools listening on (ws:\/\/[^\s]+)/);if(m)resolve(m[1]);});browser.on('error',reject);});
  socket=new WebSocket(wsurl);await new Promise((r,j)=>{socket.once('open',r);socket.once('error',j);});
  socket.on('message',raw=>{const m=JSON.parse(raw);if(m.id){const p=pending.get(m.id);if(p){pending.delete(m.id);m.error?p.reject(Error(JSON.stringify(m.error))):p.resolve(m.result);}}else if(m.method==='Runtime.exceptionThrown')report.console_errors.push(m.params.exceptionDetails.text);});
  const tab=await send('Target.createTarget',{url:'about:blank'},null);session=(await send('Target.attachToTarget',{targetId:tab.targetId,flatten:true},null)).sessionId;
  await send('Runtime.enable');await send('Page.enable');
  await send('Emulation.setDeviceMetricsOverride',{width:1440,height:1000,deviceScaleFactor:1,mobile:false});
  await send('Page.navigate',{url:origin});await ready("document.getElementById('mode').textContent!=='正在读取'&&document.getElementById('busy').hidden");
  await newSession('duel','axe');let s=await state();
  check('axe uses current skill20',s.mode==='rules'&&s.model_calls===0&&s.actors.find(a=>a.id==='0').attack_skill.target===20,s.actors.find(a=>a.id==='0').attack_skill);
  check('creation did not roll',s.rolls.length===0);
  await click('#choices button');s=await state();
  check('attack waits for confirmation20',s.confirmation?.target===20&&s.rolls.length===0,s.confirmation);
  await screenshot('axe-confirmation-desktop');
  await click('#modify');s=await state();check('modify preserves no dice',!s.confirmation&&s.rolls.length===0);
  check('own attack withdrawn message',s.history.at(-1).text==='已撤回刚才的攻击方案，现在可以重新选择行动。');
  await click('#choices button');await click('#confirm-roll');s=await state();
  check('confirm produces actual rolls',s.rolls.length>=2,s.rolls.map(r=>({label:r.label,value:r.value})));
  check('rules mode made zero model calls',s.model_calls===0);
  check('modified old attack declaration not repeated',s.history.at(-1).text.split('\n\n').filter(x=>x.includes('声明近战攻击')).length<=1);
  await evaluate("document.getElementById('roll-details').open=true");
  for(const width of [1440,1024,760,390]){
    await send('Emulation.setDeviceMetricsOverride',{width,height:1000,deviceScaleFactor:1,mobile:width===390});await delay(150);
    const geometry=await evaluate("({width:innerWidth,scroll:document.documentElement.scrollWidth,empty:[...document.querySelectorAll('button')].filter(b=>b.offsetParent!==null&&!b.textContent.trim()&&!b.getAttribute('aria-label')).length})");
    check('layout '+width,geometry.scroll<=geometry.width+1&&geometry.empty===0,geometry);await screenshot('game-'+width);
  }
  await send('Emulation.setDeviceMetricsOverride',{width:1440,height:1000,deviceScaleFactor:1,mobile:false});
  await newSession('team','knife');s=await state();
  check('team has four actors and two attack targets',s.actors.length===4&&s.targets.length===2,{actors:s.actors.length,targets:s.targets.length});
  check('enemy HP and skill absent',s.actors.filter(a=>a.side!=='pc').every(a=>!('hp'in a)&&!('max_hp'in a)&&!('brawl'in a)&&!('attack_skill'in a)));
  await click('#refresh');s=await state();check('refresh keeps current team',s.actors.length===4&&s.loadout==='knife'&&s.model_calls===0);
  await screenshot('team-desktop');
  await newSession('duel','axe','defend');s=await state();const originalAttack=s.pending_ref;
  check('incoming attack waits for response',s.allowed.join(',')==='dodge,fight_back'&&s.rolls.length===0);
  await click('#choices button');s=await state();check('dodge plan45 before modify',s.confirmation?.target===45&&s.rolls.length===0);
  await click('#modify');s=await state();
  check('dodge withdrawal message',s.history.at(-1).text==='已撤回你的闪避方案，请重新选择如何回应这次攻击。');
  check('same incoming attack after dodge modification',s.pending_ref===originalAttack&&s.rolls.length===0);
  await screenshot('dodge-modify-desktop');
  await click('#choices button:nth-child(2)');s=await state();check('fight back plan uses axe20',s.confirmation?.target===20&&s.rolls.length===0);
  await click('#modify');s=await state();
  check('fight back withdrawal message',s.history.at(-1).text==='已撤回你的反击方案，请重新选择如何回应这次攻击。'&&s.pending_ref===originalAttack&&s.rolls.length===0);
  await screenshot('fight-back-modify-desktop');
  if(questions){
    await newSession('duel','club','attack','model');s=await state();
    check('both send buttons available',await evaluate("!document.getElementById('ask').disabled&&!document.getElementById('send').disabled&&!document.getElementById('message').disabled"));
    await evaluate("document.getElementById('message').value='先别行动，解释闪避规则。'");await click('#ask');let answered=await state();
    check('question preserves action opportunity',answered.pending_ref===s.pending_ref&&answered.round===s.round&&answered.rolls.length===0&&answered.allowed.join(',')==='attack,pass');
    check('question history and single answer call',answered.history.at(-1).request_kind==='question'&&answered.model_calls===1);
    check('visible inquiry labels',await evaluate("document.getElementById('history').textContent.includes('答疑')&&document.getElementById('history').textContent.includes('询问')"));
    await click('#choices button');s=await state();
    check('model attack opens confirmation',s.confirmation?.target===60&&s.rolls.length===0);
    check('confirmation permits inquiry only',await evaluate("document.getElementById('send').disabled&&!document.getElementById('ask').disabled&&!document.getElementById('message').disabled"));
    await evaluate("document.getElementById('message').value='现在先解释规则，不要替我掷骰。'");await click('#ask');answered=await state();
    check('question preserves exact confirmation',JSON.stringify(answered.confirmation)===JSON.stringify(s.confirmation)&&answered.rolls.length===0);
    await screenshot('question-confirmation-desktop');
    for(const width of [1440,1024,760,390]){
      await send('Emulation.setDeviceMetricsOverride',{width,height:1000,deviceScaleFactor:1,mobile:width===390});await delay(100);
      const g=await evaluate("({width:innerWidth,scroll:document.documentElement.scrollWidth,ask:document.getElementById('ask').getBoundingClientRect().toJSON(),send:document.getElementById('send').getBoundingClientRect().toJSON()})");
      check('question composer layout '+width,g.scroll<=g.width+1&&g.ask.width>0&&g.send.width>0&&g.ask.right<=g.width+1&&g.send.right<=g.width+1,g);
      if(width===390)await screenshot('question-confirmation-mobile');
    }
    await click('#confirm-roll');s=await state();check('confirmation still works after inquiry',s.rolls.length>=2);
    await newSession('duel','club','defend','model');s=await state();
    await evaluate("document.getElementById('message').value='这次攻击怎么闪避？只解释。'");await click('#ask');answered=await state();
    check('incoming attack persists after inquiry',answered.pending_ref===s.pending_ref&&answered.allowed.join(',')==='dodge,fight_back'&&answered.rolls.length===0);
    await newSession('duel','club');check('rules mode disables inquiry',await evaluate("document.getElementById('ask').disabled&&document.getElementById('send').disabled&&document.getElementById('message').disabled"));
    await send('Emulation.setDeviceMetricsOverride',{width:1440,height:1000,deviceScaleFactor:1,mobile:false});
    await newSession('squad','axe','attack','model');s=await state();
    check('squad has six actors and HP30',s.actors.length===6&&s.actors.find(a=>a.id==='0').hp===30&&s.targets.length===3);
    check('squad has no prelisted ground weapon',s.equipment.every(i=>i.holder==='0'));
    await evaluate("document.getElementById('message').value='拾取小刀'");await click('#send');s=await state();
    check('pickup equips knife and retains axe',s.equipment.find(i=>i.name==='小刀').equipped&&s.equipment.find(i=>i.ref==='weapon_0').holder==='0'&&s.actors.find(a=>a.id==='0').attack_skill.target===60);
    await evaluate("document.getElementById('message').value='换回原武器'");await click('#send');s=await state();
    check('held weapon switch updates axe20',s.equipment.find(i=>i.ref==='weapon_0').equipped&&s.equipment.find(i=>i.name==='小刀').holder==='0'&&s.actors.find(a=>a.id==='0').attack_skill.target===20);
    await screenshot('squad-equipment-desktop');
    for(const width of [1440,1024,760,390]){
      await send('Emulation.setDeviceMetricsOverride',{width,height:1000,deviceScaleFactor:1,mobile:width===390});
      check('squad layout '+width,await evaluate("document.documentElement.scrollWidth<=innerWidth+1"));
    }
    await screenshot('squad-mobile');
    await newSession('duel','club','attack','model');
    await send('Page.navigate',{url:origin+'/?scenario=squad&opening=attack&loadout=club'});
    await ready("document.getElementById('case-title').textContent==='仓库外的六人对峙'&&document.getElementById('busy').hidden");
    s=await state();check('explicit squad link replaces other fixture',s.scenario==='squad'&&s.actors.length===6&&s.model_calls===0);
    const squadVersion=s.version;
    await send('Page.reload');await ready("document.getElementById('case-title').textContent==='仓库外的六人对峙'&&document.getElementById('busy').hidden");
    s=await state();check('reloading squad link preserves current encounter',s.version===squadVersion&&s.model_calls===0&&s.scenario==='squad');
    await send('Emulation.setDeviceMetricsOverride',{width:1440,height:1000,deviceScaleFactor:1,mobile:false});
    check('tactics desktop viewport1440',await evaluate('innerWidth===1440'));
    await evaluate("document.getElementById('message').value='测试掩护'");await click('#send');s=await state();
    check('free narrative keeps player main action',s.allowed.join(',')==='attack,pass'&&s.round===1&&s.rolls.length===0);
    check('active ruling displayed without fixed actor areas',s.situations.length===1&&s.actors.every(a=>!('position'in a))&&
      await evaluate("!document.getElementById('situation-details').hidden&&document.getElementById('situations').textContent.includes('周衡')"));
    await evaluate("document.getElementById('message').value='测试跳跃'");await click('#send');s=await state();
    check('general check real40 hard20 before dice',s.confirmation?.kind==='general_check'&&s.confirmation.base_target===40&&s.confirmation.target===20&&s.rolls.length===0);
    check('general check UI retains cost without previewing outcomes',
      !('success' in s.confirmation) && !('failure' in s.confirmation) &&
      await evaluate("(()=>{const text=document.getElementById('confirmation-plan').textContent;return text.includes('困难要求 ≤ 20（原值 40）')&&text.includes('主动行动')&&!/成功：|失败：|undefined/.test(text)})()"));
    const generalCard=JSON.stringify(s.confirmation);
    await evaluate("document.getElementById('message').value='只解释，不要掷骰'");await click('#ask');s=await state();
    check('question preserves general card and cover',JSON.stringify(s.confirmation)===generalCard&&s.situations.length===1&&s.rolls.length===0);
    await screenshot('tactics-general-desktop');
    await send('Emulation.setDeviceMetricsOverride',{width:390,height:1000,deviceScaleFactor:1,mobile:true});
    check('general check mobile has no horizontal overflow',await evaluate('document.documentElement.scrollWidth<=innerWidth+1'));
    await screenshot('tactics-general-mobile');
    await click('#modify');s=await state();
    check('general cancel preserves cover and action',!s.confirmation&&s.situations.length===1&&s.rolls.length===0&&s.allowed.join(',')==='attack,pass');
  }
  check('zero browser exceptions',report.console_errors.length===0,report.console_errors);
  report.passed=true;
}
const timeout=setTimeout(()=>{console.error('Browser test exceeded 120 seconds');if(browser)browser.kill();if(server)server.kill();process.exit(1);},120000);
run().catch(error=>{report.passed=false;report.error=String(error);process.exitCode=1;}).finally(()=>{clearTimeout(timeout);if(socket)socket.close();if(browser)browser.kill();if(server)server.kill();fs.writeFileSync(path.join(folder,'verification.json'),JSON.stringify(report,null,2));console.log(JSON.stringify({folder,passed:report.passed,checks:report.checks.length,screenshots:report.screenshots,error:report.error}));});
