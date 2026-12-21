import { exactKeys, recordId } from "./sse.mjs";
import { PageError, roomView } from "./api.mjs?rev=case-1";
import { validateCaseStatus } from './case-status.mjs?rev=case-1';
const version=v=>Number.isSafeInteger(v)&&v>=0;
const demand=v=>{if(!v)throw new PageError('page_protocol_invalid');};
export function validateEntryView(value,room,user){
  demand(exactKeys(value,['schema_version','session','controls','members','opening','case_status'])&&value.schema_version==='entry-view-2');
  const session=roomView(value.session,room),controls=value.controls,members=value.members,opening=value.opening;
  demand(Array.isArray(controls)&&controls.length<=100&&Array.isArray(members)&&members.length<=100);
  const ids=new Set();
  for(const control of controls){
    demand(exactKeys(control,['session_id','character_id','controller_user_id'])&&control.session_id===room&&control.controller_user_id===user);
    recordId(control.character_id);demand(!ids.has(control.character_id));ids.add(control.character_id);
  }
  for(const member of members)demand(exactKeys(member,['session_id','user_id','role','active'])&&member.session_id===room
    &&['owner','player'].includes(member.role)&&member.active===true&&!!recordId(member.user_id));
  demand(exactKeys(opening,['session_id','initialized','current_state_version','initial_state_version'])&&opening.session_id===room
    &&opening.current_state_version===session.state_version&&typeof opening.initialized==='boolean'
    &&(opening.initialized?version(opening.initial_state_version)&&opening.initial_state_version<=session.state_version:opening.initial_state_version===null));
  return [...structuredClone([session,controls,members,opening]),validateCaseStatus(value.case_status)];
}
