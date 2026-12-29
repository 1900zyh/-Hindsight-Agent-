const test = require('node:test');
const assert = require('node:assert/strict');
const {controller} = require('../refresh_all.js');

function fixture(models = [{id:'m1',name:'one'},{id:'m2',name:'two'}]) {
  const calls = [], states = new Map();
  let count = 0;
  const api = {
    async listMentalModels(bank,args) {
      calls.push(['list',bank,args]);
      return {items:models.slice(args.offset,args.offset+args.limit),total:models.length,offset:args.offset};
    },
    async listOperations(bank,args) {
      calls.push(['ops',bank,args]);
      return {operations:[],total:0,offset:args.offset};
    },
    async refreshMentalModel(bank,id,...args) {
      calls.push(['refresh',bank,id,...args]);
      const operation_id = 'op-'+(++count); states.set(operation_id,'completed');
      return {operation_id,status:'pending'};
    },
    async getOperationStatus(bank,id) {calls.push(['status',bank,id]);return {status:states.get(id)};},
    async getMentalModel(bank,id) {calls.push(['model',bank,id]);return {id,bank_id:bank,content:'refreshed'};},
  };
  const run = controller(api,'bank-A',{interval:1,sleep:async()=>{}});
  return {api,run,calls,states};
}

test('one click refreshes all pages, uses default modes and verifies completion',async()=>{
  const f=fixture(Array.from({length:207},(_,i)=>({id:'m'+i,name:'M'+i})));
  const updates=[];f.run.subscribe((s,model)=>{if(model)updates.push(model.id);});
  const p=f.run.start(), second=f.run.start(); assert.equal(p,second);
  const s=await p;
  assert.equal(s.completed,207);assert.equal(s.failed,0);assert.equal(s.running,false);
  assert.deepEqual(f.calls.filter(c=>c[0]==='list').map(c=>c[2].offset),[0,100,200]);
  assert.equal(f.calls.filter(c=>c[0]==='refresh').length,207);
  assert.equal(updates.length,207);
  for(const c of f.calls)assert.equal(c[1],'bank-A');
  for(const c of f.calls.filter(c=>c[0]==='refresh'))assert.equal(c.length,3);
});

test('at most two requests run and acceptance does not count as completion',async()=>{
  const f=fixture([{id:'a'},{id:'b'},{id:'c'}]);
  let releases=[];f.api.getOperationStatus=async()=>new Promise(resolve=>releases.push(resolve));
  const p=f.run.start();
  while(releases.length<2)await new Promise(r=>setImmediate(r));
  assert.equal(f.calls.filter(c=>c[0]==='refresh').length,3);
  assert.equal(f.run.snapshot().completed,0);
  releases.shift()({status:'completed'});releases.shift()({status:'failed'});
  while(!releases.length)await new Promise(r=>setImmediate(r));
  releases.shift()({status:'completed'});
  const s=await p;assert.equal(s.completed,2);assert.equal(s.failed,1);
});

test('submissions are bounded to two and all are queued before polling',async()=>{
  const f=fixture([{id:'a'},{id:'b'},{id:'c'}]);let releases=[];
  f.api.refreshMentalModel=async(bank,id)=>{f.calls.push(['refresh',bank,id]);return new Promise(resolve=>releases.push(()=>resolve({operation_id:'op-'+id,status:'pending'})));};
  f.api.getOperationStatus=async()=>({status:'completed'});
  const p=f.run.start();
  while(releases.length<2)await new Promise(r=>setImmediate(r));
  assert.equal(f.calls.filter(c=>c[0]==='refresh').length,2);
  assert.equal(f.calls.filter(c=>c[0]==='status').length,0);
  releases.shift()();releases.shift()();
  while(!releases.length)await new Promise(r=>setImmediate(r));
  releases.shift()();assert.equal((await p).completed,3);
});

test('adopt already running operations without another POST',async()=>{
  const f=fixture();f.states.set('existing','completed');
  f.api.listOperations=async(bank,args)=>({operations:[{id:'existing',mental_model_id:'m2',status:'processing'}],total:1,offset:args.offset});
  const s=await f.run.start();assert.equal(s.completed,2);
  assert.deepEqual(f.calls.filter(c=>c[0]==='refresh').map(c=>c[2]),['m1']);
});

