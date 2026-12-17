'use strict';

const fs = require('node:fs');
// Shared source embedded at build time in each plugin. The admin API is local only.
const http = require('node:http');
const socketPath = '/run/xysky-admin-state/api.sock';
function stateApi(path, data) {
  return new Promise((resolve, reject) => {
    const fail = () => reject(new Error('后台状态接口不可用'));
    const body = Buffer.from(JSON.stringify(data));
    const req = http.request({socketPath, method:'POST', path, agent:false,
      headers:{'content-type':'application/json','content-length':body.length}}, res => {
      const bytes = []; let n = 0;
      res.on('error', fail);
      res.on('aborted', fail);
      res.on('data', buf => { if ((n+=buf.length)>131072) res.destroy(); else bytes.push(buf); });
      res.on('end', () => {
        try { if (res.statusCode!==200) return fail(); resolve(JSON.parse(Buffer.concat(bytes).toString())); }
        catch { fail(); }
      });
    });
    const timeout = setTimeout(() => req.destroy(new Error('deadline')), 3500);
    timeout.unref?.();
    req.on('close', () => clearTimeout(timeout));
    req.on('error', fail);
    req.end(body);
  });
}
function stateQueue(log) {
  let busy = false, lastWarning = -Infinity, lost = 0;
  const pending = [];
  function drop() {
    lost++;
    if (Date.now()-lastWarning > 30000) {
      lastWarning=Date.now(); log.warn(`admin state delivery failure; dropped=${lost}`);
    }
  }
  async function flush() {
    busy = true;
    try {
      while (pending.length) {
        const [path,data] = pending.shift();
        try { await stateApi(path, data); } catch { drop(); }
      }
    } finally { busy=false; }
  }
  return (path,data) => {
    if (pending.length>=512) return drop();
    pending.push([path,data]);
    if (!busy) void flush();
  };
}
const RULES_FILE = process.env.BEHAVIOR_RULES_FILE || '/opt/xysky/data/server/behavior_rules.json';
const DEFAULT_RULES = {
  chatBurst: { window: 60, count: 20, weight: 5, severity: 'P2', category: 'chat_spam' },
  chatRepeat: { window: 60, count: 5, weight: 15, severity: 'P1', category: 'chat_repeat' },
  socialBurst: { window: 600, count: 6, weight: 15, severity: 'P1', category: 'social_harass' },
  messageBurst: { window: 600, count: 20, weight: 15, severity: 'P1', category: 'message_bomb' },
  connectChurn: { window: 600, count: 8, weight: 3, severity: 'P2', category: 'connect_churn', queue: false },
  observeRoutes: [],
  thresholds: { P0: 50, P1: 25, P2: 12 },
};

function loadRules() {
  try {
    const raw = JSON.parse(fs.readFileSync(RULES_FILE, 'utf8'));
    return {
      ...DEFAULT_RULES,
      ...raw,
      thresholds: { ...DEFAULT_RULES.thresholds, ...(raw.thresholds || {}) },
    };
  } catch (error) {
    return DEFAULT_RULES;
  }
}

module.exports = {
  name: 'behavior-watch',
  version: '1.1.0',

  init(api) {
    const enqueue=stateQueue(api.logger);
    api.logger.info('behavior-watch v1.1.0 ready; admin state API');
    const rules = loadRules();
    const windows = new Map();
    function windowFor(key) {
      let entry = windows.get(key);
      if (!entry) {
        entry = { times: [], texts: new Map() };
        if (windows.size >= 4096) windows.delete(windows.keys().next().value);
        windows.set(key, entry);
      }
      const nowSec=Math.floor(Date.now()/1000);
      for (const [name,list] of entry.texts) if(list.at(-1)<nowSec-rules.chatRepeat.window) entry.texts.delete(name);
      if(entry.texts.size>=128) entry.texts.delete(entry.texts.keys().next().value);
      return entry;
    }

    function trim(times, window, now) {
      const cutoff = now - window;
      while (times.length && times[0] < cutoff) times.shift();
    }

    function record(id,category,severity,weight,detail,now,queue) {
      enqueue('/event',{id,category,severity,weight,detail:String(detail).slice(0,300),now,queue,thresholds:rules.thresholds});
    }
    api.on('onPlayerChat', async event => {
      const playerId = String(event.userId || '').slice(0, 128);
      const text = String(event.getMessage() || '').trim();
      if (!playerId || !text) return;
      const now = Math.floor(Date.now() / 1000);
      const entry = windowFor('chat:' + playerId);
      entry.times.push(now);
      trim(entry.times, Math.max(rules.chatBurst.window, rules.chatRepeat.window), now);
      if (entry.times.length >= rules.chatBurst.count) {
        record(playerId, rules.chatBurst.category, rules.chatBurst.severity, rules.chatBurst.weight,
          `${rules.chatBurst.window} 秒内 ${entry.times.length} 条消息`, now, true);
        entry.times.length = 0;
      }
      const key = text.slice(0, 120);
      const stamps = entry.texts.get(key) || [];
      stamps.push(now);
      trim(stamps, rules.chatRepeat.window, now);
      entry.texts.set(key, stamps);
      if (stamps.length >= rules.chatRepeat.count) {
        record(playerId, rules.chatRepeat.category, rules.chatRepeat.severity, rules.chatRepeat.weight,
          `重复内容 ${stamps.length} 次：${key.slice(0, 40)}`, now, true);
        entry.texts.delete(key);
      }
    }, { priority: 2 });

    api.on('onPlayerConnect', async event => {
      const playerId = String(event.getUuid() || '').slice(0, 128);
      if (!playerId) return;
      const now = Math.floor(Date.now() / 1000);
      const entry = windowFor('conn:' + playerId);
      entry.times.push(now);
      trim(entry.times, rules.connectChurn.window, now);
      if (entry.times.length >= rules.connectChurn.count) {
        record(playerId, rules.connectChurn.category, rules.connectChurn.severity, rules.connectChurn.weight,
          `${rules.connectChurn.window} 秒内 ${entry.times.length} 次连接`, now, rules.connectChurn.queue !== false);
        entry.times.length = 0;
      }
    });

    for (const route of rules.observeRoutes || []) {
      const category = route.includes('set_friend') ? rules.socialBurst.category : rules.messageBurst.category;
      const rule = route.includes('set_friend') ? rules.socialBurst : rules.messageBurst;
      api.route(route, async (req, res, next) => {
        try {
          const playerId = String(req.ctx?.userId || '').trim().slice(0,128);
          if (playerId) {
            const now = Math.floor(Date.now() / 1000);
            const entry = windowFor(route + ':' + playerId);
            entry.times.push(now);
            trim(entry.times, rule.window, now);
            if (entry.times.length >= rule.count) {
              record(playerId, category, rule.severity, rule.weight,
                `${rule.window} 秒内 ${entry.times.length} 次 ${route.split(' ').pop()}`, now, true);
              entry.times.length = 0;
            }
          }
        } catch (error) {
          api.logger.warn('behavior-watch observe failed: ' + error.message);
        }
        return next ? next() : undefined;
      });
    }

  },
};
