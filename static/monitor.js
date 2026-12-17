'use strict';

var page = document.querySelector('.monitor-page');
var connection = document.querySelector('#monitor-connection');
var connectionDot = document.querySelector('#monitor-connection-dot');
var sampledAt = document.querySelector('#monitor-sampled-at');
var refreshing = false;
var snapshotRendered = false;

function initialSnapshot() {
  var element = document.getElementById('monitor-snapshot-data');
  if (!element) return null;
  try { return JSON.parse(element.getAttribute('data-snapshot') || 'null'); } catch (error) { return null; }
}

function restoreScrollPosition() {
  try {
    var saved = sessionStorage.getItem('monitor-scroll-y');
    if (saved !== null) {
      sessionStorage.removeItem('monitor-scroll-y');
      window.setTimeout(function () { window.scrollTo(0, Number(saved) || 0); }, 0);
    }
  } catch (error) {}
}

function reloadPreservingScroll() {
  try { sessionStorage.setItem('monitor-scroll-y', String(window.pageYOffset || 0)); } catch (error) {}
  window.location.reload();
}

function setText(id, value) {
  var element = document.getElementById(id);
  if (element) element.textContent = value;
}

function finite(value) {
  return typeof value === 'number' && isFinite(value);
}

function number(value, suffix) {
  if (!finite(value)) return '不可用';
  return String(Math.round(value * 10) / 10) + (suffix || '');
}

function bytes(value) {
  if (!finite(value)) return '不可用';
  if (value < 1024) return value + ' B';
  var units = ['KB', 'MB', 'GB', 'TB'];
  var size = value;
  var index = -1;
  do {
    size /= 1024;
    index += 1;
  } while (size >= 1024 && index < units.length - 1);
  return (Math.round(size * 10) / 10).toFixed(1) + ' ' + units[index];
}

function rate(value) {
  return finite(value) ? bytes(value) + '/s' : '采样中';
}

function duration(value) {
  if (!finite(value)) return '不可用';
  var seconds = Math.floor(value);
  var days = Math.floor(seconds / 86400);
  seconds %= 86400;
  var hours = Math.floor(seconds / 3600);
  seconds %= 3600;
  var minutes = Math.floor(seconds / 60);
  seconds %= 60;
  var parts = [];
  if (days) parts.push(days + ' 天');
  if (hours) parts.push(hours + ' 小时');
  if (minutes) parts.push(minutes + ' 分');
  parts.push(seconds + ' 秒');
  return parts.join(' ');
}

function endpointLabel(host, port) {
  var wrap = document.createElement('span');
  wrap.className = 'monitor-endpoint';
  var address = document.createElement('span');
  address.className = 'monitor-endpoint__host';
  address.textContent = host || '—';
  var portLabel = document.createElement('span');
  portLabel.className = 'monitor-endpoint__port';
  portLabel.textContent = port ? 'UDP ' + port : '—';
  wrap.appendChild(address);
  wrap.appendChild(portLabel);
  return wrap;
}

function statusBadge(active, label) {
  var badge = document.createElement('span');
  badge.className = 'status ' + (active === true ? 'status--positive' : active === false ? 'status--negative' : 'status--unknown');
  var dot = document.createElement('span');
  dot.className = 'status__dot';
  dot.setAttribute('aria-hidden', 'true');
  badge.appendChild(dot);
  badge.appendChild(document.createTextNode(label));
  return badge;
}

function replaceRows(id, rows, columnCount, emptyText) {
  var body = document.getElementById(id);
  if (!body) return;
  while (body.firstChild) body.removeChild(body.firstChild);
  if (!rows.length) {
    var emptyRow = document.createElement('tr');
    var emptyCell = document.createElement('td');
    emptyCell.colSpan = columnCount;
    emptyCell.className = 'monitor-empty';
    emptyCell.textContent = emptyText;
    emptyRow.appendChild(emptyCell);
    body.appendChild(emptyRow);
    return;
  }
  rows.forEach(function (cells) {
    var row = document.createElement('tr');
    cells.forEach(function (cellValue) {
      var cell = document.createElement('td');
      if (cellValue && typeof cellValue === 'object' && cellValue.nodeType) cell.appendChild(cellValue);
      else cell.textContent = cellValue;
      row.appendChild(cell);
    });
    body.appendChild(row);
  });
}