test('failed generated content is a failure; retry does not resend successful tasks',async()=>{
  const f=fixture();let failed=true;
  f.api.getOperationStatus=async(bank,id)=>({status:'completed',details:{outcome:failed&&id==='op-2'?'refresh_failed_empty_candidate':'content_unchanged'}});
  let s=await f.run.start();assert.equal(s.completed,1);assert.equal(s.failed,1);
  failed=false;s=await f.run.start('retry');assert.equal(s.completed,2);assert.equal(s.failed,0);
  assert.deepEqual(f.calls.filter(c=>c[0]==='refresh').map(c=>c[2]),['m1','m2','m2']);
});

test('transport uncertainty does not blindly replay; resume checks existing receipts',async()=>{
  const f=fixture([{id:'m1'}]);
  f.api.refreshMentalModel=async()=>{f.calls.push(['refresh','bank-A','m1']);throw Error('connection lost');};
  let s=await f.run.start();assert.equal(s.phase,'waiting');assert.equal(s.completed,0);
  s=await f.run.start();assert.equal(s.phase,'waiting');assert.equal(f.calls.filter(c=>c[0]==='refresh').length,1);
  f.api.listOperations=async(bank,args)=>({operations:[{id:'found',mental_model_id:'m1',created_at:new Date().toISOString(),status:'completed'}],total:1,offset:args.offset});
  f.states.set('found','completed');s=await f.run.start('resume');assert.equal(s.completed,1);
  assert.equal(f.calls.filter(c=>c[0]==='refresh').length,1);
});

test('known request rejection can be retried while polling outages remain pending',async()=>{
  const f=fixture([{id:'m1'}]);const refresh=f.api.refreshMentalModel;
  f.api.refreshMentalModel=async()=>{throw Object.assign(Error('forbidden'),{status:403});};
  let s=await f.run.start();assert.equal(s.failed,1);
  f.api.refreshMentalModel=refresh;let reads=0;
  f.api.getOperationStatus=async()=>{reads++;throw Error('offline');};
  s=await f.run.start('retry');assert.equal(reads,3);assert.equal(s.phase,'waiting');
  f.api.getOperationStatus=async()=>({status:'completed'});
  s=await f.run.start('resume');assert.equal(s.completed,1);
  assert.equal(f.calls.filter(c=>c[0]==='refresh').length,1);
});

test('pagination and bank validation stop before submitting a partial list',async()=>{
  for(const mode of ['missing','duplicate','bank']) {
    const f=fixture();f.api.listMentalModels=async(bank,args)=>mode==='bank'?
      {items:[{id:'m',bank_id:'other'}],total:1,offset:args.offset}:mode==='missing'?
      {items:[],total:4,offset:args.offset}:{items:[{id:'m'},{id:'m'}],total:2,offset:args.offset};
    const s=await f.run.start();assert.equal(s.phase,'error');assert.equal(f.calls.length,0);
  }
});

test('empty bank, polling deadline and unsubscribe are well defined',async()=>{
  let f=fixture([]);let s=await f.run.start();assert.equal(s.total,0);assert.match(s.message,/没有/);
  f=fixture([{id:'m1'}]);let time=0, notifications=0;
  f.api.getOperationStatus=async()=>({status:'processing'});
  const c=controller(f.api,'bank-A',{now:()=>time,deadline:3,sleep:async()=>{time++;}});
  const off=c.subscribe(()=>notifications++);s=await c.start();assert.equal(s.phase,'waiting');
  off();const prev=notifications;f.api.getOperationStatus=async()=>({status:'completed'});
  s=await c.start('resume');assert.equal(s.completed,1);assert.equal(notifications,prev);
  assert.equal(f.calls.filter(c=>c[0]==='refresh').length,1);
});

test('another bank has its own queue and a known unknown status can resume',async()=>{
  const f=fixture([{id:'m1'}]);let final=false;
  f.api.getOperationStatus=async()=>({status:final?'completed':'new-status'});
  let s=await f.run.start();assert.equal(s.phase,'waiting');
  final=true;s=await f.run.start('resume');assert.equal(s.completed,1);
  const b=controller(f.api,'bank-B',{sleep:async()=>{}});await b.start();
  assert.deepEqual(f.calls.filter(c=>c[0]==='refresh').map(c=>c[1]),['bank-A','bank-B']);
});
