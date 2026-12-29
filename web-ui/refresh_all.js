// Bulk refresh stays scoped to the bank selected when the user clicks.
// Task receipts, rather than a submission response, determine completion.
const hsBulkRefresh = (() => {
  const active = new Map();
  const waiting = new Set(['pending','processing','queued','running','retrying']);
  function controller(api, bank, options = {}) {
    const sleep = options.sleep || (ms => new Promise(resolve => setTimeout(resolve, ms)));
    const now = options.now || Date.now;
    const interval = options.interval ?? 2000;
    const deadline = options.deadline ?? 600000;
    const listeners = new Set();
    let running = false, phase = 'idle', jobs = [], message = '', promise;
    function snapshot() {
      return {phase, running, jobs:jobs.map(({model, ...job}) => ({...job})), message,
        total:jobs.length, completed:jobs.filter(j => j.state === 'completed').length,
        failed:jobs.filter(j => j.state === 'failed').length,
        pending:jobs.filter(j => ['queued','pending','uncertain'].includes(j.state)).length};
    }
    function emit(model) { for (const fn of listeners) { try { fn(snapshot(), model); } catch {} } }
    async function pages(load, key) {
      let result = [], offset = 0, seen = new Set();
      for (;;) {
        const page = await load(offset);
        const rows = page?.[key], total = page?.total;
        if (!Array.isArray(rows) || !Number.isInteger(total) || total < 0 || !Number.isInteger(page.offset) || page.offset !== offset) {
          throw Error('列表返回异常，未提交刷新');
        }
        for (const row of rows) {
          const id = key === 'items' ? row.id : row.operation_id || row.id;
          if (typeof id !== 'string' || !id || seen.has(id)) throw Error('列表重复或缺少编号，未提交刷新');
          seen.add(id); result.push(row);
        }
        offset += rows.length;
        if (offset >= total) return result;
        if (!rows.length) throw Error('列表不完整，未提交刷新');
      }
    }
    async function operations() {
      return pages(offset => api.listOperations(bank, {type:'refresh_mental_model', limit:100, offset}), 'operations');
    }
    function fail(job, error) { job.state = 'failed'; job.error = error; }
    async function readResult(job, op) {
      if ((op.operation_id && op.operation_id !== job.operationId) ||
          (op.mental_model_id && op.mental_model_id !== job.id)) throw Error('Operation mismatch');
      if (op.status === 'completed') {
        if (op.details?.outcome?.startsWith('refresh_failed_')) {
          fail(job, '生成失败，原内容已保留');
        } else {
          job.state = 'completed'; job.error = ''; job.outcome = op.details?.outcome;
          try {
            const model = await api.getMentalModel(bank,job.id);
            if (model?.id === job.id && (!model.bank_id || model.bank_id === bank)) emit(model);
          } catch { job.error = '任务已完成，列表内容尚未重新读取'; }
        }
      } else if (['failed','cancelled','canceled'].includes(op.status)) {
        fail(job, op.status === 'failed' ? '后台刷新失败' : '后台任务已取消');
      } else if (waiting.has(op.status)) {
        job.state = 'pending';
      } else {
        job.state = 'uncertain'; job.error = '任务状态尚未确认';
      }
      emit();
    }
    async function submitJob(job) {
      job.started = new Date(now()).toISOString();
      job.state = 'pending'; emit();
      try {
        const receipt = await api.refreshMentalModel(bank, job.id);
        if (typeof receipt?.operation_id !== 'string' || !receipt.operation_id) throw Error('missing receipt');
        job.operationId = receipt.operation_id;
      } catch (error) {
        if ([400,401,403,404,405,409,422].includes(error?.status)) fail(job,'提交未被接受');
        else { job.state = 'uncertain'; job.error = '提交回执未确认，请核对进度，避免重复提交'; }
      }
      emit();
    }
    async function pool(queue,task) {
      let cursor = 0;
      const worker = async () => { while (cursor < queue.length) await task(queue[cursor++]); };
      await Promise.all(Array.from({length:Math.min(2,queue.length)},worker));
    }
    async function monitor() {
      const end = now() + deadline, errors = new Map(), paused = new Set();
      while (now() < end) {
        const queue = jobs.filter(j => j.state === 'pending' && j.operationId && !paused.has(j.id));
        if (!queue.length) break;
        await pool(queue,async job => {
          try { await readResult(job,await api.getOperationStatus(bank,job.operationId)); errors.delete(job.id); }
          catch {
            const count = (errors.get(job.id) || 0) + 1; errors.set(job.id,count);
            job.error = '暂时无法读取进度，任务可能仍在后台运行';
            if (count >= 3) paused.add(job.id);
            emit();
          }
        });
        if (jobs.every(j => j.state !== 'pending' || paused.has(j.id))) break;
        await sleep(interval);
      }
      for (const job of jobs.filter(j => j.state === 'pending')) job.error = '仍在后台处理，可继续查看进度';
      emit();
    }
    async function perform(mode) {
      running = true; phase = 'loading'; message = ''; if (mode === 'new') jobs = []; emit();
      try {
        if (mode === 'new') {
          // No search, tag, hide-pages or pagination state from the visible list.
          const models = await pages(offset => api.listMentalModels(bank,{detail:'basic',limit:100,offset}), 'items');
          if (models.some(m => m.bank_id && m.bank_id !== bank)) throw Error('列表所属记忆库不一致');
          const ops = await operations();
          jobs = models.map(model => {
            const op = ops.find(o => o.mental_model_id === model.id && waiting.has(o.status));
            return {id:model.id,name:model.name || model.id,state:op ? 'pending' : 'queued',
              operationId:op?.operation_id || op?.id || null, error:''};
          });
        } else if (mode === 'retry') {
          // Only retry terminal failures; successful or unconfirmed tasks stay untouched.
          for (const j of jobs.filter(j => j.state === 'failed')) {
            j.state = 'queued'; j.operationId = null; j.error = '';
          }
        } else {
          const ops = jobs.some(j => j.state === 'uncertain') ? await operations() : [];
          for (const j of jobs.filter(j => j.state === 'uncertain')) {
            if (j.operationId) { j.state = 'pending'; continue; }
            const matches = ops.filter(o => o.mental_model_id === j.id &&
              Number.isFinite(Date.parse(o.created_at)) && Date.parse(o.created_at) >= Date.parse(j.started) - 1000);
            if (matches.length === 1) {
              j.operationId = matches[0].operation_id || matches[0].id; j.state = 'pending'; j.error = '';
            }
          }
        }
        // Finish all submissions before polling. Accepted tasks survive leaving
        // this page; at most two HTTP requests are made concurrently.
        phase = 'submitting'; emit();
        await pool(jobs.filter(j => j.state === 'queued'),submitJob);
        phase = 'running'; emit();
        await monitor();
        phase = jobs.some(j => ['pending','uncertain'].includes(j.state)) ? 'waiting' : 'done';
        message = !jobs.length ? '当前记忆库没有心智模型' : '';
      } catch {
        phase = 'error'; message = '无法完整读取模型或任务列表，本次未继续提交，请稍后重试';
      } finally { running = false; emit(); }
      return snapshot();
    }
    return {
      snapshot,
      subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
      start(mode = 'new') {
        if (running) return promise;
        if (!['new','retry','resume'].includes(mode)) throw Error('invalid action');
        if (mode === 'new' && jobs.some(j => ['pending','uncertain'].includes(j.state))) mode = 'resume';
        promise = perform(mode); return promise;
      },
    };
  }
  function client(api) {
    async function request(path,args) {
      const abort = new AbortController();
      const timer = setTimeout(() => abort.abort(),30000);
      try { return await api.fetchApi(path,{...args,signal:abort.signal},{suppressErrorToast:true}); }
      finally { clearTimeout(timer); }
    }
    const base = bank => '/api/banks/'+encodeURIComponent(bank);
    return {
      listMentalModels:(bank,args) => request(base(bank)+'/mental-models?'+new URLSearchParams(args)),
      listOperations:(bank,args) => request('/api/operations/'+encodeURIComponent(bank)+'?'+new URLSearchParams(args)),
      refreshMentalModel:(bank,id) => request(base(bank)+'/mental-models/'+encodeURIComponent(id)+'/refresh',{method:'POST'}),
      getOperationStatus:(bank,id) => request(base(bank)+'/operations/'+encodeURIComponent(id)),
      getMentalModel:(bank,id) => request(base(bank)+'/mental-models/'+encodeURIComponent(id)),
    };
  }
  function get(api,bank) {
    if (!active.has(bank)) active.set(bank,controller(client(api),bank));
    return active.get(bank);
  }
  return {controller,get};
})();

