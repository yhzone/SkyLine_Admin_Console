'use strict';

// 禁言拦截插件：读取 /opt/xysky/data/server/chat_mute.json。
// - 全服禁言（global.enabled=true）：拦截所有玩家发言，只向本人回发“发送失败，管理员已开启全服禁言”。
// - 单人禁言（mutes[userId]）：拦截该玩家发言，只向本人回发“禁言提示 + 解禁时间”。
// 回复方式与 /指令 一致：仅发送给本人、不写入聊天记录。
const fs = require('fs');

const STATE_FILE = '/opt/xysky/data/server/chat_mute.json';
let cache = { mtimeMs: -1, state: { mutes: {}, global: null } };

function normalize(parsed) {
  const state = { mutes: {}, global: null };
  if (parsed && typeof parsed === 'object') {
    if (parsed.mutes && typeof parsed.mutes === 'object') state.mutes = parsed.mutes;
    if (parsed.global && typeof parsed.global === 'object') state.global = parsed.global;
  }
  return state;
}

function readState() {
  try {
    const stat = fs.statSync(STATE_FILE);
    if (stat.mtimeMs === cache.mtimeMs) return cache.state;
    const parsed = JSON.parse(fs.readFileSync(STATE_FILE, 'utf8'));
    cache = { mtimeMs: stat.mtimeMs, state: normalize(parsed) };
    return cache.state;
  } catch (error) {
    if (error.code !== 'ENOENT') {
      // 文件损坏时保守处理：视为无禁言，避免因状态文件异常阻塞全服聊天
      cache = { mtimeMs: Date.now(), state: { mutes: {}, global: null } };
    }
    return { mutes: {}, global: null };
  }
}

function pad(n) {
  return n < 10 ? '0' + n : '' + n;
}

function formatTime(tsSeconds) {
  // 统一按北京时间展示
  const date = new Date((tsSeconds + 8 * 3600) * 1000);
  return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())} ` +
    `${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}`;
}

function reply(api, event, text) {
  const userId = event.userId;
  api.ws.sendChat(userId, {
    msg: text,
    lvl: String(event.getLevelId() || 'Unknown'),
    ch: event.getChannel() || 'general',
    toUserId: userId,
    recordable: false
  });
}

function muteNotice(entry) {
  const until = Number(entry && entry.until);
  if (!Number.isFinite(until) || until <= 0) {
    return '🔇 你已被管理员禁言，当前无法发言。';
  }
  const reason = entry.reason ? `\n原因：${entry.reason}` : '';
  return `🔇 你已被管理员禁言，解禁时间：${formatTime(until)}（北京时间）${reason}`;
}

const GLOBAL_NOTICE = '发送失败，管理员已开启全服禁言';

module.exports = {
  name: 'chat-mute',
  version: '1.1.0',
  init(api) {
    api.logger.info('chat-mute enable');
    api.on('onPlayerChat', async (event) => {
      const userId = event.userId;
      if (!userId) return;
      const state = readState();
      if (state.global && state.global.enabled) {
        try {
          reply(api, event, GLOBAL_NOTICE);
        } catch (error) {
          api.logger.warn(`chat-mute global reply failed user=${userId} error=${error.message}`);
        }
        api.logger.info(`chat-mute global intercepted user=${userId}`);
        return event.cancel({ result: 'success' });
      }
      const entry = state.mutes[userId];
      if (!entry) return;
      const until = Number(entry.until);
      const now = Math.floor(Date.now() / 1000);
      if (Number.isFinite(until) && until > 0 && until <= now) {
        // 已过期：放行
        return;
      }
      const text = muteNotice(entry);
      try {
        reply(api, event, text);
      } catch (error) {
        api.logger.warn(`chat-mute reply failed user=${userId} error=${error.message}`);
      }
      api.logger.info(`chat-mute intercepted user=${userId} until=${entry.until || 0}`);
      return event.cancel({ result: 'success' });
    }, { priority: -20 });
  },
  dispose() {
    cache = { mtimeMs: -1, state: { mutes: {}, global: null } };
  }
};
