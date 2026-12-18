'use strict';

var page = document.querySelector('.overview-page');
var connection = document.querySelector('#overview-connection');
var connectionDot = document.querySelector('#overview-connection-dot');
var sampledAt = document.querySelector('#overview-sampled');
var refreshing = false;

function setText(id, value) {
  var element = document.getElementById(id);
  if (!element) return;
  if (id === 'overview-errors' || id === 'overview-auth') {
    element.classList.toggle('has-errors', Number(value) > 0);
  }
  if (element.textContent === String(value)) return;
  element.textContent = value;
  if (element.closest('.overview-kpi') && element.animate && !document.hidden &&
      window.matchMedia('(prefers-reduced-motion: no-preference)').matches) {
    element.animate([{transform:'translateY(3px)'}, {transform:'none'}],
                    {duration:250, easing:'ease-out'});
  }
}

function setWidth(id, value) {
  var element = document.getElementById(id);
  if (!element) return;
  var percent = finite(value) ? Math.max(0, Math.min(100, value)) : 0;
  element.style.width = percent + '%';
  element.classList.toggle('is-high', percent >= 80 && percent < 95);
  element.classList.toggle('is-critical', percent >= 95);
}

function finite(value) {
  return typeof value === 'number' && isFinite(value);
}

function number(value, suffix) {
  if (!finite(value)) return '—';
  return String(Math.round(value * 10) / 10) + (suffix || '');
}

function bytes(value) {
  if (!finite(value)) return '—';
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
  return finite(value) ? bytes(value) + '/s' : '—';
}

