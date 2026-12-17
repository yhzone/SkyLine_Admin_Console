'use strict';
// Private local control plane. No public game routes or database access.
const http = require('node:http');
const fs = require('node:fs');
const crypto = require('node:crypto');
const RUN = '/run/skyline-online-notice';
const TAG = '【管理员】';
const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;
const now = () => Math.floor(Date.now()/1000);
const reject = text => { throw new Error(text); };
function createControl(api) {
  const levels = new Map(), drafts = new Map(), history = [];
  let stopped = false, busy = false, last = -Infinity;
  function online() {
    const ids = api.ws.getOnlineUserIds();
    if(!Array.isArray(ids)) reject('无法核对在线人数');
    return [...new Set(ids.filter(v=>typeof v==='string' && v.length && v.length<=128))];
  }
  function recipients(target) {
    const all=online();
    return target ? all.filter(id=>id===target) : all;
  }
  // Notice delivery needs the level, never the incoming chat text or private channel.
  api.on('onPlayerChat',event=>{
    if(stopped || !event.userId) return;
    const level=String(event.getLevelId?.()||'Unknown');
    if(level.length>100)return;
    if(levels.size>=2048)levels.delete(levels.keys().next().value);
    levels.set(event.userId,{level,at:now()});
  },{priority:-10});
  api.on('onPlayerDisconnect',event=>{levels.delete(event.getUuid());});
  function prune() {
    const t=now();
    for(const [id,v] of levels)if(t-v.at>300)levels.delete(id);
    for(const [actor,v] of drafts)if(t>=v.expires)drafts.delete(actor);
  }
  function info(actor) {
    return {online:online().length,busy,draft:drafts.get(actor)||null,history:history.slice(0,10)};
  }
  async function handle(b) {
    if(stopped || !b || typeof b.actor!=='string'||!b.actor.trim()||b.actor.length>128)reject('无效的管理请求');
    prune();
    const actor=b.actor;
    if(b.action==='status')return info(actor);
    if(b.action==='preview') {
      if(!['all','test'].includes(b.scope))reject('请选择发送范围');
      const target=b.scope==='test'?String(b.target||'').trim().toLowerCase():'';
      if(b.scope==='test'&&!uuid.test(target))reject('请填写在线测试玩家的完整 UUID');
      const text=typeof b.text==='string'?b.text.trim().normalize('NFC'):'';
      if(!text||Array.from(text).length>160||/[\u0000-\u001f\u007f-\u009f\u2028-\u202e\u2066-\u2069<>]/u.test(text))reject('请输入 1 至 160 字的单行纯文本，不含尖括号或控制字符');
      const count=recipients(target).length;
      if(!count)reject(target?'该玩家不在线，请确认后再试':'当前没有在线玩家');
      if(!drafts.has(actor)&&drafts.size>=32)reject('同时预览过多，请稍后再试');
      drafts.set(actor,{token:crypto.randomUUID(),scope:b.scope,target,msg:TAG+text,count,expires:now()+120});
      return info(actor);
    }
    const d=drafts.get(actor);
    if(!d||d.token!==b.token)reject('预览已过期、被替换或已提交，请先查看发送记录。');
    if(b.action==='cancel'){drafts.delete(actor);return info(actor);}
    if(b.action!=='send'||b.confirm!==(d.scope==='all'?'确认群发':'确认试发'))reject('确认文字不匹配');
    if(busy||Date.now()-last<5000)reject('正在发送或处于 5 秒冷却期，请稍后再试');
    const ids=recipients(d.target);
    if(!ids.length)reject('收件人已离线，未发送');
    // Consume before the first async operation: double-clicks cannot send a second copy.
    drafts.delete(actor);busy=true;last=Date.now();
    const result={id:d.token.slice(0,8),at:now(),actor,scope:d.scope,total:ids.length,sent:0,offline:0,failed:0,
      digest:crypto.createHash('sha256').update(d.msg).digest('hex').slice(0,12)};
    try {
      for(let i=0;i<ids.length;i++) {
        if(stopped){result.failed+=ids.length-i;break;}
        const id=ids[i];
        try {
          if(!api.ws.isUserOnline(id)){result.offline++;continue;}
          const lvl=levels.get(id)?.level||'Unknown';
          // Same private self-echo as chat-commands.reply. Never omit toUserId.
          const sent=await api.ws.sendChat(id,{msg:d.msg,lvl,ch:'general',toUserId:id,recordable:false});
          if(sent===true)result.sent++;else result.failed++;
        } catch {result.failed++;}
        if(i%24===23)await new Promise(resolve=>setImmediate(resolve));
      }
    } finally {
      busy=false;history.unshift(result);history.length=Math.min(10,history.length);
      api.logger.info(`online-notice receipt ${JSON.stringify(result)}`);
    }
    return {receipt:result};
  }
  return {handle,prune,close(){stopped=true;drafts.clear();levels.clear();}};
}
let dispose;
module.exports={name:'online-notice',version:'1.0.0',createControl,init(api){
  dispose?.();
  for(const name of ['getOnlineUserIds','isUserOnline','sendChat'])if(typeof api.ws?.[name]!=='function')throw Error('missing ws API');
  fs.mkdirSync(RUN,{mode:0o700,recursive:true});const st=fs.lstatSync(RUN);
  if(!st.isDirectory()||st.uid!==process.getuid()||(st.mode&0o077)||fs.realpathSync(RUN)!==RUN)throw Error('private runtime directory required');
  const control=createControl(api),interval=setInterval(control.prune,30000);interval.unref();
  const server=http.createServer((req,res)=>{
    const send=(code,obj)=>{res.writeHead(code,{'content-type':'application/json','connection':'close'});res.end(JSON.stringify(obj));};
    if(req.method!=='POST'||req.url!=='/control'||!(Number(req.headers['content-length'])<=4096))return send(400,{});
    let text='';req.setEncoding('utf8');req.on('data',buf=>text+=buf);req.on('error',()=>{});
    req.on('end',async()=>{let body;try{body=JSON.parse(text);}catch{return send(400,{});}
      try{send(200,await control.handle(body));}catch(e){send(409,{error:e.message});}
    });
  });
  const path=RUN+'/'+crypto.randomUUID()+'.sock';let closed=false;
  server.maxConnections=12;server.setTimeout(6000,s=>s.destroy());server.on('error',()=>api.logger.warn('online-notice socket unavailable'));
  server.listen(path,()=>{if(closed)return;fs.chmodSync(path,0o600);const tmp=path+'.tmp';fs.writeFileSync(tmp,path,{flag:'wx',mode:0o600});fs.renameSync(tmp,RUN+'/endpoint');api.logger.info('online-notice ready v1.0.0');});
  dispose=()=>{closed=true;control.close();clearInterval(interval);server.close();};
},dispose(){dispose?.();dispose=null;}};
