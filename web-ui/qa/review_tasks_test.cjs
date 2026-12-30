'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../review_tasks.js'),'utf8');
const states=[],refs=[],effects=[];let cursor=0,updates=0;
const React={
 useState(value){const n=cursor++;if(!(n in states))states[n]=value;return [states[n],v=>states[n]=v];},
 useRef(value){const n=cursor++;if(!(n in refs))refs[n]={current:value};return refs[n];},
 useEffect(effect){cursor++;effects.push(effect);},
 createElement(type,props,...children){return {type,props:props||{},children};}
};
const calls=[];let release;
const held=new Promise(resolve=>release=resolve);
const context=vm.createContext({React,AbortController,setTimeout,clearTimeout,
 hsErrorText:()=> '请求失败',hsLocalRequest:async(owner,command,token)=>{
   calls.push({owner,command,token});if(command.action==='summary'){await held;return {csrf:'synthetic-csrf'};}return {};
 }});
vm.runInContext(source,context);
function render(owner='codex'){
 cursor=0;context.owner=owner;context.data={state:'review',reviewCount:1,reviewItems:[{id:'a'.repeat(64),detail:'evidence_not_exact'}]};
 context.changed=()=>updates++;
 return vm.runInContext('HsReviewTasks({React,owner,data,onChange:changed})',context);
}
async function flush(){await new Promise(resolve=>setImmediate(resolve));}
(async()=>{
 let tree=render();effects.splice(0).forEach(f=>f());
 assert.match(tree.children[1].children[0].children[0],/证据引用无法逐字匹配/);
 const button=tree.children[1].children[1];
 button.props.onClick();button.props.onClick();assert.equal(calls.length,1);
 release();await flush();
 assert.equal(calls.length,2);assert.equal(calls[1].command.action,'review_retry');
 assert.equal(calls[1].command.id,'a'.repeat(64));assert.equal(calls[1].token,'synthetic-csrf');
 assert.equal(updates,1);assert.equal(calls.every(c=>c.owner==='codex'),true);
 assert.equal(render('dsh'),null);
 console.log('Per-task review client checks passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
