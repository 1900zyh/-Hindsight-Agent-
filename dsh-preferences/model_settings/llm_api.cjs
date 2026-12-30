'use strict'
const {randomBytes,timingSafeEqual}=require('node:crypto')
const {execFile}=require('node:child_process')
const fs=require('node:fs')
const path=require('node:path')
const token=randomBytes(32).toString('hex')
const local=new Set(['127.0.0.1','::1','::ffff:127.0.0.1'])
let active=0,writing=false
function allowed(req){
  const s=req.socket,h=req.headers
  if(!local.has(s.remoteAddress)||!local.has(s.localAddress)||
    !['127.0.0.1','localhost','[::1]'].some(x=>h.host===x+':'+s.localPort)||
    h.origin!=='http://'+h.host||h['sec-fetch-site']!=='same-origin'||h['x-llm-client']!=='dashboard-v1')return false
  const seen=new Set()
  for(let i=0;i<req.rawHeaders.length;i+=2){
    const k=req.rawHeaders[i].toLowerCase()
    if(k==='forwarded'||k.startsWith('x-forwarded-')||seen.has(k))return false
    seen.add(k)
  }
  return true
}
function respond(res,status,body){
  if(res.destroyed||res.writableEnded)return
  const data=JSON.stringify(body)
  res.writeHead(status,{'Content-Type':'application/json; charset=utf-8','Content-Length':Buffer.byteLength(data),
    'Cache-Control':'no-store, private','X-Content-Type-Options':'nosniff','Cross-Origin-Resource-Policy':'same-origin'})
  res.end(data)
}
function body(req){return new Promise(resolve=>{
  const length=Number(req.headers['content-length']),chunks=[]
  let size=0,done=false
  const timer=setTimeout(()=>finish(null),3000)
  function finish(value){if(done)return;done=true;clearTimeout(timer);resolve(value)}
  req.on('data',chunk=>{size+=chunk.length;if(size>length)finish(null);else chunks.push(chunk)})
  req.on('end',()=>{try{finish(size===length?JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(Buffer.concat(chunks))):null)}catch{finish(null)}})
  req.on('error',()=>finish(null));req.on('aborted',()=>finish(null))
})}
function invoke(request){return new Promise(resolve=>{
  let config
  try{config=JSON.parse(fs.readFileSync(path.join(__dirname,'private-config.json'),'utf8'))}catch{return resolve({ok:false,error:'unavailable'})}
  const env={}
  for(const key of ['SystemRoot','WINDIR','SystemDrive','USERPROFILE','HOME','APPDATA','LOCALAPPDATA','TEMP','TMP'])if(process.env[key])env[key]=process.env[key]
  const child=execFile(config.python,['-I','-B','-X','utf8',config.script],{env,shell:false,windowsHide:true,timeout:50000,maxBuffer:256*1024},(err,stdout)=>{
    if(err)return resolve({ok:false,error:err.killed?'timeout':'unavailable'})
    try{const data=JSON.parse(stdout);resolve(data&&typeof data.ok==='boolean'?data:{ok:false,error:'unavailable'})}catch{resolve({ok:false,error:'unavailable'})}
  })
  child.stdin.on('error',()=>{});child.stdin.end(JSON.stringify(request))
})}
async function handle(req,res){
  if(req.url!=='/api/local-llm')return false
  const deny=(code,error)=>{respond(res,code,{ok:false,error});return true}
  if(req.method!=='POST'||!allowed(req))return deny(403,'forbidden')
  const h=req.headers
  if(!/^application\/json(?:;\s*charset=utf-8)?$/i.test(h['content-type']||'')||h['transfer-encoding']||h['content-encoding']||
    !/^[1-9]\d{0,4}$/.test(h['content-length']||'')||Number(h['content-length'])>16384)return deny(400,'invalid')
  if(active>=4)return deny(429,'busy')
  active++;let mutate=false
  try{
    const r=await body(req)
    if(!r||!['summary','save','save_all','add','test','models'].includes(r.action))return deny(400,'invalid')
    if(r.action!=='summary'){
      const actual=h['x-llm-csrf']
      if(typeof actual!=='string'||!/^[0-9a-f]{64}$/.test(actual)||!timingSafeEqual(Buffer.from(actual),Buffer.from(token)))return deny(403,'csrf')
      if(writing)return deny(429,'busy')
      mutate=writing=true
    }
    const data=await invoke(r)
    const errors=new Set(['invalid','storage','credential','busy','conflict','limit','auth','rate_limit','model_error','timeout','unavailable','models_unsupported','models_response'])
    if(!data.ok&&!errors.has(data.error))return deny(503,'unavailable')
    respond(res,data.ok?200:data.error==='conflict'?409:400,{...data,csrf:token})
  }catch{return deny(503,'unavailable')}finally{active--;if(mutate)writing=false}
  return true
}
module.exports={handle,allowed}
