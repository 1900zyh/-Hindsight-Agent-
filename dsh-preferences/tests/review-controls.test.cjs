'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../dashboard/review_tasks.js'),'utf8');
async function checkOwner(owner){
 const states=[],refs=[];let cursor=0,updates=0;const calls=[];
 const React={useState(v){const n=cursor++;if(!(n in states))states[n]=v;return [states[n],x=>states[n]=x];},
 useRef(v){const n=cursor++;if(!(n in refs))refs[n]={current:v};return refs[n];},useEffect(){cursor++;},
 createElement(type,props,...children){return {type,props:props||{},children};}};
 const ctx=vm.createContext({React,AbortController,setTimeout,clearTimeout,hsErrorText:()=> '请求失败',
 hsLocalRequest:async(actual,command,token)=>{calls.push({actual,command,token});return {csrf:'synthetic-csrf'};}});
 vm.runInContext(source,ctx);ctx.owner=owner;ctx.changed=()=>updates++;
 ctx.data={state:'review',reviewCount:1,reviewItems:[{id:'a'.repeat(64),detail:'evidence_not_exact'}]};
 const tree=vm.runInContext('HsReviewTasks({React,owner,data,onChange:changed})',ctx);
 const button=tree.children[1].children[1];button.props.onClick();button.props.onClick();
 await new Promise(resolve=>setImmediate(resolve));
 assert.equal(calls.length,2);assert(calls.every(c=>c.actual===owner));assert.equal(calls[1].command.action,'review_retry');
 assert.equal(calls[1].token,'synthetic-csrf');assert.equal(updates,1);
}
(async()=>{await checkOwner('codex');await checkOwner('dsh');console.log('PASS isolated Codex and DSH per-task retry controls');})()
 .catch(error=>{console.error(error);process.exitCode=1;});
