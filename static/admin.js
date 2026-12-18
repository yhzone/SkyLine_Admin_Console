'use strict';
(function () {
  var toggle = document.querySelector('.mobile-menu-toggle');
  var sidebar = document.querySelector('#sidebar-nav');
  var backdrop = document.querySelector('.mobile-menu-backdrop');
  var close = document.querySelector('.sidebar__close');
  if (!toggle || !sidebar || !backdrop) return;
  var mobile = window.matchMedia('(max-width: 760px)');
  var main = document.querySelector('.admin-main');
  function closeMenu() {
    var wasOpen = document.body.classList.contains('menu-open');
    if (main) main.inert = false;
    if (wasOpen && mobile.matches) toggle.focus({preventScroll: true});
    document.body.classList.remove('menu-open');
    toggle.setAttribute('aria-expanded', 'false');
    toggle.setAttribute('aria-label', '打开菜单');
    sidebar.setAttribute('aria-hidden', String(mobile.matches));
  }
  function openMenu() {
    document.body.classList.add('menu-open');
    toggle.setAttribute('aria-expanded', 'true');
    toggle.setAttribute('aria-label', '关闭菜单');
    sidebar.setAttribute('aria-hidden', 'false');
    if (close) close.focus({preventScroll: true});
    if (main) main.inert = true;
    var active = sidebar.querySelector('.is-active');
    if (active) active.scrollIntoView({block:'nearest'});
  }
  toggle.addEventListener('click', function () { document.body.classList.contains('menu-open') ? closeMenu() : openMenu(); });
  backdrop.addEventListener('click', closeMenu);
  if (close) close.addEventListener('click', closeMenu);
  sidebar.querySelectorAll('a').forEach(function (link) { link.addEventListener('click', closeMenu); });
  document.addEventListener('keydown', function (event) { if (event.key === 'Escape') closeMenu(); });
  if (mobile.addEventListener) mobile.addEventListener('change', closeMenu);
  else mobile.addListener(closeMenu);
  window.addEventListener('pagehide', closeMenu);
  closeMenu();
}());

(function () {
  var form = document.querySelector('[data-social-bulk]');
  if (!form) return;
  var selectAll = form.querySelector('[data-social-select-all]');
  var items = Array.prototype.slice.call(form.querySelectorAll('[data-social-select-item]'));
  var countLabel = form.querySelector('[data-social-selected-count]');
  var bulkButtons = Array.prototype.slice.call(form.querySelectorAll('.queue-toolbar button[type="submit"]'));
  function sync() {
    var selected = items.filter(function (item) { return item.checked; }).length;
    if (selectAll) {
      selectAll.checked = items.length > 0 && selected === items.length;
      selectAll.indeterminate = selected > 0 && selected < items.length;
    }
    if (countLabel) countLabel.textContent = '已选 ' + selected + ' 条';
    bulkButtons.forEach(function (button) { button.disabled = selected === 0; });
  }
  if (selectAll) selectAll.addEventListener('change', function () {
    items.forEach(function (item) { item.checked = selectAll.checked; });
    sync();
  });
  items.forEach(function (item) { item.addEventListener('change', sync); });
  sync();
}());

// CSP：内联 style 属性会被 style-src 拦截，宽度统一用 data 属性 + 脚本应用
(function () {
  function applyWidths(root) {
    (root || document).querySelectorAll('[data-width]').forEach(function (node) {
      if (node.dataset.widthApplied === '1') return;
      var value = parseFloat(node.dataset.width);
      if (!isFinite(value)) return;
      if (value < 0) value = 0;
      if (value > 100) value = 100;
      node.style.width = value + '%';
      node.dataset.widthApplied = '1';
    });
    (root || document).querySelectorAll('[data-col-width]').forEach(function (node) {
      if (node.dataset.widthApplied === '1') return;
      var raw = String(node.dataset.colWidth || '').trim();
      if (!/^\d+(\.\d+)?%$/.test(raw)) return;
      node.style.width = raw;
      node.dataset.widthApplied = '1';
    });
  }
  window.applyDataWidths = applyWidths;
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { applyWidths(); });
  } else {
    applyWidths();
  }
}());

// 子账号权限选择：计数与全选/清空
(function () {
  var scopes = document.querySelectorAll('[data-perm-scope]');
  Array.prototype.forEach.call(scopes, function (scope) {
    var boxes = Array.prototype.slice.call(scope.querySelectorAll('input[type="checkbox"][name="permissions"]'));
    var label = scope.querySelector('[data-perm-count]');
    function paint(box) {
      var item = box.closest ? box.closest('.perm-item') : null;
      if (item) item.classList.toggle('perm-item--on', box.checked);
    }
    function sync() {
      var checked = boxes.filter(function (box) { return box.checked; }).length;
      if (label) label.textContent = '已选 ' + checked + ' 项';
      boxes.forEach(paint);
    }
    boxes.forEach(function (box) { box.addEventListener('change', sync); });
    var all = scope.querySelector('[data-perm-all]');
    var none = scope.querySelector('[data-perm-none]');
    if (all) all.addEventListener('click', function () { boxes.forEach(function (box) { box.checked = true; }); sync(); });
    if (none) none.addEventListener('click', function () { boxes.forEach(function (box) { box.checked = false; }); sync(); });
    sync();
  });
}());
