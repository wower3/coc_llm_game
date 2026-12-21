/** Bounded retries for committed read views; never replay a mutation. */
import { PageError, RuntimeApi } from './api.mjs?rev=case-1';

const safeRead=(path,options)=>
  (options.method||'GET').toUpperCase()==='GET'&&(path.split('?')[0]==='/auth/me'
    ||/^\/sessions\/[^/]+(?:\/(?:entry-view|history|actions|turns\/[^/]+|characters\/[^/]+\/(?:play-view|dossier|presentation\/[^/]+|commands\/[^/]+)))?$/.test(path.split('?')[0]));

function pause(milliseconds,signal){
  return new Promise((resolve,reject)=>{
    const abort=()=>{clearTimeout(timer);signal?.removeEventListener('abort',abort);reject(new PageError('page_cancelled'));};
    const timer=setTimeout(()=>{signal?.removeEventListener('abort',abort);resolve();},milliseconds);
    signal?.addEventListener('abort',abort,{once:true});if(signal?.aborted)abort();
  });
}

export class ReadRetryApi extends RuntimeApi {
  constructor(server,fetchImpl,wait=pause){super(server,fetchImpl);this.wait=wait;}
  async request(path,options={}){
    for(let attempt=0;;attempt++){
      try{return await super.request(path,options);}
      catch(error){
        const transient=error.code==='page_network_interrupted'||error.code==='service_unavailable'
          ||[429,500,502,503,504].includes(error.status);
        if(attempt>=2||[401,403,409,422].includes(error.status)||!safeRead(path,options)||!transient||options.signal?.aborted)throw error;
        await this.wait(250*2**attempt,options.signal);
        if(options.signal?.aborted)throw new PageError('page_cancelled');
      }
    }
  }
}