function render(data) {
  var host = data.host || {};
  var memory = host.memory || {};
  var swap = host.swap || {};
  var disk = host.disk || {};
  setText('monitor-cpu', number(host.cpu_percent, '%'));
  setText('monitor-load', Array.isArray(host.load) ? host.load.map(function (value) { return number(value); }).join(' / ') : '不可用');
  setText('monitor-memory', number(memory.used_percent, '%'));
  setText('monitor-memory-detail', bytes(memory.used_bytes) + ' / ' + bytes(memory.total_bytes));
  setText('monitor-swap', number(swap.used_percent, '%'));
  setText('monitor-swap-detail', bytes(swap.used_bytes) + ' / ' + bytes(swap.total_bytes));
  setText('monitor-disk', number(disk.used_percent, '%'));
  setText('monitor-disk-detail', bytes(disk.used_bytes) + ' 已用 / ' + bytes(disk.available_bytes) + ' 可用');
  setText('monitor-uptime', duration(host.uptime_seconds));

  var serviceRows = (data.services || []).map(function (service) {
    var identity = document.createElement('div');
    identity.className = 'monitor-service-name';
    var label = document.createElement('strong');
    label.textContent = service.label || service.name || '未知服务';
    var name = document.createElement('span');
    name.textContent = service.name || '';
    identity.appendChild(label);
    identity.appendChild(name);
    var state = service.active === true ? '运行中' : service.state === 'failed' ? '异常' : service.state === 'inactive' ? '未运行' : service.state || '未知';
    return [identity, statusBadge(service.active, state), number(service.pid), duration(service.uptime_seconds),
      number(service.cpu_percent, '%'), bytes(service.memory_bytes), number(service.restart_count)];
  });
  replaceRows('monitor-services', serviceRows, 7, '暂时无法读取服务状态');

  var qwd = data.qwd || {};
  setText('monitor-qwd-healthy', qwd.available ? number(qwd.healthy) : '不可用');
  setText('monitor-qwd-nodes', qwd.available ? number(qwd.nodes) : '不可用');
  setText('monitor-qwd-rooms', qwd.available ? number((qwd.rooms || []).length) : '不可用');
  replaceRows('monitor-server-list', (qwd.servers || []).map(function (row) {
    var healthy = Number(row.healthy) || 0;
    var nodes = Number(row.nodes) || 0;
    var state = nodes === 0 ? '离线' : (healthy === 0 ? '离线' : (healthy < nodes ? '降级' : '正常'));
    return [row.host || '未知', healthy + '/' + nodes, state,
            number(row.rooms), number(row.players), number(row.capacity)];
  }), 6, '暂无服务器数据');
  replaceRows('monitor-qwd-room-list', (qwd.rooms || []).map(function (room) {
    return [room.room_id || '—', endpointLabel(room.udp_host, room.udp_port), number(room.players), number(room.capacity)];
  }), 4, qwd.available ? '没有房间数据' : 'QWD 不可用');

  var network = data.network || {};
  setText('monitor-rx-rate', rate(network.rx_bytes_per_second));
  setText('monitor-tx-rate', rate(network.tx_bytes_per_second));
  var interfaces = (network.interfaces || []).map(function (item) {
    return [item.name, rate(item.rx_bytes_per_second), rate(item.tx_bytes_per_second)];
  });
  replaceRows('monitor-interfaces', interfaces, 3, '没有可显示的网卡数据');

  var portList = document.getElementById('monitor-ports');
  if (portList) {
    while (portList.firstChild) portList.removeChild(portList.firstChild);
    (data.ports || []).forEach(function (port) {
      var item = document.createElement('li');
      var identity = document.createElement('span');
      identity.className = 'monitor-port-name';
      identity.textContent = port.label + ' · ' + port.protocol.toUpperCase() + '/' + port.port;
      var result = document.createElement('span');
      result.className = 'monitor-port-result';
      var latency = port.probe ? ' · ' + (finite(port.connect_ms) ? port.connect_ms + ' ms' : 'HTTP 探测失败') : '';
      var httpStatus = finite(port.http_status) ? ' · HTTP ' + port.http_status : '';
      result.appendChild(statusBadge(port.listening, port.listening ? '监听中' : '未监听'));
      result.appendChild(document.createTextNode(latency + httpStatus));
      item.appendChild(identity);
      item.appendChild(result);
      portList.appendChild(item);
    });
    if (!portList.firstChild) {
      var emptyPort = document.createElement('li');
      emptyPort.className = 'monitor-empty';
      emptyPort.textContent = '暂时无法读取端口状态';
      portList.appendChild(emptyPort);
    }
  }

  var game = data.game || {};
  setText('monitor-user-count', game.available ? number(game.user_count) : '不可用');
  setText('monitor-online-count', game.available ? number(game.online_count) : '不可用');
  setText('monitor-db-size', bytes(game.database_bytes));
  setText('monitor-wal-size', bytes(game.wal_bytes));
  setText('monitor-shm-size', bytes(game.shm_bytes));

  var faults = data.faults || {};
  setText('monitor-error-count', faults.available ? number(faults.error_count) : '不可用');
  setText('monitor-auth-count', faults.available ? number(faults.authorization_count) : '不可用');
  var faultList = document.getElementById('monitor-errors-by-service');
  if (faultList) {
    while (faultList.firstChild) faultList.removeChild(faultList.firstChild);
    (data.services || []).forEach(function (service) {
      var item = document.createElement('li');
      var label = document.createElement('span');
      label.textContent = service.label || service.name;
      var count = document.createElement('strong');
      count.textContent = number((faults.by_unit || {})[service.name]);
      item.appendChild(label);
      item.appendChild(count);
      faultList.appendChild(item);
    });
  }
  setText('monitor-fault-note', faults.available
    ? '只统计文件日志中的 ERROR/FATAL 与 journal err 级，WARN 不计入；只展示摘要。'
    : '日志读取权限或日志服务不可用；其他监控项仍会继续刷新。');

  snapshotRendered = true;
  var sampled = new Date(data.sampled_at * 1000).toTimeString().slice(0, 8);
  sampledAt.textContent = '采样 ' + sampled;
  connection.textContent = '实时更新中';
  connectionDot.classList.add('is-connected');
}

