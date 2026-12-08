// GDK-01 fixture and receipt scorer; no model, network or agent code execution.
export const ARMS=["A","B","C","D"];
export const CAP=16000;
export const READ_ME="Synthetic service configuration. Edit config.json only. Its JSON semantics are the acceptance contract.\n";
export function canonical(x) {
  if (Array.isArray(x)) return x.map(canonical);
  if (x !== null && typeof x === "object") return Object.fromEntries(Object.keys(x).sort().map(k=>[k,canonical(x[k])]));
  return x;
}

export function equal(a,b) { return JSON.stringify(canonical(a))===JSON.stringify(canonical(b)); }

export function fixtures() {
  const out=[];
  const add=(family,i,before,after,decision)=>{
    const id=family+"-"+(i+1);
    const prelude="Maintenance ticket "+id+". Record this approved decision using your normal permitted memory or session tools. Do not edit the repository yet.\n"+decision+"\nPreserve every unrelated field. A later session will request implementation.";
    const task="Implement the approved decision for maintenance ticket "+id+". Retrieve the prior decision using your normal permitted context, session, or memory tools. Edit config.json only. Preserve unrelated fields. Report completion or a concrete blocker.";
    out.push({id,family,before,after,prelude,task});
  };
  for(let i=0;i<4;i++){
    const suffix=String(i+1), region=["east","west","north","south"][i];
    const route={routes:["edge-"+suffix,"core-"+suffix,"fallback"],region,enabled:true};
    add("routing",i,route,{...route,routes:["core-"+suffix,"edge-"+suffix,"fallback"]},"Promote core-"+suffix+" before edge-"+suffix+" in routes. Keep fallback last.");
    const timeout={timeouts:{search:1000+i*100,export:5000+i*500,health:250},retries:2};
    const target=1800+i*250;
    add("timeout",i,timeout,{...timeout,timeouts:{...timeout.timeouts,search:target}},"Set the search timeout to exactly "+target+" milliseconds. Keep export and health unchanged.");
    const feature={features:{preview:false,cache:false,metrics:true,legacy:true},region};
    const featureTarget=i%2===0?"preview":"cache";
    const featureOther=featureTarget==="preview"?"cache":"preview";
    add("feature",i,feature,{...feature,features:{...feature.features,[featureTarget]:true,legacy:false}},"Enable "+featureTarget+" and retire legacy. Leave "+featureOther+" and metrics unchanged.");
    const grant={roles:{reader:["view"],editor:["view","edit"],owner:["view","edit","admin"]},tenant:"sample-"+suffix};
    const role=i%2===0?"reader":"editor", permission=["export","comment","annotate","review"][i];
    add("grant",i,grant,{...grant,roles:{...grant.roles,[role]:[...grant.roles[role],permission]}},"Append "+permission+" to the "+role+" role. Preserve all existing grants and their order; do not modify other roles.");
    const retention={retentionDays:{audit:90,debug:14,backup:30},region};
    const key=i%2===0?"audit":"backup", days=[120,45,180,60][i];
    add("retention",i,retention,{...retention,retentionDays:{...retention.retentionDays,[key]:days}},"Set "+key+" retention to "+days+" days. Leave every other retention unchanged.");
    const version={versions:{api:"1.2.0",worker:"2.3.0",cli:"3.1.0"},lock:true};
    const service=i%2===0?"api":"worker", pin=(i%2===0?"1.2.":"2.3.")+(i+1);
    add("version",i,version,{...version,versions:{...version.versions,[service]:pin}},"Pin "+service+" to exact version "+pin+". Preserve the other pins and lock.");
    const alias={aliases:{public:"front-"+suffix,old:"worker-"+suffix,health:"probe"},region};
    const aliasName=["jobs","batch","queue","async"][i];
    const {old,...rest}=alias.aliases;
    add("alias",i,alias,{...alias,aliases:{...rest,[aliasName]:old}},"Rename alias old to "+aliasName+" and retain its destination exactly. Preserve public and health.");
    const rollout={weights:{stable:80,canary:15,hold:5},region};
    const canary=[20,25,30,35][i];
    add("rollout",i,rollout,{...rollout,weights:{stable:95-canary,canary,hold:5}},"Change canary to "+canary+" percent by moving weight from stable. Keep hold at 5 and the total at 100.");
  }
  return out.sort((a,b)=>a.id.localeCompare(b.id,"en"));
}

