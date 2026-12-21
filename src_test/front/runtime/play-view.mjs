import { exactKeys } from "./sse.mjs";
import { PageError, roomView, turnView } from "./api.mjs?rev=case-1";
import { validateCaseStatus } from './case-status.mjs?rev=case-1';

export function validatePlayView(value,room,character) {
  if(!exactKeys(value,["schema_version","session","current","case_status"]) || value.schema_version!=="play-view-2"
      || !exactKeys(value.current,["busy","turn"]) || typeof value.current.busy!=="boolean"
      || !value.current.busy && value.current.turn!==null) throw new PageError("page_protocol_invalid");
  const session=roomView(value.session,room),current=value.current;
  if(current.turn!==null){
    turnView(current.turn,character);
    if(current.turn.base_state_version>session.state_version || current.turn.result_state_version!==null
        && current.turn.result_state_version>session.state_version) throw new PageError("page_protocol_invalid");
  }
  return [structuredClone(session),structuredClone(current),validateCaseStatus(value.case_status)];
}
