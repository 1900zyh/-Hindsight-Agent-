const {test}=require('node:test')
const assert=require('node:assert/strict')
const {allowed}=require('../llm_api.cjs')
function request(overrides={}){return {socket:{remoteAddress:'127.0.0.1',localAddress:'127.0.0.1',localPort:9999},
  headers:{host:'127.0.0.1:9999',origin:'http://127.0.0.1:9999','sec-fetch-site':'same-origin','x-llm-client':'dashboard-v1'},
  rawHeaders:['Host','127.0.0.1:9999','Origin','http://127.0.0.1:9999'],...overrides}}
test('allows local same-origin dashboard',()=>assert.equal(allowed(request()),true))
test('rejects remote address',()=>assert.equal(allowed(request({socket:{remoteAddress:'192.0.2.1'}})),false))
test('rejects foreign origin',()=>{const r=request();r.headers.origin='https://example.invalid';assert.equal(allowed(r),false)})
test('rejects absent client marker',()=>{const r=request();delete r.headers['x-llm-client'];assert.equal(allowed(r),false)})
test('rejects duplicate header',()=>{const r=request();r.rawHeaders.push('Host','evil');assert.equal(allowed(r),false)})
test('rejects forwarded headers',()=>{const r=request();r.rawHeaders.push('X-Forwarded-Host','evil');assert.equal(allowed(r),false)})
test('rejects DNS rebinding host',()=>{const r=request();r.headers.host='example.invalid:9999';assert.equal(allowed(r),false)})
