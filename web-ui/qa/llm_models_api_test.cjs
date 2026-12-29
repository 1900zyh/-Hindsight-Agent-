const {test}=require('node:test')
const assert=require('node:assert/strict')
const {EventEmitter}=require('node:events')
const {createRequire}=require('node:module')
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const filename=path.resolve(__dirname,'../llm_api.cjs'),source=fs.readFileSync(filename,'utf8')
function fixture(result={ok:true,models:['synthetic-model'],has_more:false}){
 const native=createRequire(filename),calls=[]
 const module={exports:{}}
 const sandbox={module,exports:module.exports,__dirname:path.dirname(filename),Buffer,TextDecoder,process,setTimeout,clearTimeout,
  require(name){
   if(name==='node:fs')return {readFileSync:()=>JSON.stringify({python:'synthetic-python',script:'synthetic-settings.py'})}
   if(name==='node:child_process')return {execFile(command,args,options,callback){
    const input=new EventEmitter()
    input.end=body=>{
     const data=JSON.parse(body);calls.push({command,args,options,body:data})
     const output=data.action==='summary'?{ok:true,selection:{},preferences:'default'}:result
     queueMicrotask(()=>callback(null,JSON.stringify(output)))
    }
    return {stdin:input}
   }}
   return native(name)
  }}
 vm.runInNewContext(source,sandbox,{filename})
 async function send(body,csrf,changes={}){
  const req=new EventEmitter(),data=Buffer.from(JSON.stringify(body))
  Object.assign(req,{url:'/api/local-llm',method:'POST',socket:{remoteAddress:'127.0.0.1',localAddress:'127.0.0.1',localPort:9999},
   headers:{host:'127.0.0.1:9999',origin:'http://127.0.0.1:9999','sec-fetch-site':'same-origin','x-llm-client':'dashboard-v1',
    'content-type':'application/json','content-length':String(data.length),...(csrf?{'x-llm-csrf':csrf}:{})},
   rawHeaders:['Host','127.0.0.1:9999'],...changes})
  const output={}
  const res={writeHead(status,headers){output.status=status;output.headers=headers},end(text){output.body=JSON.parse(text)}}
  const pending=module.exports.handle(req,res)
  queueMicrotask(()=>{req.emit('data',data);req.emit('end')})
  await pending
  return output
 }
 return {send,calls}
}
const payload={action:'models',target:'global',connection:{base_url:'https://example.invalid/v1',credential:'new',api_key:'SYNTHETIC_SECRET'}}
test('upstream model discovery requires current CSRF token',async()=>{
 const f=fixture(),denied=await f.send(payload)
 assert.equal(denied.status,403);assert.equal(denied.body.error,'csrf');assert.equal(f.calls.length,0)
 const summary=await f.send({action:'summary',target:'global'})
 const response=await f.send(payload,summary.body.csrf)
 assert.equal(response.status,200);assert.deepEqual(response.body.models,['synthetic-model'])
 assert.equal(response.headers['Cache-Control'],'no-store, private')
 assert.equal(f.calls[1].body.connection.api_key,'SYNTHETIC_SECRET')
 assert(!JSON.stringify(f.calls[1].args).includes('SYNTHETIC_SECRET'))
 assert(!JSON.stringify(response.body).includes('SYNTHETIC_SECRET'))
})
test('model discovery exposes only defined error codes',async()=>{
 for(const code of ['models_unsupported','models_response','auth','timeout']){
  const f=fixture({ok:false,error:code}),summary=await f.send({action:'summary'})
  const response=await f.send(payload,summary.body.csrf)
  assert.equal(response.status,400);assert.equal(response.body.error,code)
 }
 const f=fixture({ok:false,error:'unsafe-upstream-detail'}),summary=await f.send({action:'summary'})
 assert.equal((await f.send(payload,summary.body.csrf)).body.error,'unavailable')
})
test('model discovery rejects foreign origin before invoking worker',async()=>{
 const f=fixture(),response=await f.send(payload,undefined,{socket:{remoteAddress:'192.0.2.1'}})
 assert.equal(response.status,403);assert.equal(f.calls.length,0)
})
