'use strict';
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const assert=require('node:assert/strict');
const source=fs.readFileSync(path.join(__dirname,'../manual_extract.js'),'utf8');
const idle={version:1,state:'idle',requestedAt:0,retryAt:0,total:0,pending:0,processed:0,newCandidates:0,newActive:0,error:''};
const calls=[];let answer=idle;let hold;
const states=[],refs=[],effects=[],deps=[];let cursor=0;
const React={
 useState(initial){const n=cursor++;if(!(n in states))states[n]=initial;return [states[n],value=>states[n]=value];},
 useRef(initial){const n=cursor++;if(!(n in refs))refs[n]={current:initial};return refs[n];},
 useEffect(effect,values){const n=cursor++;if(!deps[n]||values.some((v,i)=>v!==deps[n][i])){deps[n]=values;effects.push(effect);}},
 createElement(type,props,...children){return {type,props:props||{},children};},
};
const context=vm.createContext({React,console,AbortController,setTimeout,clearTimeout,
 setInterval:()=>1,clearInterval:()=>{},document:{hidden:false},Date,Number,Object,
 hsErrorText:err=>err.message,
 hsLocalRequest:async(owner,command,token)=>{
   calls.push({owner,command,token});if(command.action==='extract'&&hold)await hold;
   return {csrf:'synthetic-csrf',summary:{extraction:answer}};
 }});
vm.runInContext(source,context);
function render(owner='codex'){cursor=0;context.owner=owner;return vm.runInContext('HsManualExtract({React,owner})',context);}
function text(node){return !node?'':typeof node==='string'?node:(node.children||[]).map(text).join(' ');}
async function flush(){await new Promise(resolve=>setImmediate(resolve));}
(async()=>{
 assert.equal(context.hsExtractionValid({...idle,state:'toString'}),false);
 assert.equal(context.hsExtractionValid({...idle,pending:-1}),false);
 assert.equal(context.hsExtractionValid({...idle,total:0,pending:1}),false);
 assert.equal(context.hsExtractionValid({...idle,error:'raw secret'}),false);
 assert.match(context.hsExtractionText({...idle,state:'waiting',retryAt:Date.now()+60000}),/预计.*重试/);
 assert.match(context.hsExtractionText({...idle,state:'waiting',retryReason:'timeout'}),/请求超时/);
 assert.match(context.hsExtractionText({...idle,state:'waiting',retryReason:'rate_limited'}),/上游限流/);
 assert.doesNotMatch(context.hsExtractionText({...idle,state:'waiting'}),/限流/);
 let tree=render();effects.splice(0).forEach(effect=>effect());await flush();tree=render();
 assert.equal(tree.children[0].props.disabled,false);
 assert.match(text(tree),/开始提取/);
 let release;hold=new Promise(resolve=>release=resolve);
 tree.children[0].props.onClick();tree.children[0].props.onClick();
 assert.equal(calls.filter(r=>r.command.action==='extract').length,1);
 assert.equal(calls.at(-1).token,'synthetic-csrf');
 answer={...idle,state:'checking'};release();await flush();tree=render();
 assert.equal(tree.children[0].props.disabled,true);
 assert.match(text(tree),/正在检查/);
 assert.equal(render('dsh'),null);
 assert.equal(calls.every(r=>r.owner==='codex'),true);
 console.log('Manual extraction client checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
