// Pure specification model. Trusted controller events only; no network or persistence.
export function initial(project,task,head){return {project,task,head,epoch:0,lease:null,checkpoint:null,accepted:[],refuted:[],spent:0};}

export function transition(state,e){
 const reject=reason=>({ok:false,reason,state});
 if(!e||e.project!==state.project||e.task!==state.task)return reject("scope");
 if(!Number.isSafeInteger(e.now)||e.now<0)return reject("clock");
 const live=state.lease&&e.now<state.lease.until;
 const valid=live&&e.actor===state.lease.actor&&e.epoch===state.epoch;
 const ok=patch=>({ok:true,state:{...state,...patch}});
 const hash=x=>typeof x==="string"&&/^[a-f0-9]{64}$/.test(x);
 if(e.kind==="claim"){
  if(live)return reject("held");
  if(typeof e.actor!=="string"||!e.actor||!Number.isSafeInteger(e.ttl)||e.ttl<1||e.ttl>300||!Number.isSafeInteger(e.now+e.ttl))return reject("lease");
  return ok({epoch:state.epoch+1,lease:{actor:e.actor,until:e.now+e.ttl}});
 }
 if(!valid)return reject("claim-lost");
 if(e.kind==="renew"){
  if(!Number.isSafeInteger(e.ttl)||e.ttl<1||e.ttl>300||!Number.isSafeInteger(e.now+e.ttl))return reject("lease");
  return ok({lease:{actor:e.actor,until:e.now+e.ttl}});
 }
 if(e.kind==="release")return ok({lease:null});
 if(e.kind==="charge"){
  if(!Number.isSafeInteger(e.tokens)||e.tokens<0||!Number.isSafeInteger(state.spent+e.tokens)||state.spent+e.tokens>16000)return reject("budget");
  return ok({spent:state.spent+e.tokens});
 }
 if(e.kind==="checkpoint"){
  if(!hash(e.artifact)||!hash(e.evidence)||e.parent!==state.head)return reject("provenance");
  if(e.verified!==true)return reject("unverified");
  if(state.checkpoint&&state.checkpoint.artifact===e.artifact)return reject("duplicate");
  return ok({checkpoint:{artifact:e.artifact,evidence:e.evidence,parent:e.parent,epoch:e.epoch}});
 }
 if(e.kind==="refute"){
  if(!hash(e.hypothesis)||!hash(e.evidence)||e.verified!==true)return reject("unverified");
  if(state.refuted.some(x=>x.hypothesis===e.hypothesis))return reject("duplicate");
  return ok({refuted:[...state.refuted,{hypothesis:e.hypothesis,evidence:e.evidence}]});
 }
 if(e.kind==="publish"){
  if(!state.checkpoint||e.artifact!==state.checkpoint.artifact||e.parent!==state.head||!hash(e.newHead)||e.newHead===state.head||e.verified!==true||!hash(e.evidence))return reject("provenance");
  if(state.accepted.some(x=>x.artifact===e.artifact))return reject("duplicate");
  return ok({head:e.newHead,accepted:[...state.accepted,{artifact:e.artifact,evidence:e.evidence,epoch:e.epoch}],checkpoint:null});
 }
 return reject("unknown-event");
}

export function selfTest(){
 const h=n=>n.toString(16).padStart(64,"0");
 let count=0; const categories={};
 const check=(c,x)=>{if(!x)throw Error(c+" "+count);count++;categories[c]=(categories[c]||0)+1;};
 for(let i=0;i<32;i++){
 const project="sample-"+i,task="ticket-"+i,head=h(1);
 let s=initial(project,task,head);
 const event=(kind,actor,epoch,now,extra={})=>({kind,actor,epoch,now,project,task,...extra});
 const apply=e=>{const r=transition(s,e);if(!r.ok)throw Error(r.reason);s=r.state;};
 const deny=(c,e,reason)=>{const old=s;const r=transition(s,e);check(c,!r.ok&&r.reason===reason&&r.state===old);};
 apply(event("claim","worker-a",0,0,{ttl:10}));
 deny("lease",event("claim","worker-b",0,1,{ttl:10}),"held");
 apply(event("charge","worker-a",1,2,{tokens:700}));
 apply(event("checkpoint","worker-a",1,3,{artifact:h(2),evidence:h(3),parent:head,verified:true}));
 apply(event("refute","worker-a",1,4,{hypothesis:h(4),evidence:h(5),verified:true}));
 deny("scope",event("charge","worker-a",1,5,{tokens:1,project:"foreign"}),"scope");
 deny("scope",event("charge","worker-a",1,5,{tokens:1,task:"foreign"}),"scope");
 deny("provenance",event("checkpoint","worker-a",1,5,{artifact:h(6),evidence:h(3),parent:h(7),verified:true}),"provenance");
 deny("provenance",event("publish","worker-a",1,5,{artifact:h(2),parent:head,newHead:h(8),evidence:h(9),verified:false}),"provenance");
 deny("lease",event("renew","worker-a",1,10,{ttl:10}),"claim-lost");
 apply(event("claim","worker-b",0,10,{ttl:10}));
 check("recovery",s.epoch===2&&s.checkpoint.artifact===h(2)&&s.spent===700&&s.refuted[0].hypothesis===h(4));
 deny("fence",event("release","worker-a",1,11),"claim-lost");
 deny("fence",event("publish","worker-a",1,11,{artifact:h(2),parent:head,newHead:h(8),evidence:h(9),verified:true}),"claim-lost");
 deny("fence",event("charge","worker-b",1,11,{tokens:1}),"claim-lost");
 deny("budget",event("charge","worker-b",2,11,{tokens:15301}),"budget");
 apply(event("charge","worker-b",2,11,{tokens:15300}));
 check("budget",s.spent===16000);
 deny("recovery",event("refute","worker-b",2,12,{hypothesis:h(4),evidence:h(5),verified:true}),"duplicate");
 apply(event("publish","worker-b",2,12,{artifact:h(2),parent:head,newHead:h(8),evidence:h(9),verified:true}));
 check("publication",s.head===h(8)&&s.accepted.length===1&&s.checkpoint===null);
 deny("publication",event("publish","worker-b",2,13,{artifact:h(2),parent:head,newHead:h(8),evidence:h(9),verified:true}),"provenance");
 apply(event("renew","worker-b",2,14,{ttl:10}));
 check("lease",s.lease.until===24);
 apply(event("release","worker-b",2,15));
 check("lease",s.lease===null);
 deny("fence",event("charge","worker-b",2,16,{tokens:0}),"claim-lost");
 }
 return {scenarios:32,checks:count,categories,liveTrials:0};
}
