// Current architecture artifact: actual headless Chrome, no game requests.
'use strict';
const fs=require('node:fs'),path=require('node:path'),{pathToFileURL}=require('node:url'),{spawn}=require('node:child_process');
const WebSocket=require('ws');
const base=path.resolve(__dirname,'..'),folder=path.join(base,'results/local','CHG340_architecture_'+Date.now());fs.mkdirSync(folder);
const report={checks:[],screenshots:[],exceptions:[]};let browser,socket,next=0;const pending=new Map();
function send(method,params={},sessionId){const id=++next;return new Promise((resolve,reject)=>{pending.set(id,{resolve,reject});socket.send(JSON.stringify({id,method,params,...(sessionId?{sessionId}:{})}));});}
function check(name,passed){report.checks.push({name,passed:!!passed});if(!passed)throw Error(name);}
const delay=ms=>new Promise(r=>setTimeout(r,ms));
async function run(){
  browser=spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',['--headless=new','--disable-gpu','--no-first-run','--disable-background-networking','--remote-debugging-port=0','--user-data-dir='+path.join(folder,'profile'),'about:blank'],{windowsHide:true,stdio:['ignore','ignore','pipe']});
  const url=await new Promise((resolve,reject)=>{let data='';browser.stderr.on('data',x=>{data+=x;const m=data.match(/DevTools listening on (ws:\/\/[^\s]+)/);if(m)resolve(m[1]);});browser.on('error',reject);});
  socket=new WebSocket(url);await new Promise((r,j)=>{socket.on('open',r);socket.on('error',j);});
  socket.on('message',raw=>{const m=JSON.parse(raw);if(m.id){const p=pending.get(m.id);pending.delete(m.id);m.error?p.reject(Error(m.error.message)):p.resolve(m.result);}else if(m.method==='Runtime.exceptionThrown')report.exceptions.push(m.params);});
  const target=await send('Target.createTarget',{url:pathToFileURL(path.join(base,'docs/战斗Demo架构图.html')).href});
  const {sessionId}=await send('Target.attachToTarget',{targetId:target.targetId,flatten:true});await send('Runtime.enable',{},sessionId);await send('Page.enable',{},sessionId);
  async function evaluate(expression){const r=await send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true},sessionId);if(r.exceptionDetails)throw Error(r.exceptionDetails.text);return r.result.value;}
  for(let i=0;i<80;i++){if(await evaluate("document.querySelectorAll('#flow-tabs button').length===6"))break;await delay(100);}
  check('six current flow tabs',await evaluate("document.querySelectorAll('#flow-tabs button').length===6"));
  check('current release',await evaluate("document.title.includes('0.8.0')"));
  for(const flow of ['narrative','general']){
    await evaluate(`document.querySelector('[data-flow="${flow}"]').click()`);
    check('flow '+flow,await evaluate(`document.querySelector('[data-flow="${flow}"]').getAttribute('aria-selected')==='true'`));
  }
  for(const action of ['acquire_item','take_item','equip_weapon']){
    await evaluate(`document.querySelector('[data-action="${action}"]').click()`);
    check('action '+action,await evaluate(`document.querySelector('[data-action="${action}"]').getAttribute('aria-pressed')==='true'`));
  }
  for(const width of [1440,390]){
    await send('Emulation.setDeviceMetricsOverride',{width,height:1000,deviceScaleFactor:1,mobile:width===390},sessionId);
    check('no overflow '+width,await evaluate('document.documentElement.scrollWidth<=innerWidth+1'));
    const shot=await send('Page.captureScreenshot',{format:'png'},sessionId);const name='architecture-'+width+'.png';fs.writeFileSync(path.join(folder,name),Buffer.from(shot.data,'base64'));report.screenshots.push(name);
  }
  check('no browser exceptions',report.exceptions.length===0);report.passed=true;
}
const timeout=setTimeout(()=>{if(browser)browser.kill();process.exit(1);},45000);
run().catch(e=>{report.passed=false;report.error=String(e);process.exitCode=1;}).finally(()=>{clearTimeout(timeout);if(socket)socket.close();if(browser)browser.kill();fs.writeFileSync(path.join(folder,'verification.json'),JSON.stringify(report,null,2));console.log(JSON.stringify({folder,...report}));});