function HsRefreshAll({React,jsx,api,bankId,onModel,onBusy,blocked}) {
  const state = hsBulkRefresh.get(api,bankId);
  const [progress,setProgress] = React.useState(() => state.snapshot());
  const callbacks = React.useRef({onModel,onBusy}); callbacks.current = {onModel,onBusy};
  React.useEffect(() => {
    function update(value,model) {
      setProgress(value);
      callbacks.current.onBusy(value.jobs.filter(j => ['queued','pending','uncertain'].includes(j.state)).map(j=>j.id));
      if (model) callbacks.current.onModel(model);
    }
    update(state.snapshot());
    return state.subscribe(update);
  },[state]);
  const {running,phase,total,completed,failed,pending,message} = progress;
  const title = '刷新当前记忆库的全部心智模型，包含筛选或隐藏的模型。使用各模型现有刷新模式，可能产生模型调用费用。已提交任务在后台处理。';
  const label = running ? phase === 'loading' ? '读取模型…' : (phase === 'submitting' ? '提交中 ' : '刷新中 ')+completed+'/'+total : phase === 'waiting' ? '继续查看进度' : '刷新全部';
  const status = message || (total ? '共 '+total+' 个，已完成 '+completed+' 个'+(failed ? '，失败 '+failed+' 个' : '')+
    (pending ? '，待确认 '+pending+' 个' : '') : '');
  const problems = progress.jobs.filter(j => j.error);
  return jsx.jsxs('div',{'data-hs-bulk-refresh':bankId,className:'flex flex-wrap items-center gap-2',children:[
    jsx.jsxs('button',{type:'button',className:'inline-flex items-center gap-2 rounded-lg border border-border bg-background px-3 h-9 text-sm font-medium text-foreground hover:bg-muted disabled:opacity-50 disabled:cursor-not-allowed',
      title,disabled:running || blocked,'aria-label':label,'aria-busy':running,
      onClick:()=>state.start(phase === 'waiting' ? 'resume' : 'new'),children:[
        jsx.jsx('span',{'aria-hidden':true,children:'↻',style:{fontSize:'18px'}}),label]}),
    !running && failed > 0 && jsx.jsx('button',{type:'button',className:'text-sm underline text-primary disabled:opacity-50',disabled:blocked,
      onClick:()=>state.start('retry'),children:'重试失败项'}),
    status && jsx.jsx('span',{role:'status','aria-live':'polite',className:'text-xs text-muted-foreground',children:status}),
    problems.length > 0 && jsx.jsxs('details',{className:'text-xs text-muted-foreground',children:[
      jsx.jsx('summary',{className:'cursor-pointer',children:'查看提示'}),
      jsx.jsx('ul',{className:'mt-1 space-y-1 max-w-lg',children:problems.map(j => jsx.jsx('li',{children:j.name+' — '+j.error},j.id))})]}),
  ]});
}
if (typeof module !== 'undefined' && module.exports) module.exports = {controller:hsBulkRefresh.controller};
