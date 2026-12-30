const test=require('node:test')
const assert=require('node:assert/strict')
const {HsWorkspaceNav}=require('../dashboard/site_shell.js')
const walk=node=>node&&typeof node==='object'?[node,...(node.children||[]).flatMap(walk)]:[]

function render(path,ready=true){
  const routes=[],effects=[]
  const React={useState:()=>[ready,()=>{}],useEffect:fn=>effects.push(fn),
    createElement:(type,props,...children)=>({type,props:props||{},children})}
  const tree=HsWorkspaceNav({React,path,navigate:href=>routes.push(href)})
  return {tree,routes,effects,links:walk(tree).filter(node=>node.type==='a')}
}

test('server and first client render do not add hydration-only markup',()=>{
  assert.equal(render('/dashboard',false).tree,null)
})
test('workspace navigation contains only existing directory routes',()=>{
  const {links}=render('/dashboard')
  assert.deepEqual(links.map(link=>link.props.href),['/dashboard','/knowledge-banks'])
  assert.equal(links[0].props['aria-current'],'page')
})
test('document library marks its own navigation item active',()=>{
  const {links}=render('/knowledge-banks')
  assert.equal(links[1].props['aria-current'],'page')
  assert.equal(links[0].props['aria-current'],undefined)
})
test('project, preference, login and knowledge details keep their own shell',()=>{
  for(const path of ['/banks/example','/banks/personal-preferences','/banks/personal-preferences-dsh','/login','/knowledge-banks/manual']){
    assert.equal(render(path).tree,null)
  }
})
test('ordinary navigation uses the existing router once',()=>{
  const {links,routes}=render('/dashboard');let prevented=0
  links[1].props.onClick({button:0,preventDefault:()=>prevented++})
  assert.deepEqual(routes,['/knowledge-banks']);assert.equal(prevented,1)
})
test('modified clicks retain native browser navigation',()=>{
  const {links,routes}=render('/dashboard')
  for(const fields of [{ctrlKey:true},{metaKey:true},{shiftKey:true},{altKey:true},{button:1}]){
    links[1].props.onClick({button:0,preventDefault:()=>assert.fail('Native navigation was prevented'),...fields})
  }
  assert.deepEqual(routes,[])
})
test('the UI helper adds no data fetch, write or model operation',()=>{
  const fs=require('node:fs'),path=require('node:path')
  const code=fs.readFileSync(path.join(__dirname,'../dashboard/site_shell.js'),'utf8')
  assert.doesNotMatch(code,/\bfetch\s*\(|XMLHttpRequest|localStorage|sessionStorage|innerHTML|dangerouslySetInnerHTML/)
})