function duration(value) {
  if (!finite(value)) return '—';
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

function statusBadge(active, label) {
  var badge = document.createElement('span');
  badge.className = 'status ' + (active === true ? 'status--positive' : 'status--negative');
  var dot = document.createElement('span');
  dot.className = 'status__dot';
  dot.setAttribute('aria-hidden', 'true');
  badge.appendChild(dot);
  badge.appendChild(document.createTextNode(label));
  return badge;
}

function renderServices(services) {
  var list = document.getElementById('overview-services');
  if (!list) return;
  while (list.firstChild) list.removeChild(list.firstChild);
  (services || []).forEach(function (service) {
    var item = document.createElement('li');
    var label = document.createElement('span');
    label.textContent = service.label || service.name || '未知服务';
    item.appendChild(label);
    item.appendChild(statusBadge(service.active === true, service.active === true ? '运行中' : '异常'));
    list.appendChild(item);
  });
}


function renderServers(servers) {
  var list = document.getElementById('overview-servers');
  if (!list) return;
  var total = document.getElementById('overview-servers-total');
  if (total) total.textContent = (servers && servers.length) ? (servers.length + ' 台服务器') : '';
  while (list.firstChild) list.removeChild(list.firstChild);
  (servers || []).forEach(function (row) {
    var healthy = number(row.healthy) - 0;
    var nodes = number(row.nodes) - 0;
    var card = document.createElement('article');
    card.className = 'overview-server' + (healthy === 0 ? ' overview-server--down' : (healthy < nodes ? ' overview-server--warn' : ''));
    card.setAttribute('data-host', row.host || '');

    var top = document.createElement('div');
    top.className = 'overview-server__top';
    var dot = document.createElement('span');
    dot.className = 'overview-server__dot';
    dot.setAttribute('aria-hidden', 'true');
    var host = document.createElement('strong');
    host.textContent = row.host || '未知';
    var state = document.createElement('span');
    state.className = 'overview-server__state';
    state.textContent = healthy === 0 ? '离线' : (healthy < nodes ? '降级' : '正常');
    top.appendChild(dot); top.appendChild(host); top.appendChild(state);

    var stats = document.createElement('dl');
    stats.className = 'overview-server__stats';
    [['节点', healthy + '/' + nodes], ['房间', number(row.rooms)], ['玩家', number(row.players)], ['容量', number(row.capacity)]]
      .forEach(function (pair) {
        var wrap = document.createElement('div');
        var dt = document.createElement('dt'); dt.textContent = pair[0];
        var dd = document.createElement('dd'); dd.textContent = pair[1];
        wrap.appendChild(dt); wrap.appendChild(dd); stats.appendChild(wrap);
      });

    card.appendChild(top); card.appendChild(stats); list.appendChild(card);
  });
  if (!(servers || []).length) {
    var empty = document.createElement('p');
    empty.className = 'monitor-empty';
    empty.textContent = '暂无节点数据';
    list.appendChild(empty);
  }
}

function render(data) {
  var summary = data.summary || {};
  var monitor = data.monitor || {};
  var host = monitor.host || {};
  var memory = host.memory || {};
  var swap = host.swap || {};
  var disk = host.disk || {};
  var network = monitor.network || {};
  var faults = monitor.faults || {};

  setText('overview-users', number(summary.user_count));
  setText('overview-online', number(summary.online_count));
  setText('overview-qwd-rooms', number(data.qwd_rooms));
  setText('overview-qwd-meta', '健康 ' + number(data.qwd_healthy) + '/' + number(data.qwd_nodes) + ' · ' + number(data.qwd_rooms) + ' 房间');
  setText('overview-qwd-healthy', number(data.qwd_healthy));
  setText('overview-official', data.official_ok ? '正常' : '异常');
  var officialCard = document.getElementById('overview-official-card');
  if (officialCard) officialCard.classList.toggle('overview-kpi--alert', !data.official_ok);

  setText('overview-cpu', number(host.cpu_percent, '%'));
  setWidth('overview-cpu-bar', host.cpu_percent);
  setText('overview-memory', number(memory.used_percent, '%'));
  setWidth('overview-memory-bar', memory.used_percent);
  setText('overview-memory-detail', bytes(memory.used_bytes) + ' / ' + bytes(memory.total_bytes));
  setText('overview-swap', number(swap.used_percent, '%'));
  setWidth('overview-swap-bar', swap.used_percent);
  setText('overview-swap-detail', bytes(swap.used_bytes) + ' / ' + bytes(swap.total_bytes));
  setText('overview-disk', number(disk.used_percent, '%'));
  setWidth('overview-disk-bar', disk.used_percent);
  setText('overview-disk-detail', bytes(disk.available_bytes) + ' 可用');
  setText('overview-rx', rate(network.rx_bytes_per_second));
  setText('overview-tx', rate(network.tx_bytes_per_second));
  setText('overview-uptime', duration(host.uptime_seconds));
  renderServers(data.qwd_servers);
  setText('overview-errors', faults.available ? number(faults.error_count) : '—');
  setText('overview-auth', faults.available ? number(faults.authorization_count) : '—');

  renderServices(monitor.services || []);

  var sampled = new Date(monitor.sampled_at * 1000).toTimeString().slice(0, 8);
  if (sampledAt) sampledAt.textContent = '采样 ' + sampled;
  if (connection) connection.textContent = '实时更新中';
  if (connectionDot) connectionDot.classList.add('is-connected');
}

function refresh() {
  if (!page || refreshing) return;
  refreshing = true;
  var request = new XMLHttpRequest();
  request.open('GET', page.getAttribute('data-overview-endpoint') + '?_ts=' + Date.now(), true);
  request.withCredentials = true;
  request.setRequestHeader('Accept', 'application/json');
  request.timeout = 9000;
  request.onreadystatechange = function () {
    if (request.readyState !== 4) return;
    try {
      if (request.status < 200 || request.status >= 300) throw new Error('HTTP ' + request.status);
      render(JSON.parse(request.responseText));
    } catch (error) {
      if (connectionDot) connectionDot.classList.remove('is-connected');
      if (connection) connection.textContent = '数据连接异常：' + (error && error.message ? error.message : '响应解析失败');
    }
    refreshing = false;
  };
  request.onerror = function () {
    if (connection) connection.textContent = '数据连接异常：网络请求失败';
    if (connectionDot) connectionDot.classList.remove('is-connected');
    refreshing = false;
  };
  request.ontimeout = function () {
    if (connection) connection.textContent = '数据连接异常：请求超时';
    if (connectionDot) connectionDot.classList.remove('is-connected');
    refreshing = false;
  };
  request.send(null);
}

if (page) {
  refresh();
  window.setInterval(refresh, 10000);
}