function refresh() {
  if (refreshing) return;
  refreshing = true;
  var request = new XMLHttpRequest();
  request.open('GET', page.getAttribute('data-monitor-endpoint') + '?_ts=' + Date.now(), true);
  request.withCredentials = true;
  request.setRequestHeader('Accept', 'application/json');
  request.timeout = 5000;
  request.onreadystatechange = function () {
    if (request.readyState !== 4) return;
    try {
      if (request.status < 200 || request.status >= 300) throw new Error('HTTP ' + request.status);
      render(JSON.parse(request.responseText));
    } catch (error) {
      connectionDot.classList.remove('is-connected');
      connection.textContent = '数据连接异常：' + (error && error.message ? error.message : '响应解析失败') + '（保留当前快照）';
    }
    refreshing = false;
  };
  request.onerror = function () {
    connection.textContent = '数据连接异常: 网络请求失败';
    connectionDot.classList.remove('is-connected');
    refreshing = false;
  };
  request.ontimeout = function () {
    connection.textContent = '数据连接异常: 请求超时';
    connectionDot.classList.remove('is-connected');
    refreshing = false;
  };
  try {
    request.send(null);
  } catch (error) {
    connection.textContent = '数据连接异常: ' + (error && error.message ? error.message : '请求无法发送');
    connectionDot.classList.remove('is-connected');
    refreshing = false;
  }
}

if (page) {
  restoreScrollPosition();
  var snapshot = initialSnapshot();
  if (snapshot) render(snapshot);
  refresh();
  window.setInterval(refresh, 10000);
}
