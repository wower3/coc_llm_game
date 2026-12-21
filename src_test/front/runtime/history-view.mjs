import { exactKeys, recordId } from './sse.mjs';
import { PageError, visibleMessage } from './api.mjs?rev=case-1';

export function historyPage(value,room,cursor,limit=20){
  const demand=test=>{if(!test)throw new PageError('page_protocol_invalid');};
  demand(exactKeys(value,['schema_version','session_id','state_version','items','cursor','has_more'])&&value.schema_version==='history-page-1'
    &&value.session_id===room&&Number.isSafeInteger(value.state_version)&&value.state_version>=0
    &&Array.isArray(value.items)&&value.items.length<=limit&&typeof value.has_more==='boolean');
  const items=value.items.map(item=>visibleMessage(item));
  demand(items.every(item=>item.payload.state_version<=value.state_version));
  demand(new Set(items.map(item=>item.message_id)).size===items.length);
  demand(value.cursor===(items.length?items.at(-1).message_id:cursor)
    &&(!value.has_more||items.length>0&&value.cursor!==cursor));
  return {items,cursor:value.cursor,has_more:value.has_more};
}

export async function readHistory(api,room,cursor,signal){
  recordId(room);if(cursor!==null)recordId(cursor);
  const query=new URLSearchParams({limit:'20',...(cursor?{after_id:cursor}:{})});
  return historyPage(await api.request(api.roomPath(room)+'/history?'+query,{signal}),room,cursor);
}
