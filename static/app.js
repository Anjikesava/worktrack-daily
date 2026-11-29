(function () {
  const root = document.documentElement;
  const themeBtn = document.getElementById('themeToggle');
  if (themeBtn) {
    themeBtn.addEventListener('click', () => {
      const next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      root.setAttribute('data-theme', next);
      localStorage.setItem('worktrack-theme', next);
    });
  }

  // Mobile sidebar drawer + backdrop
  const menuBtn = document.getElementById('menuToggle');
  const sidebar = document.getElementById('sidebar');
  const backdrop = document.getElementById('sidebarBackdrop');
  function closeSidebar() {
    if (sidebar) sidebar.classList.remove('open');
    if (backdrop) backdrop.classList.remove('open');
  }
  if (menuBtn && sidebar) {
    menuBtn.addEventListener('click', () => {
      sidebar.classList.toggle('open');
      if (backdrop) backdrop.classList.toggle('open');
    });
  }
  if (backdrop) backdrop.addEventListener('click', closeSidebar);

  // Password show/hide toggle
  document.querySelectorAll('.pw-toggle').forEach((btn) => {
    btn.addEventListener('click', () => {
      const input = btn.previousElementSibling;
      if (!input) return;
      const isPw = input.type === 'password';
      input.type = isPw ? 'text' : 'password';
      btn.textContent = isPw ? 'Hide' : 'Show';
    });
  });

  // Live Work Count Calculator
  const start = document.getElementById('startCount');
  const end = document.getElementById('endCount');
  const manual = document.getElementById('manualCount');
  const output = document.getElementById('completedCount');
  const directionBadge = document.getElementById('calcDirection');

  function calc() {
    if (!output) return;
    const hasStart = start && start.value.trim() !== '';
    const hasEnd = end && end.value.trim() !== '';
    const a = hasStart ? Number(start.value) : null;
    const b = hasEnd ? Number(end.value) : null;

    let n = 0;
    let badgeText = 'Manual entry';
    if (a !== null && b !== null && !Number.isNaN(a) && !Number.isNaN(b)) {
      n = Math.abs(a - b);
      if (b > a) badgeText = 'Upward count ↑';
      else if (a > b) badgeText = 'Downward count ↓';
      else badgeText = 'Zero delta';
    } else if (hasStart || hasEnd) {
      badgeText = 'Enter both start & end';
      n = Number((manual && manual.value) || 0);
    } else {
      n = Number((manual && manual.value) || 0);
    }

    output.textContent = Math.max(0, n).toLocaleString('en-IN');
    if (directionBadge) directionBadge.textContent = badgeText;
    if (manual) manual.disabled = hasStart && hasEnd;
  }

  [start, end, manual].forEach((el) => el && el.addEventListener('input', calc));
  calc();

  // Interactive Weekly Bar Chart
  const chart = document.getElementById('weeklyChart');
  const yLabels = document.getElementById('chartYLabels');
  if (chart) {
    const vals = JSON.parse(chart.dataset.values || '[]');
    const labels = JSON.parse(chart.dataset.labels || '[]');
    const max = Math.max(1, ...vals);

    if (yLabels) {
      const mid = Math.round(max / 2);
      yLabels.innerHTML =
        '<span>' + max.toLocaleString('en-IN') + '</span>' +
        '<span>' + mid.toLocaleString('en-IN') + '</span>' +
        '<span>0</span>';
    }

    chart.innerHTML = '';
    vals.forEach((v, i) => {
      const col = document.createElement('div');
      col.className = 'bar-column';
      if (i === vals.length - 1) col.classList.add('is-today');

      const barWrap = document.createElement('div');
      barWrap.className = 'bar-wrap';

      const bar = document.createElement('div');
      bar.className = v > 0 ? 'bar' : 'bar is-zero';
      const pct = v > 0 ? Math.max(6, (v / max) * 100) : 3;
      bar.style.height = '0%';
      requestAnimationFrame(() => {
        bar.style.height = pct + '%';
      });
      const formatted = Number(v).toLocaleString('en-IN');
      bar.dataset.value = formatted;
      bar.title = labels[i] + ': ' + formatted;

      const label = document.createElement('small');
      const d = new Date(labels[i] + 'T00:00:00');
      label.textContent = i === vals.length - 1
        ? 'Today'
        : d.toLocaleDateString(undefined, { weekday: 'short' });

      barWrap.appendChild(bar);
      col.append(barWrap, label);
      chart.append(col);
    });
  }

  // Modal helpers
  function openModal(id) {
    const m = document.getElementById(id);
    if (m) {
      m.classList.add('open');
      m.setAttribute('aria-hidden', 'false');
    }
  }
  function closeModal(id) {
    const m = document.getElementById(id);
    if (m) {
      m.classList.remove('open');
      m.setAttribute('aria-hidden', 'true');
    }
  }

  document.querySelectorAll('[data-close-modal]').forEach((btn) => {
    btn.addEventListener('click', () => closeModal(btn.dataset.closeModal));
  });
  document.querySelectorAll('.modal-overlay').forEach((overlay) => {
    overlay.addEventListener('click', (e) => {
      if (e.target === overlay) closeModal(overlay.id);
    });
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      document.querySelectorAll('.modal-overlay.open').forEach((m) => closeModal(m.id));
    }
  });

  // Entry detail modal
  document.querySelectorAll('.js-view-entry').forEach((btn) => {
    btn.addEventListener('click', () => {
      const d = btn.dataset;
      document.getElementById('detailDate').textContent = d.date;
      document.getElementById('detailTitle').textContent = d.project;
      document.getElementById('detailEmployee').textContent = d.employee;
      const statusEl = document.getElementById('detailStatus');
      statusEl.textContent = d.status;
      statusEl.className = 'status ' + d.status.toLowerCase().replace(/\s+/g, '-');
      document.getElementById('detailRange').textContent = d.range;
      document.getElementById('detailCompleted').textContent = d.completed;
      document.getElementById('detailHours').textContent = d.hours !== '—' ? d.hours + ' hrs' : '—';
      document.getElementById('detailTask').textContent = d.task;
      document.getElementById('detailDescription').textContent = d.description || 'No description provided.';
      document.getElementById('detailRemarks').textContent = d.remarks || 'No remarks added.';
      document.getElementById('detailEditLink').href = d.editUrl;
      const cloneLink = document.getElementById('detailCloneLink');
      if (cloneLink) {
        if (d.cloneUrl) {
          cloneLink.href = d.cloneUrl;
          cloneLink.style.display = 'inline-flex';
        } else {
          cloneLink.style.display = 'none';
        }
      }
      const revStatusEl = document.getElementById('detailReviewStatus');
      if (revStatusEl) {
        const rs = d.reviewStatus || 'Pending';
        revStatusEl.textContent = rs;
        revStatusEl.className = 'review-pill ' + rs.toLowerCase().replace(/\s+/g, '-');
      }
      const revNoteEl = document.getElementById('detailReviewNote');
      if (revNoteEl) {
        revNoteEl.textContent = d.reviewNote || 'No review feedback yet.';
      }
      const revForm = document.getElementById('detailReviewForm');
      if (revForm) {
        if (d.reviewUrl) {
          revForm.action = d.reviewUrl;
          document.getElementById('detailReviewNext').value = d.reviewNext || 'history';
          document.getElementById('detailReviewSelect').value = d.reviewStatus || 'Pending';
          document.getElementById('detailReviewInput').value = d.reviewNote || '';
          revForm.style.display = 'block';
        } else {
          revForm.style.display = 'none';
        }
      }
      const detailDeleteForm = document.getElementById('detailDeleteForm');
      if (detailDeleteForm) {
        if (d.deleteUrl) {
          detailDeleteForm.action = d.deleteUrl;
          detailDeleteForm.dataset.confirmTitle = d.project + ' (' + d.date + ')';
          detailDeleteForm.style.display = 'inline';
        } else {
          detailDeleteForm.style.display = 'none';
        }
      }
      openModal('detailModal');
    });
  });

  // Custom delete confirmation modal
  let pendingDeleteForm = null;
  document.querySelectorAll('.js-confirm-delete').forEach((form) => {
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      pendingDeleteForm = form;
      const title = form.dataset.confirmTitle || 'this item';
      const customMsg = form.dataset.confirmMessage;
      const txt = document.getElementById('confirmText');
      if (txt) {
        txt.textContent = customMsg || ('Delete "' + title + '"? This action cannot be undone.');
      }
      closeModal('detailModal');
      openModal('confirmModal');
    });
  });
  const confirmSubmit = document.getElementById('confirmSubmit');
  if (confirmSubmit) {
    confirmSubmit.addEventListener('click', () => {
      if (pendingDeleteForm) {
        const f = pendingDeleteForm;
        pendingDeleteForm = null;
        f.submit();
      }
    });
  }

  // Bulk selection & delete on Work history
  const selectAll = document.getElementById('selectAllEntries');
  const rowChecks = Array.from(document.querySelectorAll('.entry-check'));
  const bulkBtn = document.getElementById('bulkDeleteBtn');
  const bulkCount = document.getElementById('bulkSelectedCount');
  const bulkInputs = document.getElementById('bulkDeleteInputs');
  const bulkForm = document.getElementById('bulkDeleteForm');

  function syncBulkSelection() {
    if (!bulkBtn || !bulkCount || !bulkInputs) return;
    const selected = rowChecks.filter((c) => c.checked);
    bulkCount.textContent = selected.length;
    bulkBtn.hidden = selected.length === 0;
    if (selectAll) {
      selectAll.checked = rowChecks.length > 0 && selected.length === rowChecks.length;
      selectAll.indeterminate = selected.length > 0 && selected.length < rowChecks.length;
    }
    if (bulkForm) {
      bulkForm.dataset.confirmMessage = 'Delete ' + selected.length + ' selected work update(s)? This action cannot be undone.';
    }
    bulkInputs.innerHTML = '';
    selected.forEach((c) => {
      const inp = document.createElement('input');
      inp.type = 'hidden';
      inp.name = 'entry_ids';
      inp.value = c.value;
      bulkInputs.appendChild(inp);
    });
  }
  if (selectAll) {
    selectAll.addEventListener('change', () => {
      rowChecks.forEach((c) => { c.checked = selectAll.checked; });
      syncBulkSelection();
    });
  }
  rowChecks.forEach((c) => c.addEventListener('change', syncBulkSelection));

  // Team reset password modal
  document.querySelectorAll('.js-open-reset').forEach((btn) => {
    btn.addEventListener('click', () => {
      const form = document.getElementById('resetPasswordForm');
      const target = document.getElementById('resetTargetName');
      if (form) form.action = btn.dataset.action;
      if (target) target.textContent = btn.dataset.userName;
      openModal('resetModal');
    });
  });

  // Team daily target modal
  document.querySelectorAll('.js-open-target').forEach((btn) => {
    btn.addEventListener('click', () => {
      const form = document.getElementById('targetForm');
      const nameEl = document.getElementById('targetMemberName');
      const countIn = document.getElementById('targetCountInput');
      const hoursIn = document.getElementById('targetHoursInput');
      if (form) form.action = btn.dataset.action;
      if (nameEl) nameEl.textContent = btn.dataset.userName;
      if (countIn) countIn.value = btn.dataset.targetCount || '500';
      if (hoursIn) hoursIn.value = btn.dataset.targetHours || '8';
      openModal('targetModal');
    });
  });

  // Toast helper & Copy summary buttons
  const toastEl = document.getElementById('toastNotice');
  let toastTimer = null;
  function showToast(msg) {
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove('show'), 2600);
  }
  document.querySelectorAll('.js-copy-text').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const target = document.getElementById(btn.dataset.copyTarget);
      if (!target) return;
      const text = target.value || target.textContent || '';
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
        } else {
          target.select();
          document.execCommand('copy');
        }
        showToast('Summary copied to clipboard!');
      } catch (err) {
        showToast('Unable to copy automatically.');
      }
    });
  });

  // Helper to download PDF cleanly
  function triggerDownload(url, filename) {
    const a = document.createElement('a');
    a.href = url;
    if (filename) a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  // WhatsApp PDF share (Web Share API with file when supported, else download PDF + WhatsApp caption)
  document.querySelectorAll('.js-share-whatsapp').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const pdfUrl = btn.dataset.pdfUrl;
      const caption = btn.dataset.caption || 'xelp WorkTrack PDF Report';
      btn.disabled = true;
      try {
        const res = await fetch(pdfUrl);
        if (!res.ok) throw new Error('PDF fetch failed');
        const blob = await res.blob();
        const file = new File([blob], 'worktrack-report.pdf', { type: 'application/pdf' });
        if (navigator.canShare && navigator.canShare({ files: [file] })) {
          await navigator.share({
            title: 'xelp WorkTrack Report',
            text: caption,
            files: [file],
          });
          showToast('Shared PDF report!');
          return;
        }
        const blobUrl = URL.createObjectURL(blob);
        triggerDownload(blobUrl, 'worktrack-report.pdf');
        setTimeout(() => URL.revokeObjectURL(blobUrl), 10000);
        showToast('PDF downloaded — attach worktrack-report.pdf in WhatsApp!');
        window.open('https://wa.me/?text=' + encodeURIComponent(caption), '_blank', 'noopener');
      } catch (err) {
        if (err && err.name !== 'AbortError') {
          triggerDownload(pdfUrl, 'worktrack-report.pdf');
          window.open('https://wa.me/?text=' + encodeURIComponent(caption), '_blank', 'noopener');
        }
      } finally {
        btn.disabled = false;
      }
    });
  });

  // Email PDF Modal (Gmail Web + Mail App + optional SMTP)
  let currentEmailCtx = { pdfUrl: '/export.pdf', filters: {} };
  document.querySelectorAll('.js-open-email').forEach((btn) => {
    btn.addEventListener('click', () => {
      currentEmailCtx = {
        pdfUrl: btn.dataset.pdfUrl || '/export.pdf',
        filters: JSON.parse(btn.dataset.filters || '{}'),
      };
      const subj = document.getElementById('emailSubjectInput');
      const body = document.getElementById('emailBodyInput');
      const preview = document.getElementById('emailPdfPreviewLink');
      if (subj) subj.value = btn.dataset.subject || 'xelp WorkTrack Report';
      if (body) body.value = btn.dataset.body || 'Please find the attached WorkTrack PDF report.';
      if (preview) preview.href = btn.dataset.pdfInline || currentEmailCtx.pdfUrl;
      openModal('emailModal');
    });
  });

  const openGmailBtn = document.getElementById('openGmailBtn');
  if (openGmailBtn) {
    openGmailBtn.addEventListener('click', () => {
      const to = (document.getElementById('emailToInput')?.value || '').trim();
      const su = (document.getElementById('emailSubjectInput')?.value || '').trim();
      const body = (document.getElementById('emailBodyInput')?.value || '').trim();
      triggerDownload(currentEmailCtx.pdfUrl, 'worktrack-report.pdf');
      const gmailUrl = 'https://mail.google.com/mail/?view=cm&fs=1'
        + '&to=' + encodeURIComponent(to)
        + '&su=' + encodeURIComponent(su)
        + '&body=' + encodeURIComponent(body);
      window.open(gmailUrl, '_blank', 'noopener');
      showToast('PDF downloaded — attach worktrack-report.pdf in Gmail!');
    });
  }

  const openMailtoBtn = document.getElementById('openMailtoBtn');
  if (openMailtoBtn) {
    openMailtoBtn.addEventListener('click', () => {
      const to = (document.getElementById('emailToInput')?.value || '').trim();
      const su = (document.getElementById('emailSubjectInput')?.value || '').trim();
      const body = (document.getElementById('emailBodyInput')?.value || '').trim();
      triggerDownload(currentEmailCtx.pdfUrl, 'worktrack-report.pdf');
      window.location.href = 'mailto:' + encodeURIComponent(to)
        + '?subject=' + encodeURIComponent(su)
        + '&body=' + encodeURIComponent(body);
      showToast('PDF downloaded — attach worktrack-report.pdf to your email!');
    });
  }

  const sendSmtpBtn = document.getElementById('sendSmtpEmailBtn');
  if (sendSmtpBtn) {
    sendSmtpBtn.addEventListener('click', async () => {
      const to = (document.getElementById('emailToInput')?.value || '').trim();
      const subject = (document.getElementById('emailSubjectInput')?.value || '').trim();
      const body = (document.getElementById('emailBodyInput')?.value || '').trim();
      if (!to) {
        showToast('Enter a recipient email address first.');
        document.getElementById('emailToInput')?.focus();
        return;
      }
      sendSmtpBtn.disabled = true;
      sendSmtpBtn.textContent = 'Sending...';
      try {
        const res = await fetch(sendSmtpBtn.dataset.url, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': sendSmtpBtn.dataset.csrf,
          },
          body: JSON.stringify({ to, subject, body, filters: currentEmailCtx.filters }),
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          closeModal('emailModal');
          showToast(data.message || 'Email sent with PDF!');
        } else {
          showToast(data.error || 'Could not send email.');
        }
      } catch (err) {
        showToast('Network error while sending email.');
      } finally {
        sendSmtpBtn.disabled = false;
        sendSmtpBtn.textContent = 'Send Email Now';
      }
    });
  }

  // Auto-dismiss flash alerts gently
  document.querySelectorAll('.flash').forEach((el) => {
    setTimeout(() => {
      el.classList.add('fade-out');
      setTimeout(() => el.remove(), 350);
    }, 5000);
  });

  // Dynamic custom task type selector
  const taskSelect = document.getElementById('taskTypeSelect');
  const customTaskWrap = document.getElementById('customTaskWrap');
  const customTaskInput = document.getElementById('customTaskInput');
  const addCustomTaskBtn = document.getElementById('addCustomTaskBtn');

  function toggleCustomTask() {
    if (!taskSelect || !customTaskWrap) return;
    const isCustom = taskSelect.value === '__custom__';
    customTaskWrap.hidden = !isCustom;
    if (customTaskInput) {
      customTaskInput.required = isCustom;
      if (isCustom) customTaskInput.focus();
    }
  }
  if (taskSelect) {
    taskSelect.addEventListener('change', toggleCustomTask);
    toggleCustomTask();
  }
  if (addCustomTaskBtn && taskSelect && customTaskInput) {
    const submitCustomTask = async () => {
      const name = customTaskInput.value.trim();
      if (!name) {
        customTaskInput.focus();
        return;
      }
      addCustomTaskBtn.disabled = true;
      try {
        const res = await fetch(addCustomTaskBtn.dataset.url, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': addCustomTaskBtn.dataset.csrf,
          },
          body: JSON.stringify({ name }),
        });
        const data = await res.json();
        if (res.ok && data.name) {
          let existing = Array.from(taskSelect.options).find((o) => o.value.toLowerCase() === data.name.toLowerCase());
          if (!existing) {
            existing = document.createElement('option');
            existing.value = data.name;
            existing.textContent = data.name;
            const customOpt = taskSelect.querySelector('option[value="__custom__"]');
            taskSelect.insertBefore(existing, customOpt);
          }
          taskSelect.value = existing.value;
          customTaskInput.value = '';
          toggleCustomTask();
        } else {
          alert(data.error || 'Could not add task type.');
        }
      } catch (err) {
        alert('Could not save task type. You can still submit the form directly.');
      } finally {
        addCustomTaskBtn.disabled = false;
      }
    };
    addCustomTaskBtn.addEventListener('click', submitCustomTask);
    customTaskInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        submitCustomTask();
      }
    });
  }

  // Live Focus Timer / Stopwatch (persisted in localStorage across pages)
  const TIMER_KEY = 'worktrack-focus-timer';
  function readTimer() {
    try {
      const raw = localStorage.getItem(TIMER_KEY);
      if (raw) return JSON.parse(raw);
    } catch (e) {}
    return { running: false, elapsedMs: 0, startedAt: null };
  }
  function saveTimer(st) {
    try { localStorage.setItem(TIMER_KEY, JSON.stringify(st)); } catch (e) {}
  }
  function getElapsedMs(st) {
    return st.elapsedMs + (st.running && st.startedAt ? Math.max(0, Date.now() - st.startedAt) : 0);
  }
  function formatHMS(ms) {
    const totalSec = Math.floor(ms / 1000);
    const h = Math.floor(totalSec / 3600);
    const m = Math.floor((totalSec % 3600) / 60);
    const s = totalSec % 60;
    return [h, m, s].map((v) => String(v).padStart(2, '0')).join(':');
  }

  const topbarTimer = document.getElementById('topbarTimer');
  const timerDisplays = document.querySelectorAll('.timer-display');
  const timerToggleBtns = document.querySelectorAll('.js-timer-toggle');
  const timerLabels = document.querySelectorAll('.js-timer-label');
  const hoursInput = document.getElementById('hoursSpentInput');

  function renderTimer() {
    const st = readTimer();
    const formatted = formatHMS(getElapsedMs(st));
    timerDisplays.forEach((el) => { el.textContent = formatted; });
    if (topbarTimer) topbarTimer.classList.toggle('is-running', !!st.running);
    timerToggleBtns.forEach((b) => b.classList.toggle('is-running', !!st.running));
    timerLabels.forEach((lbl) => { lbl.textContent = st.running ? 'Pause' : (st.elapsedMs > 0 ? 'Resume' : 'Start Work'); });
  }

  timerToggleBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      const st = readTimer();
      if (st.running) {
        st.elapsedMs = getElapsedMs(st);
        st.running = false;
        st.startedAt = null;
      } else {
        st.running = true;
        st.startedAt = Date.now();
      }
      saveTimer(st);
      renderTimer();
    });
  });

  document.querySelectorAll('.js-timer-reset').forEach((btn) => {
    btn.addEventListener('click', () => {
      saveTimer({ running: false, elapsedMs: 0, startedAt: null });
      renderTimer();
      showToast('Timer reset.');
    });
  });

  function finishTimerAndFill() {
    const st = readTimer();
    const ms = getElapsedMs(st);
    if (ms <= 0) {
      showToast('Start the timer first.');
      return null;
    }
    const hrs = Math.min(24, Math.max(0.01, Math.round((ms / 3600000) * 100) / 100));
    saveTimer({ running: false, elapsedMs: 0, startedAt: null });
    renderTimer();
    return hrs;
  }

  document.querySelectorAll('.js-timer-finish-here').forEach((btn) => {
    btn.addEventListener('click', () => {
      const hrs = finishTimerAndFill();
      if (hrs !== null && hoursInput) {
        hoursInput.value = hrs.toFixed(2);
        hoursInput.focus();
        showToast('Filled ' + hrs.toFixed(2) + ' hrs from timer!');
      }
    });
  });

  document.querySelectorAll('.js-timer-finish').forEach((btn) => {
    btn.addEventListener('click', () => {
      const hrs = finishTimerAndFill();
      if (hrs === null) return;
      if (hoursInput) {
        hoursInput.value = hrs.toFixed(2);
        hoursInput.focus();
        showToast('Filled ' + hrs.toFixed(2) + ' hrs from timer!');
      } else if (btn.dataset.entryUrl) {
        localStorage.setItem('worktrack-pending-hours', hrs.toFixed(2));
        window.location.href = btn.dataset.entryUrl;
      }
    });
  });

  if (hoursInput) {
    const pendingHrs = localStorage.getItem('worktrack-pending-hours');
    if (pendingHrs) {
      hoursInput.value = pendingHrs;
      localStorage.removeItem('worktrack-pending-hours');
      showToast('Timer hours (' + pendingHrs + ' hrs) applied!');
    }
  }

  if (timerDisplays.length > 0) {
    renderTimer();
    setInterval(renderTimer, 1000);
  }
})();