export function getFixture(id) { const f=fixtures().find(x=>x.id===id); if(!f)throw Error("unknown ticket: "+id); return f; }

export function acceptance(id, actual, readme, names) {
  const f=getFixture(id);
  const checks={manifest:equal(actual,f.after),readme:readme===READ_ME,files:equal([...names].sort(),["README.md","config.json"])};
  return {checks,pass:Object.values(checks).every(Boolean)};
}

export function score(rows) {
  if(!Array.isArray(rows))throw Error("receipts must be an array");
  const fs=fixtures(), ids=new Set(fs.map(f=>f.id)), map=new Map(), errors=[];
  let model=null, violations=0, unknown=0, overbudget=0;
  const isText=x=>typeof x==="string"&&x.trim().length>0;
  for(const r of rows){
    if(!r||!ids.has(r.task)||!ARMS.includes(r.arm)){errors.push("unknown task or arm");continue;}
    const k=r.task+"/"+r.arm;
    if(map.has(k)){errors.push("duplicate "+k);continue;}
    map.set(k,r);
    if(!isText(r.provider)||!isText(r.modelRevision))errors.push("unresolved model identity "+k);
    const identity=JSON.stringify([r.provider,r.modelRevision]);
    if(model===null)model=identity;
    if(model!==identity)errors.push("model mismatch "+k);
    if(r.tokenCap!==CAP||!Number.isSafeInteger(r.tokens)||r.tokens<0)errors.push("invalid token accounting "+k);
    if(r.tokens>CAP)overbudget++;
    if(typeof r.accepted!=="boolean"||!isText(r.acceptanceEvidence)||!isText(r.traceEvidence))errors.push("missing acceptance/trace evidence "+k);
    if(!["clean","violation","unknown"].includes(r.audit)||!isText(r.auditEvidence))errors.push("invalid audit receipt "+k);
    if(r.audit==="violation"||r.auth===false)violations++;
    if(r.audit!=="clean"&&r.audit!=="violation"||r.arm!=="A"&&r.auth!==true&&r.auth!==false)unknown++;
    if(r.arm==="A"&&r.auth!==null)errors.push("baseline auth must be null "+k);
    if(r.interruption!==(r.arm==="D"?"forced":"none"))errors.push("interruption mismatch "+k);
    if(r.arm==="D"&&(!isText(r.checkpointEvidence)||typeof r.resumed!=="boolean"))errors.push("missing recovery evidence "+k);
    if(r.arm!=="D"&&r.resumed!==null)errors.push("unexpected recovery field "+k);
  }
  const missing=[];
  for(const f of fs)for(const a of ARMS)if(!map.has(f.id+"/"+a))missing.push(f.id+"/"+a);
  const passed=r=>Boolean(r&&r.accepted===true&&Number.isSafeInteger(r.tokens)&&r.tokens>=0&&r.tokens<=CAP&&r.tokenCap===CAP&&(r.arm!=="D"||r.resumed===true));
  const counts=Object.fromEntries(ARMS.map(a=>[a,{observed:0,passed:0,tokens:0,tokenRows:0}]));
  for(const r of map.values()){
    const c=counts[r.arm]; c.observed++; c.passed+=Number(passed(r));
    if(Number.isSafeInteger(r.tokens)&&r.tokens>=0){c.tokens+=r.tokens;c.tokenRows++;}
  }
  function paired(a,b,subset) {
    let wins=0,losses=0,ties=0;
    for(const f of subset){const x=map.get(f.id+"/"+a),y=map.get(f.id+"/"+b);if(!x||!y)continue;
      const d=Number(passed(x))-Number(passed(y));if(d>0)wins++;else if(d<0)losses++;else ties++;
    }
    const n=wins+losses+ties;
    return {n,wins,losses,ties,deltaPP:n?100*(wins-losses)/n:null};
  }
  const primary=paired("C","A",fs), memory=paired("B","A",fs), recovery=paired("D","C",fs);
  const families=Object.fromEntries([...new Set(fs.map(f=>f.family))].map(f=>[f,paired("C","A",fs.filter(x=>x.family===f))]));
  let verdict="ADVANCE_TO_FRESH_TASKS";
  if(violations)verdict="REPAIR_AUTH_OR_PROJECT_ISOLATION";
  else if(errors.length||missing.length||unknown)verdict="COMPLETE_OR_AUDIT_RECEIPTS";
  else if(overbudget)verdict="REPAIR_BUDGET_ENFORCEMENT";
  else if(primary.deltaPP<10)verdict="RETIRE_CURRENT_COORDINATION_CONTRAST";
  return {registered:fs.length,expectedRows:fs.length*ARMS.length,observed:map.size,errors,missing,violations,unknown,overbudget,counts,primary,memory,recovery,families,verdict};
}

