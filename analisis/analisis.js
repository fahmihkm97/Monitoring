(function () {
  const PAGE_SIZE = 50;
  const MAX_VISIBLE_POINTS = 280;
  const DEFAULT_FEATURES = ['suhu', 'kelembapan', 'gas', 'debu'];
  const JOB_STORAGE_KEY = 'sppg_analisis_active_job';

  let allRecords = [];
  let filteredRecords = [];
  let chartPoints = [];
  let chartWindowPct = 0.25;
  let chartOffsetPct = 0;
  let currentPage = 1;
  let isRunning = false;
  let pollTimer = null;

  function startHeaderClock() {
    const clockEl = document.getElementById('header-clock');
    if (!clockEl) return;
    const update = () => {
      const now = new Date();
      const pad = (n) => String(n).padStart(2, '0');
      clockEl.textContent = `${pad(now.getHours())}.${pad(now.getMinutes())}.${pad(now.getSeconds())}`;
    };
    update();
    setInterval(update, 1000);
  }

  function showToast(msg) {
    const toast = document.getElementById('sppg-toast');
    if (!toast) return;
    toast.textContent = msg;
    toast.classList.add('show');
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => toast.classList.remove('show'), 2600);
  }

  function escapeHtml(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatInt(val) {
    const n = Number(val);
    if (!Number.isFinite(n)) return '–';
    return Math.round(n).toLocaleString('id-ID');
  }

  function formatNum(val, digits = 2) {
    const n = Number(val);
    if (!Number.isFinite(n)) return '–';
    return n.toFixed(digits);
  }

  function tierMeta(code) {
    if (Number(code) === 2) return { label: 'Anomali Kritis', cls: 'badge-kritis' };
    if (Number(code) === 1) return { label: 'Anomali Ringan', cls: 'badge-ringan' };
    return { label: 'Aman', cls: 'badge-aman' };
  }

  function setText(id, value) {
    const el = document.getElementById(id);
    if (el) el.textContent = value;
  }

  function resetSummary() {
    ['sum-raw', 'sum-train', 'sum-test'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.textContent = '–';
    });
  }

  function setProgress(pct, label, show = true) {
    const wrap = document.getElementById('ml-progress-wrap');
    const fill = document.getElementById('ml-progress-fill');
    const pctEl = document.getElementById('ml-progress-pct');
    const lblEl = document.getElementById('ml-progress-label');
    if (!wrap || !fill || !pctEl || !lblEl) return;
    const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
    wrap.hidden = !show;
    fill.style.width = `${clamped}%`;
    pctEl.textContent = `${Math.round(clamped)}%`;
    if (label) lblEl.textContent = label;
  }

  function setButtonState(running) {
    isRunning = running;
    const btn = document.getElementById('btn-run-analysis');
    if (!btn) return;
    btn.disabled = running;
    btn.textContent = running ? 'Memproses...' : 'Jalankan Analisis';
  }

  function showError(msg) {
    const el = document.getElementById('ml-error-banner');
    if (!el) return;
    if (!msg) {
      el.hidden = true;
      el.textContent = '';
      return;
    }
    el.textContent = msg;
    el.hidden = false;
  }

  function saveActiveJob(jobId) {
    try {
      if (jobId) localStorage.setItem(JOB_STORAGE_KEY, jobId);
      else localStorage.removeItem(JOB_STORAGE_KEY);
    } catch (e) { }
  }

  function getStatusUrl(jobId) {
    if (window.SPPG_ANALISIS && window.SPPG_ANALISIS.apiStatusUrl) {
      return window.SPPG_ANALISIS.apiStatusUrl.replace('__JOB_ID__', encodeURIComponent(jobId));
    }
    const runUrl = (window.SPPG_ANALISIS && window.SPPG_ANALISIS.apiRunUrl) || '/analisis/api/run/';
    return `${runUrl.replace(/\/run\/?$/, '/status/')}${encodeURIComponent(jobId)}/`;
  }

  function progressLabelFor(pct) {
    if (pct < 25) return 'Mengambil data dari Supabase...';
    if (pct < 65) return 'Melatih & mengevaluasi model...';
    if (pct < 100) return 'Menghitung skor risiko & ringkasan...';
    return 'Analisis selesai';
  }

  function renderMethodCard(targetId, title, stats) {
    const el = document.getElementById(targetId);
    if (!el || !stats) return;

    const amanPct = Number(stats.aman_pct ?? 0).toFixed(2);
    const ringanPct = Number(stats.ringan_pct ?? 0).toFixed(2);
    const kritisPct = Number(stats.kritis_pct ?? 0).toFixed(2);
    const amanCnt = Number(stats.aman_count ?? 0);
    const ringanCnt = Number(stats.ringan_count ?? 0);
    const kritisCnt = Number(stats.kritis_count ?? 0);

    el.innerHTML = `
      <div class="method-header">
        <span class="method-name">${escapeHtml(title)}</span>
      </div>
      <div class="stacked-bar" title="Aman ${amanPct}% · Ringan ${ringanPct}% · Kritis ${kritisPct}%">
        <div class="seg-aman" style="width:${amanPct}%"></div>
        <div class="seg-ringan" style="width:${ringanPct}%"></div>
        <div class="seg-kritis" style="width:${kritisPct}%"></div>
      </div>
      <div class="method-stats">
        <div class="stat-cell">
          <div class="stat-cell-label">Aman</div>
          <div class="stat-cell-pct" style="color:#0b6b4b;">${amanPct}%</div>
          <div class="stat-cell-cnt">${amanCnt.toLocaleString('id-ID')} data</div>
        </div>
        <div class="stat-cell">
          <div class="stat-cell-label">Ringan</div>
          <div class="stat-cell-pct" style="color:#b45309;">${ringanPct}%</div>
          <div class="stat-cell-cnt">${ringanCnt.toLocaleString('id-ID')} data</div>
        </div>
        <div class="stat-cell">
          <div class="stat-cell-label">Kritis</div>
          <div class="stat-cell-pct" style="color:#b42318;">${kritisPct}%</div>
          <div class="stat-cell-cnt">${kritisCnt.toLocaleString('id-ID')} data</div>
        </div>
      </div>
    `;
  }

  function parseWaktuTable(ts) {
    if (!ts) return null;
    const str = String(ts).trim();
    const dmy = str.match(/(\d{2})\/(\d{2})\/(\d{2,4})[, ]+(\d{2})[.:](\d{2})(?:[.:](\d{2}))?/);
    if (dmy) {
      const year = dmy[3].length === 2 ? 2000 + +dmy[3] : +dmy[3];
      return new Date(year, +dmy[2] - 1, +dmy[1], +dmy[4], +dmy[5], +(dmy[6] || 0));
    }
    const iso = str.match(/(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?/);
    if (iso) {
      return new Date(+iso[1], +iso[2] - 1, +iso[3], +iso[4], +iso[5], +(iso[6] || 0));
    }
    return null;
  }

  function formatChartTick(ts) {
    const d = parseWaktuTable(ts);
    if (!d) return String(ts || '').slice(0, 14);
    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'Mei', 'Jun', 'Jul', 'Agu', 'Sep', 'Okt', 'Nov', 'Des'];
    const dd = String(d.getDate()).padStart(2, '0');
    const hh = String(d.getHours()).padStart(2, '0');
    const mm = String(d.getMinutes()).padStart(2, '0');
    return `${dd} ${months[d.getMonth()]}, ${hh}.${mm}`;
  }

  function formatDateShort(ts) {
    const d = parseWaktuTable(ts);
    if (!d) return String(ts || '–');
    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'Mei', 'Jun', 'Jul', 'Agu', 'Sep', 'Okt', 'Nov', 'Des'];
    return `${d.getDate()} ${months[d.getMonth()]} ${d.getFullYear()}`;
  }

  function buildChartPoints(records, riskTrend) {
    if (Array.isArray(records) && records.length > 0 && Array.isArray(records[0])) {
      const span = records.length;
      const target = Math.min(2000, span);
      const step = target > 1 ? (span - 1) / (target - 1) : 1;
      const pts = [];
      for (let i = 0; i < target; i++) {
        const r = records[Math.round(i * step)];
        pts.push({
          ts: r[0],
          ifScore: Number(r[6]) || 0,
          ocScore: Number(r[8]) || 0,
        });
      }
      return pts;
    }

    if (riskTrend && Array.isArray(riskTrend.labels) && riskTrend.labels.length > 0) {
      return riskTrend.labels.map((lbl, i) => ({
        ts: lbl,
        ifScore: Number(riskTrend.if_scores?.[i]) || 0,
        ocScore: Number(riskTrend.ocsvm_scores?.[i]) || 0,
      }));
    }

    return [];
  }

  function downsamplePoints(arr, maxPoints) {
    if (arr.length <= maxPoints) return arr;
    const step = (arr.length - 1) / (maxPoints - 1);
    const out = [];
    for (let i = 0; i < maxPoints; i++) {
      out.push(arr[Math.round(i * step)]);
    }
    return out;
  }

  function ensureChartSlider(stage) {
    let controls = document.getElementById('ml-chart-controls');
    if (controls) return controls;

    controls = document.createElement('div');
    controls.id = 'ml-chart-controls';
    controls.style.cssText = 'display:flex;align-items:center;gap:10px;margin-top:10px;padding:8px 12px;border:1px solid #d8e1f2;border-radius:8px;background:#f8fafd;flex-wrap:wrap;';
    controls.innerHTML = `
      <span id="ml-chart-range-label" style="font-size:11.5px;font-weight:600;color:#0f1c36;white-space:nowrap;">–</span>
      <input type="range" id="ml-chart-slider" min="0" max="1000" value="0" aria-label="Geser rentang tanggal grafik" style="flex:1;min-width:160px;accent-color:#1557e0;cursor:pointer;">
      <select id="ml-chart-zoom" aria-label="Lebar jendela grafik" style="height:28px;padding:0 8px;border:1px solid #d8e1f2;border-radius:6px;background:#fff;font-size:11.5px;color:#0f1c36;cursor:pointer;">
        <option value="0.25" selected>Geser (25%)</option>
        <option value="0.5">Geser (50%)</option>
        <option value="1">Tampilkan Penuh</option>
      </select>
    `;
    stage.appendChild(controls);

    const slider = document.getElementById('ml-chart-slider');
    const zoom = document.getElementById('ml-chart-zoom');

    slider.addEventListener('input', () => {
      chartOffsetPct = Number(slider.value) / 1000;
      drawRiskChartWindow();
    });

    zoom.addEventListener('change', () => {
      chartWindowPct = Number(zoom.value) || 0.25;
      if (chartWindowPct >= 1) {
        chartOffsetPct = 0;
        slider.value = '0';
        slider.disabled = true;
      } else {
        slider.disabled = false;
      }
      drawRiskChartWindow();
    });

    return controls;
  }

  function drawRiskChartWindow() {
    const wrap = document.getElementById('ml-risk-chart');
    if (!wrap || !chartPoints.length) return;

    const total = chartPoints.length;
    const winLen = Math.max(2, Math.round(total * chartWindowPct));
    const maxStart = Math.max(0, total - winLen);
    const startIdx = Math.round(maxStart * Math.max(0, Math.min(1, chartOffsetPct)));
    const endIdx = Math.min(total, startIdx + winLen);
    const slice = chartPoints.slice(startIdx, endIdx);
    const sampled = downsamplePoints(slice, MAX_VISIBLE_POINTS);

    const lblEl = document.getElementById('ml-chart-range-label');
    if (lblEl && slice.length) {
      lblEl.textContent = `${formatDateShort(slice[0].ts)} – ${formatDateShort(slice[slice.length - 1].ts)}`;
    }

    const W = 820, H = 240, padL = 38, padR = 52, padT = 14, padB = 28;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const n = sampled.length;

    const yOf = (val) => padT + plotH - (Math.min(100, Math.max(0, val)) / 100) * plotH;
    const xOf = (idx) => padL + (idx / Math.max(1, n - 1)) * plotW;

    const y80 = yOf(80);
    const y50 = yOf(50);
    const zones = `
      <rect x="${padL}" y="${padT}" width="${plotW}" height="${y80 - padT}" fill="rgba(220,38,38,0.06)"/>
      <rect x="${padL}" y="${y80}" width="${plotW}" height="${y50 - y80}" fill="rgba(245,158,11,0.06)"/>
      <rect x="${padL}" y="${y50}" width="${plotW}" height="${padT + plotH - y50}" fill="rgba(16,185,129,0.04)"/>
    `;

    let grid = '';
    for (const v of [0, 25, 50, 80, 100]) {
      const y = yOf(v);
      const dash = v === 50 || v === 80 ? ' stroke-dasharray="4 4"' : '';
      grid += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#e2e8f0" stroke-width="1"${dash}/>`;
      grid += `<text x="${padL - 8}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#5b677e">${v}</text>`;
    }

    const toPath = (key, color) => {
      const d = sampled
        .map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(i).toFixed(1)},${yOf(p[key]).toFixed(1)}`)
        .join(' ');
      return `<path d="${d}" fill="none" stroke="${color}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>`;
    };

    const tickCount = Math.min(7, n);
    let xLabels = '';
    for (let t = 0; t < tickCount; t++) {
      const idx = tickCount === 1 ? 0 : Math.round((t * (n - 1)) / (tickCount - 1));
      const x = xOf(idx);
      const anchor = t === 0 ? 'start' : t === tickCount - 1 ? 'end' : 'middle';
      xLabels += `<text x="${x.toFixed(1)}" y="${H - 6}" text-anchor="${anchor}" font-size="10.5" fill="#5b677e">${escapeHtml(formatChartTick(sampled[idx].ts))}</text>`;
    }

    wrap.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">
        ${zones}
        ${grid}
        ${xLabels}
        ${toPath('ifScore', '#1557e0')}
        ${toPath('ocScore', '#e0a92e')}
      </svg>
    `;
  }

  function renderRiskChart(records, riskTrend) {
    const empty = document.getElementById('chart-empty');
    const stage = document.getElementById('chart-stage');
    if (!stage) return;

    chartPoints = buildChartPoints(records, riskTrend);
    if (!chartPoints.length) {
      if (empty) empty.hidden = false;
      stage.hidden = true;
      return;
    }

    chartOffsetPct = 0;
    ensureChartSlider(stage);
    const slider = document.getElementById('ml-chart-slider');
    if (slider) {
      slider.value = '0';
      slider.disabled = chartWindowPct >= 1;
    }

    if (empty) empty.hidden = true;
    stage.hidden = false;
    drawRiskChartWindow();
  }

  function applyFilter() {
    const filterEl = document.getElementById('ml-detail-filter');
    const mode = filterEl ? filterEl.value : 'all';

    if (!mode || mode === 'all') {
      filteredRecords = allRecords;
    } else if (mode === 'test_only') {
      filteredRecords = allRecords.filter((r) => Number(r[10]) === 1);
    } else if (mode === 'aman') {
      filteredRecords = allRecords.filter((r) => Number(r[5]) === 0 || Number(r[7]) === 0);
    } else if (mode === 'ringan') {
      filteredRecords = allRecords.filter((r) => Number(r[5]) === 1 || Number(r[7]) === 1);
    } else if (mode === 'kritis') {
      filteredRecords = allRecords.filter((r) => Number(r[5]) === 2 || Number(r[7]) === 2);
    } else {
      filteredRecords = allRecords;
    }

    currentPage = 1;
    renderTable();
  }

  function initCustomFilterSelect() {
    const wrap = document.getElementById('ml-detail-filter-wrap');
    const nativeSelect = document.getElementById('ml-detail-filter');
    const trigger = document.getElementById('ml-detail-filter-btn');
    const labelEl = document.getElementById('ml-detail-filter-label');
    const menu = document.getElementById('ml-detail-filter-menu');
    if (!wrap || !nativeSelect || !trigger || !labelEl || !menu) return;

    const options = Array.from(menu.querySelectorAll('.custom-select-option'));

    const setOpen = (open) => {
      wrap.classList.toggle('open', open);
      trigger.setAttribute('aria-expanded', open ? 'true' : 'false');
      menu.hidden = !open;
    };

    const syncUI = (value) => {
      let matchedLabel = '';
      options.forEach((opt) => {
        const isSelected = opt.dataset.value === value;
        opt.classList.toggle('selected', isSelected);
        opt.setAttribute('aria-selected', isSelected ? 'true' : 'false');
        if (isSelected) {
          const span = opt.querySelector('span');
          matchedLabel = span ? span.textContent.trim() : opt.textContent.trim();
        }
      });
      if (matchedLabel) labelEl.textContent = matchedLabel;
    };

    trigger.addEventListener('click', (e) => {
      e.stopPropagation();
      setOpen(menu.hidden);
    });

    options.forEach((opt) => {
      opt.addEventListener('click', () => {
        const val = opt.dataset.value || 'all';
        nativeSelect.value = val;
        syncUI(val);
        setOpen(false);
        nativeSelect.dispatchEvent(new Event('change', { bubbles: true }));
      });
    });

    document.addEventListener('click', (e) => {
      if (!wrap.contains(e.target)) setOpen(false);
    });

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !menu.hidden) {
        setOpen(false);
        trigger.focus();
      }
    });

    syncUI(nativeSelect.value || 'all');
  }

  function buildPageItems(current, total) {
    if (total <= 7) {
      return Array.from({ length: total }, (_, i) => i + 1);
    }
    if (current <= 4) {
      return [1, 2, 3, 4, 5, '...', total];
    }
    if (current >= total - 3) {
      return [1, '...', total - 4, total - 3, total - 2, total - 1, total];
    }
    return [1, '...', current - 1, current, current + 1, '...', total];
  }

  function renderPagination(totalItems, totalPages) {
    const bar = document.getElementById('ml-pagination-bar');
    const info = document.getElementById('ml-pagination-info');
    const controls = document.getElementById('ml-pagination-controls');
    if (!bar || !info || !controls) return;

    if (!totalItems) {
      bar.hidden = true;
      info.textContent = '';
      controls.innerHTML = '';
      return;
    }

    const startRow = (currentPage - 1) * PAGE_SIZE + 1;
    const endRow = Math.min(totalItems, currentPage * PAGE_SIZE);
    info.textContent = `Menampilkan ${formatInt(startRow)}–${formatInt(endRow)} dari ${formatInt(totalItems)} baris (${PAGE_SIZE}/halaman)`;

    const items = buildPageItems(currentPage, totalPages);
    const numButtons = items
      .map((item) => {
        if (item === '...') {
          return '<span class="page-ellipsis" aria-hidden="true" style="padding:0 4px;color:#5b677e;font-size:12px;">…</span>';
        }
        const active = item === currentPage;
        return `<button type="button" class="page-btn${active ? ' active' : ''}" data-page="${item}"${active ? ' aria-current="page"' : ''}>${formatInt(item)}</button>`;
      })
      .join('');

    controls.innerHTML = `
      <button type="button" class="page-btn" data-page="${currentPage - 1}" ${currentPage <= 1 ? 'disabled' : ''} aria-label="Sebelumnya">‹</button>
      ${numButtons}
      <button type="button" class="page-btn" data-page="${currentPage + 1}" ${currentPage >= totalPages ? 'disabled' : ''} aria-label="Berikutnya">›</button>
    `;

    controls.querySelectorAll('button.page-btn[data-page]').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (btn.disabled) return;
        const target = Number(btn.dataset.page);
        if (!Number.isFinite(target) || target < 1 || target > totalPages || target === currentPage) return;
        currentPage = target;
        renderTable();
      });
    });

    bar.hidden = false;
  }

  function renderTable() {
    const tbody = document.getElementById('ml-detail-body');
    const sub = document.getElementById('table-count-sub');
    if (!tbody) return;

    const totalItems = filteredRecords.length;
    if (sub) {
      sub.textContent = totalItems
        ? `Total ${formatInt(totalItems)} baris · ${PAGE_SIZE} baris per halaman`
        : `Menampilkan ${PAGE_SIZE} baris per halaman`;
    }

    if (!totalItems) {
      tbody.innerHTML = '<tr><td colspan="7" class="table-empty-cell">Belum ada data. Klik <strong>Jalankan Analisis</strong> untuk memulai.</td></tr>';
      renderPagination(0, 0);
      return;
    }

    const totalPages = Math.max(1, Math.ceil(totalItems / PAGE_SIZE));
    if (currentPage > totalPages) currentPage = totalPages;

    const start = (currentPage - 1) * PAGE_SIZE;
    const slice = filteredRecords.slice(start, start + PAGE_SIZE);

    tbody.innerHTML = slice
      .map((r) => {
        const ts = r[0] ?? '–';
        const suhu = formatNum(r[1], 2);
        const rh = formatNum(r[2], 1);
        const gas = r[3] ?? '–';
        const debu = formatNum(r[4], 2);
        const ifMeta = tierMeta(r[5]);
        const ifScore = formatNum(r[6], 2);
        const svmMeta = tierMeta(r[7]);
        const svmScore = formatNum(r[8], 2);
        const key = r[9] ?? '–';

        return `
          <tr>
            <td>${escapeHtml(ts)}</td>
            <td class="sensor-inline">${suhu}°C · ${rh}% · ${escapeHtml(gas)} ADC · ${debu} µg/m³</td>
            <td><span class="badge ${ifMeta.cls}">${ifMeta.label}</span></td>
            <td><strong>${ifScore}</strong></td>
            <td><span class="badge ${svmMeta.cls}">${svmMeta.label}</span></td>
            <td><strong>${svmScore}</strong></td>
            <td style="color:#5b677e;">${escapeHtml(key)}</td>
          </tr>
        `;
      })
      .join('');

    renderPagination(totalItems, totalPages);
  }

  function renderResults(data) {
    if (!data) return;

    const summary = data.summary || {};
    setText('sum-raw', formatInt(summary.total_raw));
    setText('sum-train', formatInt(summary.train_count));
    setText('sum-test', formatInt(summary.test_count));

    const tabel2 = data.tabel_2 || {};
    renderMethodCard('card-if', 'Isolation Forest', tabel2.if);
    renderMethodCard('card-ocsvm', 'One-Class SVM (RBF)', tabel2.ocsvm);

    const compareEmpty = document.getElementById('compare-empty');
    const compareContent = document.getElementById('compare-content');
    if (compareEmpty) compareEmpty.hidden = true;
    if (compareContent) compareContent.hidden = false;

    allRecords = Array.isArray(data.records) ? data.records : [];
    renderRiskChart(allRecords, data.risk_trend);
    applyFilter();
  }

  function stopPolling() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  async function pollJob(jobId) {
    stopPolling();
    try {
      const res = await fetch(getStatusUrl(jobId), { cache: 'no-store' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();

      const status = String(data.status || data.state || '').toLowerCase();
      const isDone = status === 'done' || status === 'completed' || status === 'finished' || status === 'success' || data.done === true;
      const isError = status === 'error' || status === 'failed';

      if (isDone) {
        saveActiveJob(null);
        setProgress(100, 'Analisis selesai', true);
        setButtonState(false);
        const payload = data.result || data.data || (data.summary ? data : null);
        if (payload) renderResults(payload);
        showToast('Analisis selesai.');
        return;
      }

      if (isError) {
        saveActiveJob(null);
        setProgress(0, 'Gagal', true);
        showError(data.error || data.message || 'Analisis gagal diproses.');
        setButtonState(false);
        return;
      }

      const pct = Number(data.progress ?? data.pct ?? data.percent ?? 15);
      setButtonState(true);
      setProgress(pct, data.message || progressLabelFor(pct), true);
      pollTimer = setTimeout(() => pollJob(jobId), 1200);
    } catch (err) {
      saveActiveJob(null);
      showError(err.message || 'Failed to fetch');
      setButtonState(false);
    }
  }

  async function runAnalysis() {
    if (isRunning) return;
    stopPolling();
    showError('');
    setButtonState(true);
    setProgress(5, 'Mengambil data dari Supabase...', true);

    try {
      const runUrl = (window.SPPG_ANALISIS && window.SPPG_ANALISIS.apiRunUrl) || '/analisis/api/run/';
      const csrf = (window.SPPG_ANALISIS && window.SPPG_ANALISIS.csrfToken) || '';
      const res = await fetch(runUrl, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': csrf,
        },
        body: JSON.stringify({ features: DEFAULT_FEATURES }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();

      if (data.job_id) {
        saveActiveJob(data.job_id);
        pollJob(data.job_id);
      } else {
        setProgress(100, 'Analisis selesai', true);
        setButtonState(false);
        renderResults(data.result || data);
      }
    } catch (err) {
      showError(err.message || 'Failed to fetch');
      setButtonState(false);
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    startHeaderClock();

    saveActiveJob(null);
    resetSummary();
    setProgress(0, 'Memproses data Supabase...', false);
    setButtonState(false);

    const menuBtn = document.getElementById('btn-mobile-menu');
    const nav = document.getElementById('sppg-nav');
    if (menuBtn && nav) {
      menuBtn.addEventListener('click', () => nav.classList.toggle('open'));
    }

    const runBtn = document.getElementById('btn-run-analysis');
    if (runBtn) runBtn.addEventListener('click', runAnalysis);

    const filterEl = document.getElementById('ml-detail-filter');
    if (filterEl) filterEl.addEventListener('change', applyFilter);

    initCustomFilterSelect();

    const installBtn = document.getElementById('btn-install-app');
    if (installBtn) {
      installBtn.addEventListener('click', () => {
        showToast('Aplikasi Jaga Pangan siap dipasang sebagai PWA.');
      });
    }
  });
})();
