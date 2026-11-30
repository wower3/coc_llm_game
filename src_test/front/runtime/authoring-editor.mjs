/** Data-entry schema for generic scenario definitions, never a plot router. */
export const sections = [
  ['overview','模组概览'],['entities','人物与地点'],['phases','阶段'],['events','事件'],['constraints','关键先后'],['hidden_checks','暗骰'],['excerpts','原文摘录'],['history','修订与审核'],
];
export const fields = {
  overview:[['title','模组名称','text'],['background','背景与核心真相','long'],['keeper_notes','主持说明（每行一条）','lines']],
  entities:[['name','名称','text'],['kind','类型','entityKind'],['description','人物动机、特征或地点说明','long'],['source_refs','原文依据','sources']],
  phases:[['title','阶段名称','text'],['goal','阶段目标','long'],['completion_guidance','何时可以认为目标已达成','long'],
    ['free_investigation','阶段内自由调查范围','long'],['source_refs','原文依据','sources']],
  events:[['title','事件名称','text'],['phase_id','所属阶段','phases'],['entity_ids','涉及的人物、地点与物品','entities'],['description','事件说明与成立依据','long'],
    ['critical','关键事件','check'],['occurrence','可否再次发生','occurrence'],['source_refs','原文依据','sources']],
  constraints:[['kind','约束对象','constraintKind'],['before_id','必须先发生','before'],['after_id','之后才能发生','after'],
    ['rationale','这一先后的原文理由','long'],['source_refs','原文依据','sources']],
  hidden_checks:[['purpose','暗骰决定什么','text'],['phase_id','所属阶段','phases'],['trigger','何时触发','long'],
    ['secrecy_reason','保密理由','long'],['player_view','玩家可知内容','long'],['plan','骰法','rollPlan'],['source_refs','原文依据','sources']],
  excerpts:[['document_id','来源文档','document'],['locator','原文位置','text'],['text','逐字摘录','long']],
  scenes:[['title','场景名称','text'],['first','首包正文','materials'],['directory','关联材料目录','materials'],['entry_condition','进入条件','long'],['exit_condition','离开条件','long']],
  materials:[['title','材料名称','text'],['description','材料说明','long'],['refs','完整原文依据','sources'],['map_text','地图文字（可留空）','optionalLong']],
  connections:[['origin','起点','locations'],['destination','终点','locations'],['travel_requirement','行程要求','long'],['source_refs','原文依据','sources']],
};
export function packageSections(p){return p.schema_version==='2.0'?[...sections.filter(s=>!['phases','history'].includes(s[0])),['scenes','场景'],['materials','完整材料'],['connections','场景连接'],['history','修订与审核']]:sections;}
export function definitionFields(p,group){return (fields[group] || []).filter(f=>!(p.schema_version==='2.0' && f[0]==='phase_id'));}
export function packageEntries(p,group){
  const source=p[group] || (['scenes','materials'].includes(group)?{}:[]);
  return (Array.isArray(source)?source.map((row,i)=>[row.id ?? String(i),row]):Object.entries(source)).map(([id,row])=>({id,row}));
}
export function addPackageItem(p,group,item){
  if(['scenes','materials'].includes(group)){const {id,...row}=item;(p[group] ??= {})[id]=row;return id;}
  const list=(p[group] ??= []);list.push(item);return item.id ?? String(list.length-1);
}
export function removePackageItem(p,group,id){
  if(['scenes','materials'].includes(group))delete p[group][id];
  else p[group]=p[group].filter((row,i)=>(row.id ?? String(i))!==id);
}
export function newItem(kind,p,newId) {
  const id=kind.slice(0,-1)+'_'+newId().replaceAll('-','').toLowerCase();
  const source_refs=[];
  if (kind==='entities') return {id,name:'新条目',kind:'character',description:'',source_refs};
  if (kind==='phases') return {id,title:'新阶段',goal:'',completion_guidance:'',free_investigation:'',source_refs};
  if(kind==='scenes'){const entity=p.entities.find(e=>e.kind==='location' && !p.scenes?.[e.id]);if(!entity)throw new Error('请先添加尚未关联场景的地点定义。');return {id:entity.id,title:entity.name,first:[],directory:[],entry_condition:'无条件进入',exit_condition:'无条件离开'};}
  if(kind==='materials')return {id,title:'新材料',description:'',refs:[],map_text:null};
  if(kind==='connections'){const places=p.entities.filter(e=>e.kind==='location');return {origin:places[0]?.id || '',destination:places[1]?.id || '',travel_requirement:'无额外行程要求',source_refs};}
  if (kind==='events') return {id,title:'新事件',...(p.schema_version==='2.0'?{}:{phase_id:p.phases?.[0]?.id || ''}),entity_ids:[],description:'',critical:false,occurrence:'once',source_refs};
  if (kind==='constraints') return {id,kind:'event',before_id:'',after_id:'',rationale:'',source_refs};
  if (kind==='hidden_checks') return {id,purpose:'',...(p.schema_version==='2.0'?{}:{phase_id:p.phases?.[0]?.id || ''}),trigger:'',
    secrecy_reason:'',player_view:'',plan:newRollPlan('percentile'),source_refs};
  throw new Error('use exact source selection to create excerpts');
}
export function dependentItems(p,kind,id) {
  const result=[];
  if(kind==='entities' && p.scenes?.[id])result.push(p.scenes[id].title);
  for(const [key,scene] of Object.entries(p.scenes || {}))if(kind==='materials' && [...scene.first,...scene.directory].includes(id))result.push(scene.title);
  for(const material of Object.values(p.materials || {}))if(kind==='excerpts' && material.refs.includes(id))result.push(material.title);
  for(const edge of p.connections || [])if(['scenes','entities'].includes(kind) && [edge.origin,edge.destination].includes(id))result.push(edge.origin+' → '+edge.destination);
  for (const key of ['entities','phases','events','constraints','hidden_checks']) for (const item of p[key] || []) {
    if (key===kind && item.id===id) continue;
    if ((kind==='excerpts' && item.source_refs?.includes(id)) || (kind==='phases' && item.phase_id===id)
        || (kind==='entities' && item.entity_ids?.includes(id))
        || (kind==='phases' && item.kind==='phase' && [item.before_id,item.after_id].includes(id))
        || (kind==='events' && item.kind==='event' && [item.before_id,item.after_id].includes(id))) result.push(item.title || item.name || item.purpose || '先后约束');
  }
  return result;
}
export function validatePackage(p) {
  for (const [group] of packageSections(p).filter(s=>s[0]!=='history')) {
    const definition=definitionFields(p,group);
    const rows=group==='overview'?[p]:packageEntries(p,group).map(e=>e.row);
    for (const row of rows) for (const [key,label,type] of definition) {
      if (['text','long','phases','before','after','document'].includes(type) && (typeof row[key]!=='string' || !row[key].trim()))
        return `${row.title || row.name || packageSections(p).find(s=>s[0]===group)[1]}：请填写${label}。`;
      if (type==='sources' && !row[key]?.length) return `${row.title || row.name || '先后约束'}：请至少关联一条原文依据。`;
      if(type==='materials' && key==='first' && !row[key]?.length)return `${row.title}：请选择首包正文。`;
      if(type==='locations' && !row[key])return '请选择路线的起点和终点。';
      if (type==='rollPlan' && !validRollPlan(row.plan)) return `${row.purpose || '暗骰'}：请填写完整骰法。`;
    }
  }
  return null;
}

export function newRollPlan(kind) {
  if (kind==='dice') return {kind,expression:''};
  if (kind==='sanity') return {kind,success_loss:'',failure_loss:''};
  return {kind,field:{kind:'skill',key:''},difficulty:'regular',bonus:0,penalty:0};
}

function validRollPlan(plan) {
  if (!plan) return false;
  if (plan.kind==='dice') return !!plan.expression?.trim();
  if (plan.kind==='sanity') return !!plan.success_loss?.trim() && !!plan.failure_loss?.trim();
  return plan.kind==='percentile' && /^[a-z][a-z0-9_.-]{0,95}$/.test(plan.field?.key ?? '');
}
export function exactExcerpt(p,document,start,end,newId) {
  if (!Number.isInteger(start) || !Number.isInteger(end) || start<0 || end<=start || end>document.text.length) return null;
  const text=document.text.slice(start,end);
  if (!text.trim()) return null;
  const duplicate=p.excerpts.find(e=>e.document_id===document.document.id && e.text===text);
  return duplicate || {id:'excerpt_'+newId().replaceAll('-','').toLowerCase(),document_id:document.document.id,
    locator:`chars ${start}:${end}`,text};
}
