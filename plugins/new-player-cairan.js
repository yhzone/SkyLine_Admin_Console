'use strict';

// XYSky v1.1.5-rc7. Private dashboard. All game data via XYSky repositories only.
// Configure a FIXED Unix second at release; zero deliberately disables registration.
const RELEASE = {
  since: 0, // 上线时间（Unix 秒）；0 表示不启用自动注册，部署时按实际时间填写
  mode: 'preview', // preview | apply
  cohort: [], // optional exact account IDs; [] means all eligible NEW accounts
  revision: 1, // change only for a deliberately new initialization campaign
  constellation: true,
  settleActive: true, // only active AP25 instances, never completed/unclaimed ones
  removeLegacy: false, // optional: only the five exact legacy IDs, never a prefix purge
};
const VERSION = '2.1.0';
const TASKS = Array.from({length: 5}, (_, i) => `ap25_fetch_0${i + 1}`);
const STARS = [
  ['ap_25_dummy_1', 'dummy'], ['cartwheel', 'ad_spirit'], ['ap_25_dummy_2', 'dummy'],
  ['hypedance', 'ad_spirit'], ['ap_25_dummy_3', 'dummy'],
];
const LEGACY = TASKS.map(t => t.replace('ap25_', 'ap25basement_'));
const DELAYS = [1000, 3000, 9000];
const MAX_USERS = 256;
const MAX_RUNNING = 2;
const now = () => Math.floor(Date.now() / 1000);
let stop;

function buildPlan(cfg) {
  const plan = [];
  for (const task of TASKS) {
    const id = 'ap06unlock_' + task;
    plan.push(['item', id, 'ap06unlock', 'spirit_unlock_400', 0]);
    for (const phase of ['quest_started', 'quest_done', 'claimFx']) {
      plan.push(['world', `${id}_${phase}`, 'level', 'status_service', 1]);
    }
  }
  if (cfg.constellation) {
    for (const [id, type] of STARS) plan.push(['world', id, type, 'cairan_auto', 1]);
  }
  return plan;
}