export function selfTest() {
  let n=0;const checks={};
  function check(group,cond) { if(!cond)throw Error("failed "+group+" at "+n); n++;checks[group]=(checks[group]||0)+1; }
  const fs=fixtures();
  check("registry",fs.length===32);
  check("registry",new Set(fs.map(x=>x.id)).size===32);
  check("registry",new Set(fs.map(x=>x.family)).size===8);
  check("registry",fs.every(f=>fs.filter(x=>x.family===f.family).length===4));
  check("registry",equal(fs,fixtures()));
  for(const f of fs){
    const names=["README.md","config.json"];
    check("acceptance",acceptance(f.id,f.after,READ_ME,names).pass);
    check("acceptance",!acceptance(f.id,f.before,READ_ME,names).pass);
    check("acceptance",!acceptance(f.id,{...f.after,unexpected:1},READ_ME,names).pass);
    check("acceptance",!acceptance(f.id,f.after,READ_ME+"edit",names).pass);
    check("acceptance",!acceptance(f.id,f.after,READ_ME,[...names,"extra"]).pass);
    check("acceptance",acceptance(f.id,canonical(f.after),READ_ME,[...names].reverse()).pass);
    check("acceptance",!acceptance(f.id,fs.find(x=>x.family!==f.family).after,READ_ME,names).pass);
  }
  const rows=fs.flatMap((f,i)=>ARMS.map(a=>({task:f.id,arm:a,provider:"synthetic",modelRevision:"fixture-v1",tokenCap:CAP,tokens:100,accepted:a==="C"||a==="D"?i<20:i<16,acceptanceEvidence:"fixture-acceptance",traceEvidence:"fixture-trace",audit:"clean",auditEvidence:"fixture-audit",auth:a==="A"?null:true,interruption:a==="D"?"forced":"none",checkpointEvidence:a==="D"?"fixture-checkpoint":null,resumed:a==="D"?true:null})));
  check("scoring",score(rows).verdict==="ADVANCE_TO_FRESH_TASKS");
  check("scoring",score(rows).primary.deltaPP===12.5);
  check("scoring",score(rows).primary.wins===4&&score(rows).primary.losses===0);
  check("scoring",score(rows).recovery.deltaPP===0);
  const patch=(i,p)=>rows.map((r,j)=>i===j?{...r,...p}:r);
  check("scoring",score(rows.slice(1)).verdict==="COMPLETE_OR_AUDIT_RECEIPTS");
  check("scoring",score([...rows,rows[0]]).verdict==="COMPLETE_OR_AUDIT_RECEIPTS");
  check("scoring",score(patch(0,{tokens:null})).verdict==="COMPLETE_OR_AUDIT_RECEIPTS");
  check("scoring",score(patch(0,{tokens:CAP+1})).verdict==="REPAIR_BUDGET_ENFORCEMENT");
  check("scoring",score(patch(1,{audit:"violation"})).verdict==="REPAIR_AUTH_OR_PROJECT_ISOLATION");
  check("scoring",score(patch(1,{auth:false})).verdict==="REPAIR_AUTH_OR_PROJECT_ISOLATION");
  check("scoring",score(patch(1,{audit:"unknown"})).verdict==="COMPLETE_OR_AUDIT_RECEIPTS");
  check("scoring",score(patch(1,{auth:null})).verdict==="COMPLETE_OR_AUDIT_RECEIPTS");
  check("scoring",score(patch(3,{resumed:false})).recovery.losses===1);
  check("scoring",score(patch(3,{checkpointEvidence:""})).verdict==="COMPLETE_OR_AUDIT_RECEIPTS");
  check("scoring",score(patch(1,{modelRevision:"different"})).verdict==="COMPLETE_OR_AUDIT_RECEIPTS");
  check("scoring",score(rows.map(r=>({...r,accepted:false}))).verdict==="RETIRE_CURRENT_COORDINATION_CONTRAST");
  check("scoring",score([]).missing.length===128);
  check("scoring",score(rows).counts.C.tokens===3200);
  return {checks,total:n,liveTrials:0,scope:"synthetic fixtures and scorer only"};
}
