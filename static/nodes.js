'use strict';

var page = document.querySelector('.nodes-page');
var connection = document.querySelector('#nodes-connection');
var connectionDot = document.querySelector('#nodes-connection-dot');
var sampledAt = document.querySelector('#nodes-sampled-at');
var csrfInput = document.querySelector('#nodes-csrf');
var state = { data: null, refreshing: false, merging: false, allocating: false, nodesExpanded: false, roomsExpanded: false };

function setText(id, value) {
  var element = document.getElementById(id);
  if (element) element.textContent = value;
}

function element(tag, className, text) {
  var node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function finite(value) {
  return typeof value === 'number' && isFinite(value);
}

function shortId(value) {
  var text = value || '';
  return text.length > 12 ? text.slice(0, 8) + '…' : text || '—';
}

function nodeLabel(value) {
  var text = String(value || '');
  if (!text) return '未知节点';
  var colon = text.lastIndexOf(':');
  if (colon > 0) return text.slice(colon + 1);
  return shortId(text);
}

function fmtTime(value) {
  if (!finite(value)) return '—';
  var date = new Date(value);
  if (isNaN(date.getTime())) return '—';
  return date.toLocaleString('zh-CN', { hour12: false });
}

function fmtPosition(position) {
  if (!Array.isArray(position) || position.length < 3) return '—';
  return position.slice(0, 3).map(function (value) {
    return finite(value) ? value.toFixed(1) : '—';
  }).join(' / ');
}

function statusBadge(active, label) {
  var badge = element('span', 'status ' + (active === true ? 'status--positive' : active === false ? 'status--negative' : 'status--unknown'));
  var dot = element('span', 'status__dot');
  dot.setAttribute('aria-hidden', 'true');
  badge.appendChild(dot);
  badge.appendChild(document.createTextNode(label));
  return badge;
}

function replaceRows(id, rows, columns, emptyText) {
  var body = document.getElementById(id);
  if (!body) return;
  while (body.firstChild) body.removeChild(body.firstChild);
  if (!rows.length) {
    var emptyRow = element('tr');
    var emptyCell = element('td', 'monitor-empty', emptyText);
    emptyCell.colSpan = columns;
    emptyRow.appendChild(emptyCell);
    body.appendChild(emptyRow);
    return;
  }
  rows.forEach(function (cells) {
    var row = element('tr');
    cells.forEach(function (cellValue) {
      var cell = element('td');
      if (cellValue && typeof cellValue === 'object' && cellValue.nodeType) cell.appendChild(cellValue);
      else cell.textContent = cellValue == null ? '—' : cellValue;
      row.appendChild(cell);
    });
    body.appendChild(row);
  });
}

function nodeRows(nodes) {
  var sorted = nodes.slice().sort(function (a, b) {
    return (b.player_count || 0) - (a.player_count || 0) ||
      String(a.node_label || a.node_id || '').localeCompare(String(b.node_label || b.node_id || ''));
  });
  var visible = state.nodesExpanded ? sorted : sorted.slice(0, 5);
  return visible.map(function (node) {
    var identity = element('div');
    var label = node.node_label || node.node_id || '未知节点';
    var id = element('strong', 'node-id', nodeLabel(label));
    id.title = label;
    identity.appendChild(id);
    var stateLabel = node.connected ? (node.draining ? '排空中' : '在线') : '离线';
    var capacity = (node.rooms || []).reduce(function (total, room) {
      return total + (finite(room.capacity) ? room.capacity : 0);
    }, 0);
    return [
      identity,
      statusBadge(node.connected && !node.draining, stateLabel),
      String(node.player_count || 0) + ' / ' + String(capacity || '—'),
      finite(node.load) ? String(Math.round(node.load * 10) / 10) : '—',
      fmtTime(node.last_seen_at),
    ];
  });
}

function playerTable(room) {
  var wrap = element('div', 'node-room__players');
  var table = element('table', 'monitor-table');
  var head = element('thead');
  var headRow = element('tr');
  ['玩家', '关卡', '状态', '主机', '会话', '位置', '更新'].forEach(function (label) {
    var th = element('th', null, label);
    th.scope = 'col';
    headRow.appendChild(th);
  });
  head.appendChild(headRow);
  table.appendChild(head);
  var body = element('tbody');
  (room.players || []).forEach(function (player) {
    var row = element('tr');
    var id = element('span', 'player-id', player.player_id || '—');
    id.title = player.player_id || '';
    row.appendChild(element('td')).appendChild(id);
    row.appendChild(element('td', null, player.level_id == null ? '—' : String(player.level_id)));
    row.appendChild(element('td', null, player.status || '—'));
    row.appendChild(element('td', null, player.is_host ? '是' : '否'));
    row.appendChild(element('td', 'player-id', shortId(player.session_id)));
    row.appendChild(element('td', null, fmtPosition(player.position)));
    row.appendChild(element('td', null, fmtTime(player.updated_at)));
    body.appendChild(row);
  });
  table.appendChild(body);
  wrap.appendChild(table);
  return wrap;
}

function renderRooms(nodes) {
  var list = document.getElementById('nodes-room-list');
  if (!list) return 0;
  while (list.firstChild) list.removeChild(list.firstChild);
  var entries = [];
  nodes.forEach(function (node) {
    (node.rooms || []).forEach(function (room) {
      entries.push({ node: node, room: room });
    });
  });
  entries.sort(function (a, b) {
    return (b.room.player_count || 0) - (a.room.player_count || 0) ||
      String(a.room.room_id || '').localeCompare(String(b.room.room_id || ''));
  });
  var visible = state.roomsExpanded ? entries : entries.slice(0, 5);
  visible.forEach(function (entry) {
    var node = entry.node;
    var room = entry.room;
    var card = element('article', 'node-room');
    var head = element('div', 'node-room__head');
    var identity = element('div', 'node-room__identity');
    var roomId = element('strong', null, room.room_id || '—');
    roomId.title = room.room_id || '';
    identity.appendChild(roomId);
    identity.appendChild(element('span', 'node-meta', '节点 ' + nodeLabel(node.node_label || node.node_id)));
    head.appendChild(identity);
    var meta = element('div', 'node-room__meta');
    meta.appendChild(element('span', null, (room.udp_host || '—') + ' : ' + (room.udp_port == null ? '—' : room.udp_port)));
    meta.appendChild(element('span', null, '玩家 ' + String(room.player_count || 0) + ' / ' + String(room.capacity == null ? '—' : room.capacity)));
    if (room.draining) meta.appendChild(statusBadge(false, '排空中'));
    head.appendChild(meta);
    card.appendChild(head);
    if ((room.players || []).length) card.appendChild(playerTable(room));
    else card.appendChild(element('div', 'node-room__empty', '当前没有可见玩家'));
    list.appendChild(card);
  });
  if (!entries.length) list.appendChild(element('p', 'monitor-empty', '暂无房间数据'));
  return entries.length;
}

function updateExpandButtons(nodeCount, roomCount) {
  var nodeButton = document.getElementById('nodes-expand');
  if (nodeButton) {
    nodeButton.hidden = nodeCount <= 5;
    nodeButton.textContent = state.nodesExpanded ? '收起（仅显示前 5 个节点）' : '展开全部（' + nodeCount + ' 个节点）';
  }
  var roomButton = document.getElementById('rooms-expand');
  if (roomButton) {
    roomButton.hidden = roomCount <= 5;
    roomButton.textContent = state.roomsExpanded ? '收起（仅显示前 5 个房间）' : '展开全部（' + roomCount + ' 个房间）';
  }
}

function setOptions(select, options, placeholder, selected) {
  if (!select) return;
  while (select.firstChild) select.removeChild(select.firstChild);
  var empty = element('option', null, placeholder);
  empty.value = '';
  select.appendChild(empty);
  var found = false;
  options.forEach(function (option) {
    var item = element('option', null, option.label);
    item.value = option.value;
    if (option.value === selected) found = true;
    select.appendChild(item);
  });
  select.value = found ? selected : '';
  select.disabled = options.length === 0;
}

function refreshMergeSelectors(data) {
  var source = document.getElementById('merge-source');
  var target = document.getElementById('merge-target');
  if (!source || !target) return;
  var previousSource = source.value;
  var previousTarget = target.value;
  var rooms = [];
  (data.nodes || []).forEach(function (node) {
    (node.rooms || []).forEach(function (room) {
      rooms.push({ node: node, room: room });
    });
  });
  var sourceOptions = rooms.filter(function (entry) {
    return (entry.room.player_count || 0) > 0;
  }).map(function (entry) {
    return { value: entry.room.room_id,
      label: entry.room.room_id + ' · ' + (entry.room.udp_host || '—') + ':' + (entry.room.udp_port == null ? '—' : entry.room.udp_port) +
        ' · ' + entry.room.player_count + '/' + (entry.room.capacity == null ? '—' : entry.room.capacity) };
  });
  setOptions(source, sourceOptions, sourceOptions.length ? '选择有玩家的源房间' : '没有可合并的房间', previousSource);
  var selectedSource = source.value;
  var targetOptions = rooms.filter(function (entry) {
    if (entry.room.room_id === selectedSource) return false;
    return entry.room.capacity == null || (entry.room.player_count || 0) < entry.room.capacity;
  }).map(function (entry) {
    return { value: entry.room.room_id,
      label: entry.room.room_id + ' · ' + (entry.room.udp_host || '—') + ':' + (entry.room.udp_port == null ? '—' : entry.room.udp_port) +
        ' · ' + (entry.room.player_count || 0) + '/' + (entry.room.capacity == null ? '—' : entry.room.capacity) };
  });
  setOptions(target, targetOptions, targetOptions.length ? '选择目标房间' : '没有可用目标房间', previousTarget);
  updateMergeButton();
}

function updateMergeButton() {
  var source = document.getElementById('merge-source');
  var target = document.getElementById('merge-target');
  var button = document.getElementById('merge-button');
  if (!button) return;
  button.disabled = state.merging || !source || !target || !source.value || !target.value || source.value === target.value;
}

function allocationModeLabel(mode) {
  if (mode === 'main') return '只分配主服务器 UDP 房间';
  if (mode === 'sub') return '只分配到子服务器 UDP 房间';
  return '默认自动分配';
}

function renderAllocation(allocation) {
  var status = document.getElementById('allocation-status');
  var summary = document.getElementById('allocation-summary');
  var buttons = document.querySelectorAll('.allocation-mode');
  var data = allocation || {};
  var available = data.available === true;
  var mode = data.mode === 'main' || data.mode === 'sub' ? data.mode : 'auto';
  var counts = data.counts || {};
  var mainHost = data.main_host || '47.109.156.100';
  var subHost = data.sub_host || '211.101.233.77';
  setText('allocation-main-host', mainHost);
  setText('allocation-sub-host', subHost);
  var mainCount = counts[mainHost] || { rooms: 0, players: 0 };
  var subCount = counts[subHost] || { rooms: 0, players: 0 };
  if (summary) {
    while (summary.firstChild) summary.removeChild(summary.firstChild);
    if (!available) {
      summary.appendChild(element('span', 'allocation-summary__item is-error', '分配策略不可用'));
    } else {
      summary.appendChild(element('span', 'allocation-summary__item', '当前模式：' + allocationModeLabel(mode)));
      summary.appendChild(element('span', 'allocation-summary__item', '主服务器 ' + (mainCount.rooms || 0) + ' 房 / ' + (mainCount.players || 0) + ' 人'));
      summary.appendChild(element('span', 'allocation-summary__item', '子服务器 ' + (subCount.rooms || 0) + ' 房 / ' + (subCount.players || 0) + ' 人'));
    }
  }
  buttons.forEach(function (button) {
    var active = button.getAttribute('data-mode') === mode;
    button.classList.toggle('is-active', active);
    button.setAttribute('aria-checked', active ? 'true' : 'false');
    button.disabled = state.allocating || !available;
  });
  if (status) {
    status.className = 'nodes-merge__status' + (available ? ' is-ok' : ' is-error');
    if (!available) status.textContent = '分配策略不可用：' + (data.error || 'QWD 未返回数据');
    else if (!state.allocating) status.textContent = '当前生效：' + allocationModeLabel(mode) + '。切换为仅主/子服务器时，QWD 会把其他服务器上的在线玩家迁移到目标服务器房间。';
  }
}

function postAllocation(mode) {
  if (state.allocating || !allocationEndpoint) return;
  var label = allocationModeLabel(mode);
  var message = mode === 'auto'
    ? '确认恢复默认自动分配？'
    : '确认切换为「' + label + '」？QWD 会立即把其他服务器上的在线玩家迁移到目标服务器房间，期间可能短暂断线重连。';
  if (!window.confirm(message)) return;
  state.allocating = true;
  renderAllocation((state.data || {}).allocation);
  var status = document.getElementById('allocation-status');
  if (status) {
    status.className = 'nodes-merge__status';
    status.textContent = '正在切换为「' + label + '」…';
  }
  var body = new URLSearchParams();
  body.append('csrf_token', csrfInput ? csrfInput.value : '');
  body.append('mode', mode);
  var request = new XMLHttpRequest();
  request.open('POST', allocationEndpoint, true);
  request.withCredentials = true;
  request.setRequestHeader('Content-Type', 'application/x-www-form-urlencoded;charset=UTF-8');
  request.setRequestHeader('Accept', 'application/json');
  request.timeout = 45000;
  request.onreadystatechange = function () {
    if (request.readyState !== 4) return;
    state.allocating = false;
    var result = null;
    try { result = JSON.parse(request.responseText); } catch (error) {}
    if (request.status >= 200 && request.status < 300 && result && result.ok) {
      var reassigned = result.reassigned;
      var extra = '';
      if (reassigned) {
        extra = '，迁移 ' + (reassigned.moved || 0) + '/' + (reassigned.total || 0) + ' 名玩家';
        if (reassigned.failed) extra += '，失败 ' + reassigned.failed + ' 人';
      }
      if (status) {
        status.className = 'nodes-merge__status is-ok';
        status.textContent = '已切换为「' + label + '」' + extra + '。';
      }
      window.setTimeout(refresh, 800);
      return;
    }
    if (status) {
      status.className = 'nodes-merge__status is-error';
      status.textContent = '切换失败：' + ((result && result.error) || ('HTTP ' + request.status));
    }
    renderAllocation((state.data || {}).allocation);
  };
  request.onerror = function () {
    state.allocating = false;
    if (status) {
      status.className = 'nodes-merge__status is-error';
      status.textContent = '切换失败：网络请求失败。';
    }
    renderAllocation((state.data || {}).allocation);
  };
  request.ontimeout = function () {
    state.allocating = false;
    if (status) {
      status.className = 'nodes-merge__status is-error';
      status.textContent = '切换请求超时，请刷新后确认当前分配策略。';
    }
    renderAllocation((state.data || {}).allocation);
  };
  request.send(body.toString());
}

function render(data) {
  state.data = data;
  var summary = data.summary || {};
  setText('nodes-total', summary.nodes == null ? '—' : String(summary.nodes));
  setText('nodes-healthy', summary.healthy == null ? '—' : String(summary.healthy));
  setText('nodes-rooms', summary.rooms == null ? '—' : String(summary.rooms));
  setText('nodes-players', summary.players == null ? '—' : String(summary.players));
  setText('nodes-capacity', (summary.players == null ? '—' : String(summary.players)) + ' / ' +
    (summary.capacity ? String(summary.capacity) : '—'));
  if (!data.available) {
    replaceRows('nodes-table', [], 5, data.error || 'QWD 不可用');
    var list = document.getElementById('nodes-room-list');
    if (list) {
      while (list.firstChild) list.removeChild(list.firstChild);
      list.appendChild(element('p', 'monitor-empty', data.error || 'QWD 不可用'));
    }
    var nodeExpand = document.getElementById('nodes-expand');
    var roomExpand = document.getElementById('rooms-expand');
    if (nodeExpand) nodeExpand.hidden = true;
    if (roomExpand) roomExpand.hidden = true;
    renderRecommendations(data);
    var button = document.getElementById('merge-button');
    if (button) button.disabled = true;
    renderAllocation({ available: false, error: data.error || 'QWD 不可用' });
    connection.textContent = '节点不可用：' + (data.error || '未知错误');
    connectionDot.classList.remove('is-connected');
    return;
  }
  renderAllocation(data.allocation);
  replaceRows('nodes-table', nodeRows(data.nodes || []), 5, '没有节点数据');
  var roomCount = renderRooms(data.nodes || []);
  updateExpandButtons((data.nodes || []).length, roomCount);
  renderRecommendations(data);
  refreshMergeSelectors(data);
  var sampled = data.sampled_at ? new Date(data.sampled_at * 1000).toTimeString().slice(0, 8) : '—';
  sampledAt.textContent = '采样 ' + sampled;
  connection.textContent = '实时更新中';
  connectionDot.classList.add('is-connected');
}

function refresh() {
  if (state.refreshing || !page) return;
  state.refreshing = true;
  var request = new XMLHttpRequest();
  request.open('GET', page.getAttribute('data-nodes-endpoint') + '?_ts=' + Date.now(), true);
  request.withCredentials = true;
  request.setRequestHeader('Accept', 'application/json');
  request.timeout = 5000;
  request.onreadystatechange = function () {
    if (request.readyState !== 4) return;
    try {
      if (request.status < 200 || request.status >= 300) throw new Error('HTTP ' + request.status);
      render(JSON.parse(request.responseText));
    } catch (error) {
      connection.textContent = '数据连接异常：' + (error && error.message ? error.message : '响应解析失败');
      connectionDot.classList.remove('is-connected');
    }
    state.refreshing = false;
  };
  request.onerror = function () {
    connection.textContent = '数据连接异常：网络请求失败';
    connectionDot.classList.remove('is-connected');
    state.refreshing = false;
  };
  request.ontimeout = function () {
    connection.textContent = '数据连接异常：请求超时';
    connectionDot.classList.remove('is-connected');
    state.refreshing = false;
  };
  try {
    request.send(null);
  } catch (error) {
    connection.textContent = '数据连接异常：' + (error && error.message ? error.message : '请求无法发送');
    connectionDot.classList.remove('is-connected');
    state.refreshing = false;
  }
}

function sourceRoom() {
  var value = document.getElementById('merge-source');
  if (!value || !state.data) return null;
  var found = null;
  (state.data.nodes || []).forEach(function (node) {
    (node.rooms || []).forEach(function (room) {
      if (room.room_id === value.value) found = room;
    });
  });
  return found;
}

function targetRoom() {
  var value = document.getElementById('merge-target');
  if (!value || !state.data) return null;
  var found = null;
  (state.data.nodes || []).forEach(function (node) {
    (node.rooms || []).forEach(function (room) {
      if (room.room_id === value.value) found = room;
    });
  });
  return found;
}

function renderRecommendations(data) {
  var list = document.getElementById('merge-recommendations');
  if (!list) return;
  while (list.firstChild) list.removeChild(list.firstChild);
  if (!data || !data.available) {
    list.appendChild(element('p', 'monitor-empty', data && data.error ? data.error : 'QWD 不可用，无法计算推荐'));
    return;
  }
  var recommendations = data.recommendations || [];
  if (!recommendations.length) {
    list.appendChild(element('p', 'monitor-empty', '当前没有满足条件的推荐（需要源房间人数较少、目标未满且合并后不超容量）。'));
    return;
  }
  recommendations.forEach(function (rec) {
    var card = element('article', 'recommendation');
    var route = element('div', 'recommendation__route');
    var source = element('div', 'recommendation__side');
    var sourceId = element('strong', null, rec.source_room_id || '—');
    sourceId.title = rec.source_room_id || '';
    source.appendChild(sourceId);
    source.appendChild(element('span', null, '源 · 节点 ' + nodeLabel(rec.source_node_label) + ' · ' + rec.source_player_count + ' 人'));
    route.appendChild(source);
    route.appendChild(element('span', 'recommendation__arrow', '→'));
    var target = element('div', 'recommendation__side');
    var targetId = element('strong', null, rec.target_room_id || '—');
    targetId.title = rec.target_room_id || '';
    target.appendChild(targetId);
    target.appendChild(element('span', null, '目标 · 节点 ' + nodeLabel(rec.target_node_label) + ' · ' + rec.target_player_count + '/' + rec.target_capacity));
    route.appendChild(target);
    card.appendChild(route);
    var meta = element('div', 'recommendation__meta');
    meta.appendChild(element('span', null, '合并后 ' + rec.resulting_count + '/' + rec.target_capacity));
    meta.appendChild(statusBadge(rec.same_level === true,
      rec.same_level ? '等级匹配' : rec.level_overlap ? '部分等级重叠' : '跨等级'));
    card.appendChild(meta);
    var actions = element('div', 'recommendation__actions');
    var button = element('button', 'button button--outline button--compact', '确认合并');
    button.type = 'button';
    var status = element('p', 'recommendation__status', '');
    button.addEventListener('click', function () {
      if (state.merging) return;
      postMerge(rec.source_room_id, rec.target_room_id, button, status);
    });
    actions.appendChild(button);
    actions.appendChild(status);
    card.appendChild(actions);
    list.appendChild(card);
  });
}

function postMerge(sourceId, targetId, button, status) {
  if (state.merging) return;
  state.merging = true;
  if (button) button.disabled = true;
  var statusClass = status && status.classList.contains('recommendation__status')
    ? 'recommendation__status' : 'nodes-merge__status';
  if (status) {
    status.className = statusClass;
    status.textContent = '正在执行合并…';
  }
  var body = new URLSearchParams();
  body.append('csrf_token', csrfInput ? csrfInput.value : '');
  body.append('source_room_id', sourceId);
  body.append('target_room_id', targetId);
  var request = new XMLHttpRequest();
  request.open('POST', page.getAttribute('data-merge-endpoint'), true);
  request.withCredentials = true;
  request.setRequestHeader('Content-Type', 'application/x-www-form-urlencoded;charset=UTF-8');
  request.setRequestHeader('Accept', 'application/json');
  request.timeout = 25000;
  request.onreadystatechange = function () {
    if (request.readyState !== 4) return;
    state.merging = false;
    var result = null;
    try { result = JSON.parse(request.responseText); } catch (error) {}
    if (request.status >= 200 && request.status < 300 && result && result.ok) {
      if (status) {
        status.className = statusClass + ' is-ok';
        status.textContent = '已提交合并：' + (result.moved || 0) + ' 名玩家从 ' + sourceId + ' 迁移到 ' + targetId + '。';
      }
      window.setTimeout(refresh, 1000);
      return;
    }
    if (button) button.disabled = false;
    if (status) {
      status.className = statusClass + ' is-error';
      status.textContent = '合并失败：' + ((result && result.error) || ('HTTP ' + request.status));
    }
  };
  request.onerror = function () {
    state.merging = false;
    if (button) button.disabled = false;
    if (status) {
      status.className = statusClass + ' is-error';
      status.textContent = '合并失败：网络请求失败。';
    }
  };
  request.ontimeout = function () {
    state.merging = false;
    if (button) button.disabled = false;
    if (status) {
      status.className = statusClass + ' is-error';
      status.textContent = '合并请求超时，请刷新后确认房间状态。';
    }
  };
  request.send(body.toString());
}

function merge() {
  if (state.merging) return;
  var source = document.getElementById('merge-source');
  var target = document.getElementById('merge-target');
  var status = document.getElementById('merge-status');
  var button = document.getElementById('merge-button');
  var sourceData = sourceRoom();
  var targetData = targetRoom();
  if (!source || !target || !source.value || !target.value || !sourceData || !targetData) {
    if (status) status.textContent = '请选择源房间和目标房间。';
    return;
  }
  var count = sourceData.player_count || 0;
  if (!window.confirm('确认把源房间 ' + source.value + ' 的 ' + count + ' 名玩家强制合并到 ' + target.value + '？')) return;
  postMerge(source.value, target.value, button, status);
}
if (page) {
  var allocationEndpoint = page.getAttribute('data-allocation-endpoint');
  var allocationButtons = document.querySelectorAll('.allocation-mode');
  var sourceSelect = document.getElementById('merge-source');
  var targetSelect = document.getElementById('merge-target');
  var mergeButton = document.getElementById('merge-button');
  var nodesExpand = document.getElementById('nodes-expand');
  var roomsExpand = document.getElementById('rooms-expand');
  allocationButtons.forEach(function (button) {
    button.addEventListener('click', function () { postAllocation(button.getAttribute('data-mode')); });
  });
  if (sourceSelect) sourceSelect.addEventListener('change', function () { refreshMergeSelectors(state.data || {}); });
  if (targetSelect) targetSelect.addEventListener('change', updateMergeButton);
  if (mergeButton) mergeButton.addEventListener('click', merge);
  if (nodesExpand) nodesExpand.addEventListener('click', function () {
    state.nodesExpanded = !state.nodesExpanded;
    if (state.data) render(state.data);
  });
  if (roomsExpand) roomsExpand.addEventListener('click', function () {
    state.roomsExpanded = !state.roomsExpanded;
    if (state.data) render(state.data);
  });
  refresh();
  window.setInterval(refresh, 10000);
}