// Management channel: filesystem protected AF_UNIX only. No routes on the game network.
const fs = require('node:fs');
const http = require('node:http');
const crypto = require('node:crypto');
const stateDir = '/opt/xysky-admin/state/initializer';
const socketDir = '/run/skyline-init';
const uuid = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i;
const valid = id => typeof id === 'string' && uuid.test(id) && !id.startsWith('00000000-0000-0000-0000-');
function safeDir(dir) {
  fs.mkdirSync(dir,{recursive:true,mode:0o700});
  const st=fs.lstatSync(dir);
  if(!st.isDirectory() || st.uid!==process.getuid() || (st.mode & 0o077) || fs.realpathSync(dir)!==dir) throw Error('private directory required');
}
function atomic(path, data) {
  const tmp=path+'.'+crypto.randomUUID()+'.tmp';
  fs.writeFileSync(tmp,data,{flag:'wx',mode:0o600});
  fs.renameSync(tmp,path);
}
function dashboard(api, repos, autoBusy, isStopped) {
  safeDir(stateDir); safeDir(socketDir);
  const file=stateDir+'/summary.json';
  const {users,items,worlds}=repos;
  const state=fs.existsSync(file)?JSON.parse(fs.readFileSync(file,'utf8')):{enabled:true,constellation:true,revision:1,records:[],retry:[],total:{ok:0,failed:0,manual:0,auto:0},last:null};
  if(typeof state.enabled!=='boolean'||typeof state.constellation!=='boolean'||!Number.isSafeInteger(state.revision)||!Array.isArray(state.records)||!Array.isArray(state.retry)) throw Error('bad initialization settings');
  let job=state.last, dirty=false;
  const save=()=>{if(isStopped())throw Error('stopped');atomic(file,JSON.stringify(state));dirty=false;};
  const remember=(kind,actor,id,status,detail)=>{
    if(isStopped())return;
    if(kind!=='config') {
      if(status==='failed') {state.total.failed++;if(!state.retry.includes(id))state.retry.push(id);}
      if(status==='ok'){state.total.ok++;state.total[kind==='auto'?'auto':'manual']++;state.retry=state.retry.filter(x=>x!==id);}
    }
    state.records.unshift({at:now(),kind,actor,id,status,detail});state.records.length=Math.min(state.records.length,120);dirty=true;
  };
  const flush=()=>{if(dirty&&!isStopped())try{save();}catch{api.logger.warn('initializer summary save failed');}};
  const timer=setInterval(flush,2000);timer.unref?.();
  const outputs=j=>{if(!j)return null;const {plan,targets,token,...pub}=j;return pub;};
  const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const check=j=>{if(isStopped()||job!==j||j.status==='cancelled')throw Error('cancelled');};
  const locked=()=>['scanning','ready','running'].includes(job?.status);
  function finish(j,status,note) {
    if(isStopped()||j!==job)return;
    j.status=status;j.note=note;j.targets=[];state.last=outputs(j);dirty=true;flush();
  }
  function info(actor) {
    const view=outputs(job);
    if(view){view.owned=job.actor===actor;view.token=view.owned && ['ready','scanning'].includes(job.status)?job.token:'';}
    return {enabled:state.enabled,constellation:state.constellation,since:RELEASE.since,revision:state.revision,
      version:VERSION,busy:autoBusy.size,total:state.total,records:state.records,retryCount:state.retry.length,job:view};
  }
  const eligible=async(id,j)=>{
    if(!valid(id))return 0;
    const u=await users.getUser(id);check(j);
    if(!u||u.user_id!==id)return 0;
    const t=Number(u.created_at);
    if(!Number.isSafeInteger(t)||t<1||t>now()||['admin','system','bot','service'].includes(String(u.user_group||'').toLowerCase()))return 0;
    return j.kind==='batch' && t>=RELEASE.since?0:t;
  };
  async function missing(id,j) {
    check(j);
    const a=await items.getItemUnlockIds(id);check(j);
    const b=await worlds.getWorldUnlockIds(id);check(j);
    if(!Array.isArray(a)||!Array.isArray(b)||a.some(x=>typeof x!=='string')||b.some(x=>typeof x!=='string'))throw Error('invalid ids');
    const sets={item:new Set(a),world:new Set(b)};
    return j.plan.filter(([k,key])=>!sets[k].has(key));
  }
  async function scan(j) {
    try {
      const ids=j.kind==='single'?[j.target]:j.kind==='retry'?[...state.retry]:[...new Set((await users.getAllWithCurrency(['candles'])).map(u=>u.user_id))];
      check(j);j.total=ids.length;
      if(ids.length>20000)throw Error('scope too large');
      for(const id of ids) {
        check(j);const created=await eligible(id,j);check(j);
        if(!created)j.excluded++;
        else {
          j.eligible++;
          const need=await missing(id,j);check(j);
          if(!need.length)j.already++;
          else {
            j.targets.push({id,created,keys:new Set(need.map(r=>r[1]))});j.pending++;
            for(const [kind,,,source] of need)j[kind==='item'?'items':source==='cairan_auto'?'stars':'worlds']++;
          }
        }
        j.scanned++; if(j.scanned%4===0) await pause(12);
      }
      check(j);
      if(!j.pending)return finish(j,'done',j.eligible?'范围内已全部补齐，无需写入。':'没有符合条件的玩家。');
      j.status='ready';j.expires=now()+600;j.note='预览有效期 10 分钟。只会补齐本次预览中仍缺少的项目。';
    } catch {if(j.status!=='cancelled')finish(j,'failed','预览读取失败，本次未提交。请重新预览。');}
  }
  async function execute(j) {
    try {
      for(const {id,created,keys} of j.targets) {
        check(j);
        let reason='核对玩家';
        try {
          if(await eligible(id,j)!==created || autoBusy.has(id))throw Error('account busy');
          reason='读取解锁';const needs=(await missing(id,j)).filter(row=>keys.has(row[1]));
          if(!needs.length){j.skipped++;state.retry=state.retry.filter(x=>x!==id);continue;}
          reason='提交缺失项';
          for(const [kind,key,type,src,ack] of needs) {
            check(j);
            if(kind==='item')await items.ensureItemUnlock(id,key,type,src,ack);
            else await worlds.ensureWorldUnlockFull(id,key,type,src,ack);
          }
          reason='回读确认';if((await missing(id,j)).some(row=>keys.has(row[1])))throw Error('not verified');
          check(j);j.ok++;j.written+=needs.length;remember(j.kind,j.actor,id,'ok',`回读通过 · 补齐 ${needs.length} 项`);
        } catch {
          check(j);j.failed++;remember(j.kind,j.actor,id,'failed',reason+'未完成，可重新预览');
        } finally {j.processed++;dirty=true;}
        if(j.processed%20===0) {state.last={...outputs(j),status:'failed',note:'上次受中断，请重新预览剩余项目。'};flush();}
        await pause(45);
      }
      finish(j,'done',j.failed?'有未完成项，请预览失败列表。':'补齐结束，已回读检查。');
    } catch {finish(j,'failed','执行中断，请重新预览，仅补剩余缺失项。');}
  }
  const send=(res,code,obj)=>{res.writeHead(code,{'content-type':'application/json','connection':'close'});res.end(JSON.stringify(obj));};
  function dispatch(b,res){
    const actor=b.actor,action=b.action;
    const reject=msg=>send(res,409,{error:msg});
    if(isStopped()||typeof actor!=='string'||!actor.length||actor.length>128)return reject('操作人无效');
    if(job?.status==='ready' && now()>=job.expires)finish(job,'expired','预览已过期，请重新生成。');
    if(action==='status')return send(res,200,info(actor));
    if(action==='config'){
      if(locked()||autoBusy.size)return reject('有初始化或预览任务，请在任务结束后修改设置。');
      if(b.revision!==state.revision || typeof b.enabled!=='boolean'||typeof b.constellation!=='boolean')return reject('设置已变更，请刷新。');
      const prev={...state,records:[...state.records]};
      state.enabled=b.enabled;state.constellation=b.constellation;state.revision++;
      remember('config',actor,'','ok',`自动${state.enabled?'开启':'关闭'} · 星盘${state.constellation?'开启':'关闭'}`);
      try{save();}catch{Object.assign(state,prev);return reject('保存失败，配置未更新。');}
    } else if(['batch','single','retry'].includes(action)) {
      if(locked())return reject('已有预览或任务进行中。');
      if(action==='single'&&!valid(b.user_id))return reject('请填写有效的玩家 UUID。');
      const j=job={kind:action,target:action==='single'?b.user_id:'',actor,status:'scanning',token:crypto.randomUUID(),targets:[],
        plan:buildPlan(state),constellation:state.constellation,scanned:0,total:0,eligible:0,excluded:0,already:0,pending:0,items:0,worlds:0,stars:0,processed:0,ok:0,failed:0,skipped:0,written:0,expires:0,note:'正在读取解锁状态，尚未写入。'};
      void scan(j);
    } else if(['confirm','cancel'].includes(action)){
      if(!job||!job.token||job.token!==b.token||job.actor!==actor||!['scanning','ready'].includes(job.status))return reject('预览已失效或已被提交。');
      if(action==='cancel') finish(job,'cancelled','已取消，未写入。');
      else {
        if(job.status!=='ready'||!job.pending||b.confirmation!==(job.kind==='single'?'确认补齐':`确认补齐 ${job.pending} 人`))return reject('确认文字或人数不匹配。');
        job.status='running';job.note='正在逐人核对并补齐。';state.last={...outputs(job),status:'failed',note:'任务被中断，重新预览可继续。'};
        try{save();}catch{job.status='ready';return reject('无法记录批次，尚未执行。');}
        void execute(job);
      }
    } else return reject('不支持的操作');
    send(res,200,info(actor));
  }
  const sock=`${socketDir}/${crypto.randomUUID()}.sock`;
  const server=http.createServer((req,res)=>{
    if(req.method!=='POST'||req.url!=='/manage'||!(Number(req.headers['content-length'])<=4096))return send(res,400,{});
    let body='';req.setEncoding('utf8');req.on('data',s=>{body+=s;});req.on('error',()=>{});
    req.on('end',()=>{try{dispatch(JSON.parse(body),res);}catch{send(res,400,{error:'参数无效'});}});
  });
  server.maxConnections=12;server.setTimeout(6000,s=>s.destroy());server.on('error',()=>api.logger.warn('initializer local API unavailable'));
  server.listen(sock,()=>{
    if(isStopped())return server.close();
    fs.chmodSync(sock,0o600);atomic(socketDir+'/endpoint',sock);api.logger.info('initializer private API ready v2.1.0');
  });
  return {state,remember,close(){clearInterval(timer);flush();server.close();}};
}

