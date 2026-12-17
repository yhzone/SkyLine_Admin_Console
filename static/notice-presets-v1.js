'use strict';
(() => {
  const pending = document.querySelector('[data-notice-send]');
  function invalidatePreview() {
    if (!pending) return;
    pending.querySelector('button[name="confirm"]').disabled = true;
    pending.querySelector('[data-notice-stale]').hidden = false;
  }
  document.querySelectorAll('[data-notice-editor]').forEach(editor => {
    const field = editor.querySelector('textarea[name="text"]');
    const choices = editor.querySelector('.notice-choices');
    const hint = editor.querySelector('[data-notice-hint]');
    const buttons = choices.querySelectorAll('button[data-notice-text]');
    function update() {
      for (const button of buttons) button.setAttribute('aria-pressed', String(field.value === button.dataset.noticeText));
      field.setCustomValidity(/[\r\n]/.test(field.value) ? '请将公告正文写在一行内。' : '');
      hint.textContent = `${Array.from(field.value).length} / 160 · 发送时自动加上【管理员】`;
    }
    for (const button of buttons) {
      button.addEventListener('click', () => {
        if (field.value === button.dataset.noticeText) return;
        field.value = button.dataset.noticeText;
        field.dispatchEvent(new Event('input', {bubbles:true}));
      });
    }
    field.addEventListener('input', () => { update(); invalidatePreview(); });
    const target = editor.closest('form').querySelector('input[name="target"]');
    if (target) target.addEventListener('input', invalidatePreview);
    update();
    choices.hidden = false;
  });
})();
