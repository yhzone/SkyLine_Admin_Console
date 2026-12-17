(function () {
  var root = document.querySelector('[data-cinema-status-url]');
  if (!root) return;
  var url = root.getAttribute('data-cinema-status-url');
  if (!url || !window.fetch) return;

  var lastJobStates = {};
  var lastSubStates = {};
  var reloading = false;
  var firstPoll = true;

  function setBar(bar, pct) {
    var p = parseInt(pct || '0', 10);
    if (isNaN(p)) p = 0;
    p = Math.max(0, Math.min(100, p));
    bar.setAttribute('data-progress', String(p));
    bar.style.width = p + '%';
  }

  function paintRows(jobs) {
    var rows = root.querySelectorAll('[data-job-row]');
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      var slug = row.getAttribute('data-job-slug');
      var job = jobs[slug];
      if (!job) continue;
      var bar = row.querySelector('[data-job-bar]');
      var pctEl = row.querySelector('[data-job-percent]');
      var msgEl = row.querySelector('[data-job-message]');
      var stateEl = row.querySelector('[data-job-state-label]');
      var pct = parseInt(job.progress || '0', 10);
      if (isNaN(pct)) pct = 0;
      if (bar) setBar(bar, pct);
      if (pctEl) pctEl.textContent = pct + '%';
      if (msgEl) msgEl.textContent = (job.message || '') + (job.error ? '：' + job.error : '');
      if (stateEl) {
        stateEl.textContent = job.state || '';
        stateEl.className = 'job-state job-state--' + (job.state || '');
      }
      row.setAttribute('data-job-state', job.state || '');
    }
  }

  function poll() {
    if (document.hidden || reloading) return;
    fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
      .then(function (r) { if (!r.ok) throw new Error('status ' + r.status); return r.json(); })
      .then(function (data) {
        var jobs = (data && data.jobs) || {};
        var subs = (data && data.submissions) || {};
        paintRows(jobs);
        var shouldReload = false;
        Object.keys(jobs).forEach(function (slug) {
          var st = jobs[slug] && jobs[slug].state;
          if (!firstPoll && lastJobStates[slug] && lastJobStates[slug] !== st && (st === 'done' || st === 'failed')) {
            shouldReload = true;
          }
          lastJobStates[slug] = st;
        });
        Object.keys(subs).forEach(function (sid) {
          var st = subs[sid] && subs[sid].state;
          if (!firstPoll && lastSubStates[sid] && lastSubStates[sid] !== st) shouldReload = true;
          lastSubStates[sid] = st;
        });
        firstPoll = false;
        if (shouldReload && !reloading) {
          reloading = true;
          setTimeout(function () { location.reload(); }, 500);
        }
      })
      .catch(function () {})
      .then(function () {
        if (!reloading) setTimeout(poll, 1500);
      });
  }

  function initBars() {
    var bars = root.querySelectorAll('[data-job-bar]');
    for (var i = 0; i < bars.length; i++) setBar(bars[i], bars[i].getAttribute('data-progress') || 0);
  }

  initBars();
  setTimeout(poll, 800);
})();
