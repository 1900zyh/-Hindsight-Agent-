'use strict';
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path'),assert=require('node:assert/strict');
const paths=process.argv.slice(2);
async function check(filename){
 const states=[],calls=[];let cursor=0;
 const profiles=[{id:'model-a',label:'合成模型 A',model:'synthetic-a',base_url:'https://example.invalid/v1',ready:true,cache_mode:'auto',cache_effective:'implicit',cache_capability:'untested'},
 {id:'model-b',label:'合成模型 B',model:'synthetic-b',base_url:'https://other.invalid/v1',ready:true,cache_mode:'disabled',cache_effective:'disabled',cache_capability:'untested'}];
 let data={ok:true,csrf:'synthetic-csrf',revision:'one',profiles,selection:{retain:'default',mental:'default',reflect:'default'},preferences:'default',dsh_preferences:'default',defaults:{},runtime_ready:true};
 const React={Fragment:'fragment',useState(initial){const index=cursor++;if(!(index in states))states[index]=typeof initial==='function'?initial():initial;return [states[index],value=>states[index]=typeof value==='function'?value(states[index]):value];},
  useEffect(){},useRef(value){return {current:value};},useId(){return 'synthetic-id';},createElement(type,props,...children){return {type,props:props||{},children};}};
 const context=vm.createContext({React,hsLlmCss:'',window:{location:{pathname:'/dashboard'}},document:{},console,
 fetch:async(url,options)=>{const body=JSON.parse(options.body);calls.push({url,body,headers:options.headers});
 if(body.action==='save'){data={...data,revision:'two',profiles:data.profiles.map(p=>p.id===body.profile?{...p,cache_mode:body.cache_mode,cache_effective:body.cache_mode}:p)};}
 if(body.kind==='cache'){data={...data,revision:'three',profiles:data.profiles.map(p=>p.id===body.profile?{...p,cache_capability:'verified',cache_effective:'explicit'}:p)};}
 return {ok:true,json:async()=>({...data,...(body.kind==='cache'?{cache_test:{result:'verified',cached_tokens:1400,cache_created_tokens:1400}}:{})})};}});
 const source=fs.readFileSync(filename,'utf8');vm.runInContext(source,context);
 function render(){cursor=0;return vm.runInContext('HsLlmSettings({React})',context);}
 function flatten(node){if(!node||typeof node!=='object')return [];return [node,...(node.children||[]).flat(Infinity).flatMap(flatten)];}
 function text(node){return typeof node==='string'?node:!node?'':(node.children||[]).flat(Infinity).map(text).join('');}
 function button(tree,label){const node=flatten(tree).find(n=>n.type==='button'&&text(n)===label);assert(node,label);return node;}
 async function flush(){await new Promise(resolve=>setImmediate(resolve));}
 render();states[0]=true;let tree=render();flatten(tree).find(n=>n.type==='button'&&n.props.className==='hs-llm-trigger').props.onClick();tree=render();
 // Resolve the ordinary initial summary using the existing reload button.
 button(tree,'重新加载').props.onClick();await flush();tree=render();
 let select=flatten(tree).find(n=>n.props['aria-label']==='当前模型缓存策略');assert(select);assert.equal(select.props.value,'auto');
 assert.equal(select.children.flat(Infinity).filter(n=>n?.type==='option').length,4);
 select.props.onChange({target:{value:'explicit'}});tree=render();button(tree,'保存缓存策略').props.onClick();await flush();tree=render();
 assert.equal(calls.at(-1).body.action,'save');assert.equal(calls.at(-1).body.scope,'cache');assert.equal(calls.at(-1).body.profile,'model-a');
 assert.equal(calls.at(-1).body.cache_mode,'explicit');assert.equal(calls.at(-1).headers['X-Llm-Csrf'],'synthetic-csrf');
 const modelB=flatten(tree).find(n=>n.type==='button'&&String(n.props.className||'').includes('hl-catalog-item')&&text(n).includes('合成模型 B'));assert(modelB);modelB.props.onClick();tree=render();
 select=flatten(tree).find(n=>n.props['aria-label']==='当前模型缓存策略');assert.equal(select.props.value,'disabled');
 const testButton=button(tree,'测试缓存能力');const beforeTest=calls.length;testButton.props.onClick();testButton.props.onClick();await flush();tree=render();assert.equal(calls.length,beforeTest+1);
 assert.equal(calls.at(-1).body.action,'test');assert.equal(calls.at(-1).body.kind,'cache');assert.equal(calls.at(-1).body.profile,'model-b');
 assert(text(tree).includes('已验证显式缓存'));assert(!calls.some(call=>call.body.action==='extract'));
 console.log('PASS model-bound cache selector, isolated profiles, save, synthetic test and CSRF',path.basename(path.dirname(filename)));
}
(async()=>{for(const filename of paths.length?paths:[path.join(__dirname,'../llm_settings.js')])await check(filename);})()
 .catch(error=>{console.error(error);process.exitCode=1;});