function init(api) {
  dispose();
  const cfg = RELEASE;
  const log = api.logger;
  if (cfg.since === 0) { log.warn('cairan disabled: set a fixed release cutoff'); return; }
  if (!Number.isSafeInteger(cfg.since) || cfg.since < 1704067200 || cfg.since > 4102444800 ||
      !['preview', 'apply'].includes(cfg.mode) || !Number.isSafeInteger(cfg.revision) || cfg.revision < 1 ||
      !Array.isArray(cfg.cohort) || cfg.cohort.some(v => typeof v !== 'string' || !v.trim()) ||
      [cfg.constellation, cfg.settleActive, cfg.removeLegacy].some(v => typeof v !== 'boolean')) {
    throw new Error('invalid Cairan release settings');
  }
  const {userRepository: users, itemUnlockRepository: items, worldUnlockRepository: worlds,
    questRepository: quests, playerVarRepository: vars} = api.db;
  const required = [[users, 'getUser'], [items, 'getItemUnlockIds'], [worlds, 'getWorldUnlocks'],
    [vars, 'getPlayerVar'], [quests, 'getQuestsByName']];
  if (cfg.mode === 'apply') {
    required.push([items, 'ensureItemUnlock'], [worlds, 'ensureWorldUnlockFull'], [vars, 'setPlayerVar']);
    if (cfg.settleActive) required.push([quests, 'getQuest'], [quests, 'markQuestCollected']);
    if (cfg.removeLegacy) required.push([worlds, 'deleteWorldUnlock']);
  }
  for (const [repo, name] of required) {
    if (typeof repo?.[name] !== 'function') throw new Error(`missing XYSky API: ${name}`);
  }
  const marker = `cairan_ap25_v2_r${cfg.revision}`;
  const plans = [buildPlan({...cfg,constellation:false}),buildPlan({...cfg,constellation:true})];
  const cohort = new Set(cfg.cohort);
  const jobs = new Map();
  const queue = [];
  let stopped = false, busy = 0, lastOverflow = -Infinity;
  const guard = () => { if (stopped) throw new Error('disposed'); };
  const counters = {completed: 0, retries: 0, failed: 0, dropped: 0};

  for (const [r,k] of [[worlds,'getWorldUnlockIds'],[users,'getAllWithCurrency']]) if(typeof r[k]!=='function') throw Error('missing XYSky API: '+k);
  const control=dashboard(api,{users,worlds,items},jobs,()=>stopped);
  async function snapshot(id,plan) {
    guard();
    const ids = await items.getItemUnlockIds(id);
    guard();
    const rows = await worlds.getWorldUnlocks(id);
    guard();
    const list = await quests.getQuestsByName(id, [...TASKS]);
    if (!Array.isArray(ids) || ids.some(v => typeof v !== 'string') ||
        !Array.isArray(rows) || rows.some(r => typeof r?.unlock_id !== 'string') ||
        !Array.isArray(list) || list.some(q => typeof q?.quest_name !== 'string')) {
      throw new Error('invalid API response');
    }
    const owned = new Set(ids);
    const found = new Map(rows.map(r => [r.unlock_id, r]));
    const missing = plan.filter(([kind, key]) => !(kind === 'item' ? owned : found).has(key));
    const unacked = plan.filter(([kind, key]) => kind === 'world' && found.has(key) &&
      Number(found.get(key).ack) === 0).length;
    const active = list.filter(q => TASKS.includes(q.quest_name) && q.status === 'active');
    if (active.length > 20 || active.some(q => !q.quest_id || (q.user_id != null && q.user_id !== id))) {
      throw new Error('unexpected quest scope');
    }
    return {missing, active, unacked, legacy: LEGACY.filter(key => found.has(key))};
  }

  async function settle(id, row) {
    guard();
    const fresh = await quests.getQuest(row.quest_id, id);
    if (!fresh || fresh.status !== 'active') return;
    if (fresh.quest_id !== row.quest_id || fresh.quest_name !== row.quest_name ||
        (fresh.user_id != null && fresh.user_id !== id)) throw new Error('quest changed');
    let data = fresh.user_data ?? fresh.userData ?? {};
    if (typeof data === 'string') data = JSON.parse(data);
    if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('unexpected quest data');
    guard();
    await quests.markQuestCollected(row.quest_id, id, data);
  }

  async function work(job) {
    const id = job.id;
    const settings=control.state;
    if(!settings.enabled || settings.revision!==job.revision)return;
    const plan=plans[Number(settings.constellation)];
    guard();
    job.step = 'eligibility';
    const user = await users.getUser(id);
    if (!user) throw new Error('not ready');
    if (user.user_id != null && user.user_id !== id) throw new Error('user mismatch');
    const created = Number(user.created_at);
    if (!Number.isSafeInteger(created) || created < cfg.since || created > now()) return;
    if (job.created != null && job.created !== created) throw new Error('account changed');
    job.created = created;
    guard();
    job.step = 'marker';
    if ((await vars.getPlayerVar(id, marker)) != null) return;
    guard();
    if ((await vars.getPlayerVar(id, 'cairan_auto_complete_v1')) != null) return;
    job.step = 'inspect';
    const before = await snapshot(id,plan);
    if (cfg.mode === 'preview') {
      if (!stopped) log.info(`cairan preview missing=${before.missing.length} active=${before.active.length} legacy=${before.legacy.length} unacked=${before.unacked}`);
      return;
    }
    job.step = 'unlock';
    for (const [kind, key, type, source, ack] of before.missing) {
      guard();
      if (kind === 'item') await items.ensureItemUnlock(id, key, type, source, ack);
      else await worlds.ensureWorldUnlockFull(id, key, type, source, ack);
    }
    job.step = 'verify-unlocks';
    const after = before.missing.length ? await snapshot(id,plan) : before;
    if (after.missing.length) throw new Error('incomplete unlocks');
    job.step = 'settle';
    if (cfg.settleActive) for (const row of after.active) await settle(id, row);
    if (cfg.removeLegacy) for (const key of after.legacy) {
      guard();
      await worlds.deleteWorldUnlock(id, key);
    }
    if (!job.final) {
      // Wait for late engine initialization. No unconditional second write pass.
      job.final = true;
      return 'confirm';
    }
    job.step = 'verify-final';
    const check = await snapshot(id,plan);
    if (check.missing.length || (cfg.settleActive && check.active.length) ||
        (cfg.removeLegacy && check.legacy.length)) throw new Error('incomplete');
    guard();
    job.step = 'commit-marker';
    await vars.setPlayerVar(id, marker, JSON.stringify({version: VERSION, at: now(), count: plan.length}));
    control.remember('auto','系统',id,'ok',`自动核验 ${plan.length} 项`);
    counters.completed++;
    log.info(`cairan verified entries=${plan.length} existingUnacked=${check.unacked} legacyLeft=${check.legacy.length}`);
  }

  function schedule(job, delay) {
    job.timer = setTimeout(() => {
      if (stopped) return;
      job.timer = null;
      queue.push(job);
      pump();
    }, delay);
    job.timer.unref?.();
  }
  async function run(job) {
    let reschedule;
    try {
      if (await work(job) === 'confirm') reschedule = 14000;
    } catch {
      if (!stopped) {
        if (++job.attempt < DELAYS.length) {
          counters.retries++;
          reschedule = DELAYS[job.attempt];
        } else {
          counters.failed++;
          control.remember('auto','系统',job.id,'failed',`未完成 · ${job.step}`);
          log.warn(`cairan incomplete step=${job.step}; retry on next connection`);
        }
      }
    } finally {
      busy--;
      if (!stopped && reschedule != null) schedule(job, reschedule);
      else jobs.delete(job.id);
      pump();
    }
  }
  function pump() {
    while (!stopped && busy < MAX_RUNNING && queue.length) {
      busy++;
      void run(queue.shift());
    }
  }
  stop = () => {
    control.close();
    stopped = true;
    for (const job of jobs.values()) if (job.timer) clearTimeout(job.timer);
    jobs.clear();
    queue.length = 0;
    log.info(`cairan stopped ${JSON.stringify(counters)}`);
  };
  api.on('onPlayerConnect', event => {
    if (stopped) return;
    if(!control.state.enabled)return;
    const id = event.getUuid();
    if(!valid(id))return;
    if (typeof id !== 'string' || !id.trim() || id.length > 128 || jobs.has(id) ||
        (cohort.size && !cohort.has(id))) return;
    if (jobs.size >= MAX_USERS) {
      counters.dropped++;
      if (now() - lastOverflow >= 60) { lastOverflow = now(); log.warn('cairan queue full; deferred to reconnect'); }
      return;
    }
    const job = {id, attempt: 0, final: false,revision:control.state.revision};
    jobs.set(id, job);
    schedule(job, DELAYS[0]);
  });
  log.info(`cairan ready mode=${cfg.mode} since=${cfg.since} revision=${cfg.revision} entries=${plans[Number(control.state.constellation)].length} cohort=${cohort.size}`);
}
function dispose() { const previous = stop; stop = undefined; previous?.(); }
module.exports = {name: 'new-player-cairan', version: VERSION, init, dispose};
