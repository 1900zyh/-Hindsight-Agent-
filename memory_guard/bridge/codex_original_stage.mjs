import {readFileSync,writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {pathToFileURL} from 'node:url'

export async function stageCodexOriginalCopy(source,output,{stageModule,adapterModule}) {
  const {stage}=await import(pathToFileURL(stageModule).href)
  stage(source,output)
  const ipc=new URL('./codex_hook_ipc.mjs',import.meta.url).href
  const old='const guard = await import('+JSON.stringify(pathToFileURL(adapterModule).href)+');'
  for(const [file,event] of [['codex-hook.js','UserPromptSubmit'],['codex-sessionstart-hook.js','SessionStart'],['codex-stop-hook.js','Stop']]){
    const path=join(output,'dist',file),raw=readFileSync(path,'utf8')
    const prior=event==='Stop'?old:old+'\nawait guard.codex('+JSON.stringify(event)+', readHookEvent("codex"));'
    if(raw.split(prior).length!==2)throw new Error('Unrecognized staged official Codex entry')
    const replacement='const originalHost = await import('+JSON.stringify(ipc)+');\nawait originalHost.codexOriginalHook(readHookEvent("codex"));'
    writeFileSync(path,raw.replace(prior,()=>replacement))
  }
  return Object.freeze({upstream:source,output,events:['SessionStart','UserPromptSubmit','Stop'],officialNodeEntries:true})
}
