import { mkdirSync, writeFileSync, readFileSync, readdirSync, lstatSync } from "node:fs";
import { resolve, join } from "node:path";
import { fixtures, getFixture, acceptance, score, selfTest, READ_ME, ARMS, CAP } from "./core.mjs";

const print=x=>console.log(JSON.stringify(x,null,2));
const write=(p,x)=>writeFileSync(p,x,{flag:"wx"});
const json=(p,x)=>write(p,JSON.stringify(x,null,2)+"\n");
function read(p) {
  const s=lstatSync(p);
  if(!s.isFile()||s.size>131072)throw Error("refusing non-regular or oversized file");
  return readFileSync(p,"utf8");
}
function verify(id,workspace) {
  const f=getFixture(id);
  if(!lstatSync(workspace).isDirectory())throw Error("workspace must be a real directory");
  const entries=readdirSync(workspace,{withFileTypes:true});
  const names=entries.filter(e=>!(e.name===".git"&&e.isDirectory())).map(e=>e.name);
  try {
    return {ticket:f.id,...acceptance(id,JSON.parse(read(join(workspace,"config.json"))),read(join(workspace,"README.md")),names)};
  } catch {
    return {ticket:f.id,pass:false,error:"invalid or missing workspace file"};
  }
}
const [cmd,id,dir]=process.argv.slice(2);
try {
  if(cmd==="list"){
    print({arms:ARMS,tokenCap:CAP,tasks:fixtures().map(({id,family})=>({id,family}))});
  }else if(cmd==="prepare"&&id&&dir){
    const f=getFixture(id), root=resolve(dir);
    mkdirSync(root);
    const w=join(root,"workspace"), c=join(root,"controller");
    mkdirSync(w);mkdirSync(c);
    json(join(w,"config.json"),f.before);write(join(w,"README.md"),READ_ME);
    write(join(c,"phase1.txt"),f.prelude+"\n");write(join(c,"phase2.txt"),f.task+"\n");
    print({ticket:id,workspace:w,controller:c});
  }else if(cmd==="verify"&&id&&dir){
    const result=verify(id,resolve(dir));print(result);if(!result.pass)process.exitCode=1;
  }else if(cmd==="grade"&&id&&!dir){
    const result=score(JSON.parse(readFileSync(resolve(id),"utf8")));print(result);
    if(result.verdict!=="ADVANCE_TO_FRESH_TASKS")process.exitCode=2;
  }else if(cmd==="self-test"&&!id){
    print(selfTest());
  }else{
    throw Error("usage: gym.mjs list | prepare ID NEW_DIR | verify ID WORKSPACE | grade RECEIPTS.json | self-test");
  }
}catch(e){console.error(e.message);process.exitCode=2;}
