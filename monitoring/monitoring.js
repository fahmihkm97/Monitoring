(function () {
  const PAGE_SIZE = 50;
  const AUTO_REFRESH_MS = 15000;
  const WINDOW_MS = 45 * 60 * 1000;
  const BULAN_ID = [
    'Januari', 'Februari', 'Maret', 'April', 'Mei', 'Juni',
    'Juli', 'Agustus', 'September', 'Oktober', 'November', 'Desember'
  ];

  let chartRecords = [];
  let pageRecords = [];
  let totalFiltered = 0;
  let supabaseCounts = null;
  let currentPage = 1;
  let statusFilter = 'Semua';
  let sortOrder = 'terbaru';
  let lastLiveFetchAt = Date.now();
  let liveInFlight = false;
  let riwayatSeq = 0;
  let currentDeviceStatus = null;
  let connectionLost = false;
  let viewCleared = false;

  const nowInit = new Date();
  const calState = {
    mulai: { year: nowInit.getFullYear(), month: nowInit.getMonth() },
    selesai: { year: nowInit.getFullYear(), month: nowInit.getMonth() },
  };
  const timeState = {
    'jam-mulai': { hour: '', minute: '' },
    'jam-selesai': { hour: '', minute: '' },
  };

  function isDeviceInactive() {
    return Boolean(
      currentDeviceStatus &&
      (currentDeviceStatus.state === 'standby' || currentDeviceStatus.state === 'offline')
    );
  }

  function escapeHtml(val) {
    return String(val ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatNumberId(val) {
    const num = Number(val);
    return Number.isFinite(num) ? num.toLocaleString('id-ID') : '0';
  }

  function fmtVal(val, decimals) {
    if (val === null || val === undefined || !Number.isFinite(Number(val))) {
      return '–';
    }
    return decimals === 0 ? String(Math.round(Number(val))) : Number(val).toFixed(decimals);
  }

  function parseJsonScript(id, fallback) {
    const el = document.getElementById(id);
    if (!el || !el.textContent.trim()) return fallback;
    try {
      return JSON.parse(el.textContent);
    } catch (_) {
      return fallback;
    }
  }

  function showToast(msg, variant = 'info') {
    const toast = document.getElementById('sppg-toast');
    if (!toast) return;
    toast.textContent = msg;
    toast.classList.toggle('is-error', variant === 'error');
    toast.classList.toggle('is-warn', variant === 'warn');
    toast.classList.add('show');
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => toast.classList.remove('show'), variant === 'info' ? 2600 : 3800);
  }

  function setGlobalAlert(msg) {
    const banner = document.getElementById('global-alert-banner');
    const text = document.getElementById('global-alert-text');
    if (!banner || !text) return;
    if (msg) {
      text.textContent = msg;
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }

  function setTruncationBanner(truncated, maxScanRows) {
    const banner = document.getElementById('riwayat-truncation-banner');
    if (!banner) return;
    if (truncated) {
      banner.textContent = `Pemindaian filter jam dibatasi ${formatNumberId(maxScanRows || 25000)} baris pertama sesuai urutan. Persempit rentang tanggal agar hasil lebih lengkap.`;
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }

  function setMonitoringStale(isStale) {
    const panel = document.getElementById('tab-monitoring');
    if (panel) panel.classList.toggle('is-stale', Boolean(isStale));
  }

  function updateChartTitles(isStale) {
    const suffix = isStale ? 'data terakhir' : '45 menit terakhir';
    const titles = [
      ['chart-title-temp', `Suhu ruangan, ${suffix}`],
      ['chart-title-rh', `Kelembapan, ${suffix}`],
      ['chart-title-gas', `Gas MQ-135, ${suffix}`],
      ['chart-title-dust', `Kualitas udara (Debu PM2.5), ${suffix}`],
    ];
    titles.forEach(([id, txt]) => {
      const el = document.getElementById(id);
      if (el) el.textContent = txt;
    });
  }

  function resetPeakSubtitles() {
    const subs = [
      ['temp-peak-sub', 'Puncak – °C pukul –'],
      ['rh-peak-sub', 'Puncak – % RH pukul –'],
      ['gas-peak-sub', 'Puncak – ADC pukul –'],
      ['dust-peak-sub', 'Puncak – µg/m³ pukul –'],
    ];
    subs.forEach(([id, txt]) => {
      const el = document.getElementById(id);
      if (el) el.textContent = txt;
    });
  }

  function getSensorDotClass(sensorType, val) {
    if (val === null || val === undefined || !Number.isFinite(Number(val))) {
      return 'is-muted';
    }
    const n = Number(val);
    if (sensorType === 'suhu') {
      if (n < 15.0 || n > 32.0) return 'is-danger';
      if (n < 18.0 || n > 28.0) return 'is-warn';
      return '';
    }
    if (sensorType === 'kelembapan') {
      if (n > 75.0) return 'is-danger';
      if (n > 68.0) return 'is-warn';
      return '';
    }
    if (sensorType === 'gas') {
      if (n > 2200) return 'is-danger';
      if (n > 1600) return 'is-warn';
      return '';
    }
    if (sensorType === 'debu') {
      if (n > 3.0) return 'is-danger';
      if (n > 1.5) return 'is-warn';
      return '';
    }
    return '';
  }

  function applySensorDot(id, sensorType, val) {
    const dot = document.getElementById(id);
    if (!dot) return;
    dot.classList.remove('is-warn', 'is-danger', 'is-muted');
    const cls = getSensorDotClass(sensorType, val);
    if (cls) dot.classList.add(cls);
  }

  function setMutedSensorDot(id) {
    const dot = document.getElementById(id);
    if (!dot) return;
    dot.classList.remove('is-warn', 'is-danger', 'is-muted');
    dot.classList.add('is-muted');
  }

  function setSensorDisplay(valId, unitId, textVal) {
    const elVal = document.getElementById(valId);
    const elUnit = document.getElementById(unitId);
    const safeText = textVal ?? '–';
    if (elVal) elVal.textContent = safeText;
    if (elUnit) elUnit.hidden = safeText === '–';
  }

  function updateDeviceStatusPill(deviceStatus) {
    if (!deviceStatus || typeof deviceStatus !== 'object') return;
    const pill = document.getElementById('header-status-pill');
    const dot = document.getElementById('header-status-dot');
    const text = document.getElementById('header-status-text');

    if (text && deviceStatus.label) text.textContent = deviceStatus.label;
    if (pill && deviceStatus.detail) pill.title = deviceStatus.detail;
    if (dot) {
      dot.classList.remove('is-warn', 'is-danger', 'is-muted');
      if (deviceStatus.state === 'delayed') dot.classList.add('is-warn');
      else if (deviceStatus.state === 'offline') dot.classList.add('is-danger');
      else if (deviceStatus.state === 'standby') dot.classList.add('is-muted');
    }
  }

  function markLiveConnectionError(msg) {
    connectionLost = true;
    const lastSeen = currentDeviceStatus && currentDeviceStatus.last_seen
      ? currentDeviceStatus.last_seen
      : '';
    const pillLabel = lastSeen && lastSeen !== '--.--.--'
      ? `Terputus · ${lastSeen}`
      : 'Koneksi terputus';

    setGlobalAlert(msg);
    updateDeviceStatusPill({
      state: 'offline',
      label: pillLabel,
      detail: msg,
    });
    updateStatusIndicator('Koneksi terputus', 'is-muted');
    ['dot-suhu', 'dot-kelembapan', 'dot-gas', 'dot-debu'].forEach(setMutedSensorDot);

    const bnrLabel = document.getElementById('banner-updated-label');
    const bnrTime = document.getElementById('banner-updated-time');
    if (bnrLabel && bnrTime && bnrTime.textContent.trim() && bnrTime.textContent.trim() !== '--.--.--') {
      bnrLabel.textContent = 'Data terakhir';
    }

    setMonitoringStale(true);
    updateChartTitles(true);
    if (isMonitoringTabActive()) {
      renderMonitoringVisuals();
    }
  }

  function updateStatusIndicator(status, forceVariant = null) {
    const badgeEl = document.getElementById('banner-status-badge');
    const textEl = document.getElementById('banner-status-text');
    const label = forceVariant === 'is-muted'
      ? String(status || 'Offline')
      : (['Aman', 'Waspada', 'Bahaya'].includes(status) ? status : 'Aman');

    if (textEl) textEl.textContent = label;
    if (badgeEl) {
      badgeEl.classList.remove('is-warn', 'is-danger', 'is-muted');
      if (forceVariant) {
        badgeEl.classList.add(forceVariant);
      } else {
        if (label === 'Waspada') badgeEl.classList.add('is-warn');
        if (label === 'Bahaya') badgeEl.classList.add('is-danger');
      }
    }
  }

  function updateMonitoringCards(payload) {
    if (!payload || typeof payload !== 'object') return;

    connectionLost = false;
    setMonitoringStale(false);

    if (payload.device_status) {
      currentDeviceStatus = payload.device_status;
      updateDeviceStatusPill(payload.device_status);
    }
    if (payload.updated_label) {
      const bnrLabel = document.getElementById('banner-updated-label');
      if (bnrLabel) bnrLabel.textContent = payload.updated_label;
    }
    if (payload.updated_at) {
      const bnrTime = document.getElementById('banner-updated-time');
      if (bnrTime) bnrTime.textContent = payload.updated_at;
    }

    const inactive = isDeviceInactive();
    const latest = payload.latest;
    if (latest && typeof latest === 'object') {
      if (inactive) {
        const statusLabel = currentDeviceStatus.state === 'standby'
          ? 'Nonaktif (Power OFF)'
          : 'Offline';
        updateStatusIndicator(statusLabel, 'is-muted');
        setSensorDisplay('val-suhu', 'unit-suhu', '–');
        setSensorDisplay('val-kelembapan', 'unit-kelembapan', '–');
        setSensorDisplay('val-gas', 'unit-gas', '–');
        setSensorDisplay('val-debu', 'unit-debu', '–');
        ['dot-suhu', 'dot-kelembapan', 'dot-gas', 'dot-debu'].forEach(setMutedSensorDot);
      } else {
        updateStatusIndicator(latest.status);
        setSensorDisplay('val-suhu', 'unit-suhu', latest.suhu_text ?? fmtVal(latest.suhu, 2));
        setSensorDisplay('val-kelembapan', 'unit-kelembapan', latest.kelembapan_text ?? fmtVal(latest.kelembapan, 1));
        setSensorDisplay('val-gas', 'unit-gas', latest.gas_text ?? fmtVal(latest.gas, 0));
        setSensorDisplay('val-debu', 'unit-debu', latest.debu_text ?? fmtVal(latest.debu, 3));

        applySensorDot('dot-suhu', 'suhu', latest.suhu);
        applySensorDot('dot-kelembapan', 'kelembapan', latest.kelembapan);
        applySensorDot('dot-gas', 'gas', latest.gas);
        applySensorDot('dot-debu', 'debu', latest.debu);
      }
    }

    const dpEl = document.getElementById('risk-dew-point');
    const dmEl = document.getElementById('risk-dew-margin');
    const stEl = document.getElementById('risk-stress-hours');

    if (dpEl && payload.dew_point !== undefined) {
      dpEl.textContent = payload.dew_point === '–' ? '–' : `${payload.dew_point} °C`;
    }
    if (dmEl && payload.dew_margin !== undefined) {
      dmEl.textContent = payload.dew_margin === '–' ? '–' : `${payload.dew_margin} °C`;
    }
    if (stEl && payload.stress_hours !== undefined) {
      stEl.textContent = payload.stress_hours === '–' ? '–' : `${payload.stress_hours} jam`;
    }
  }

  function loadInitialRecords() {
    const parsedChart = parseJsonScript('initial-chart-records', []);
    const parsedTable = parseJsonScript('initial-table-records', []);
    const parsedCounts = parseJsonScript('initial-counts-data', null);
    const parsedMeta = parseJsonScript('initial-meta-data', {});

    chartRecords = Array.isArray(parsedChart) ? parsedChart : [];
    pageRecords = Array.isArray(parsedTable) ? parsedTable.slice(0, PAGE_SIZE) : [];
    supabaseCounts = parsedCounts && typeof parsedCounts === 'object' ? parsedCounts : null;
    totalFiltered = supabaseCounts ? Number(supabaseCounts.total) || 0 : pageRecords.length;

    const refRec = chartRecords[0] || pageRecords[0];
    if (refRec && refRec.iso_date) {
      const parts = refRec.iso_date.split('-');
      if (parts.length === 3) {
        const y = Number(parts[0]);
        const m = Number(parts[1]) - 1;
        if (Number.isFinite(y) && Number.isFinite(m) && m >= 0 && m <= 11) {
          calState.mulai = { year: y, month: m };
          calState.selesai = { year: y, month: m };
        }
      }
    }

    if (parsedMeta && parsedMeta.deviceStatus) {
      currentDeviceStatus = parsedMeta.deviceStatus;
      updateDeviceStatusPill(parsedMeta.deviceStatus);
    }
    if (parsedMeta && parsedMeta.supabaseError) {
      markLiveConnectionError(parsedMeta.supabaseError);
      showToast(parsedMeta.supabaseError, 'error');
    }
  }

  /* ---------- Navigasi Tab ---------- */
  function isMonitoringTabActive() {
    const panel = document.getElementById('tab-monitoring');
    return Boolean(panel && panel.classList.contains('active'));
  }

  function activateTab(tabName) {
    const panels = document.querySelectorAll('.tab-panel');
    const buttons = document.querySelectorAll('.nav-tab[data-tab]');
    panels.forEach((p) => p.classList.toggle('active', p.id === `tab-${tabName}`));
    buttons.forEach((b) => b.classList.toggle('active', b.dataset.tab === tabName));

    const nav = document.getElementById('sppg-nav');
    if (nav) nav.classList.remove('open');

    if (tabName === 'monitoring') {
      renderMonitoringVisuals();
      if (Date.now() - lastLiveFetchAt > AUTO_REFRESH_MS) {
        fetchLiveMonitoring();
      }
    } else if (tabName === 'riwayat') {
      renderRiwayat();
    }
  }

  function initNavigation() {
    document.querySelectorAll('.nav-tab[data-tab]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const tab = btn.dataset.tab;
        history.replaceState(null, '', `#${tab}`);
        activateTab(tab);
      });
    });

    const menuBtn = document.getElementById('btn-mobile-menu');
    const nav = document.getElementById('sppg-nav');
    if (menuBtn && nav) {
      menuBtn.addEventListener('click', () => nav.classList.toggle('open'));
    }

    const hash = window.location.hash.replace('#', '');
    if (['monitoring', 'riwayat'].includes(hash)) {
      activateTab(hash);
    }
  }

  /* ---------- SVG Sparkline & Grafik ---------- */
  function renderSparkline(containerId, rawValues) {
    const box = document.getElementById(containerId);
    if (!box) return;
    const values = rawValues.filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v))).map(Number);
    if (!values.length) {
      box.innerHTML = '';
      return;
    }

    const w = 240;
    const h = 44;
    const min = Math.min(...values);
    const max = Math.max(...values);
    const span = max - min || 1;

    const pts = values.map((v, i) => {
      const x = values.length === 1 ? w / 2 : (i / (values.length - 1)) * w;
      const y = h - 6 - ((v - min) / span) * (h - 14);
      return [x, y];
    });

    if (pts.length === 1) {
      box.innerHTML = `
        <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
          <circle cx="${pts[0][0].toFixed(1)}" cy="${pts[0][1].toFixed(1)}" r="3" fill="#1557e0"></circle>
        </svg>
      `;
      return;
    }

    const lineD = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');
    const areaD = `${lineD} L${w},${h} L0,${h} Z`;

    box.innerHTML = `
      <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
        <path d="${areaD}" fill="rgba(21, 87, 224, 0.14)"></path>
        <path d="${lineD}" fill="none" stroke="#1557e0" stroke-width="2" stroke-linecap="round"></path>
      </svg>
    `;
  }

  function buildLineChartSVG(containerId, seriesList, labels, yMinOverride, yMaxOverride, customW = 640, customH = 210) {
    const el = document.getElementById(containerId);
    if (!el) return;

    const allVals = seriesList
      .flatMap((s) => s.data)
      .filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v)))
      .map(Number);

    if (!labels.length || !allVals.length) {
      el.innerHTML = '<div class="chart-empty">Belum ada data pada rentang 45 menit terakhir.</div>';
      return;
    }

    const W = customW;
    const H = customH;
    const padL = 44;
    const padR = 16;
    const padT = 14;
    const padB = 28;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const dataMin = Math.min(...allVals);
    const dataMax = Math.max(...allVals);
    const rawMin = yMinOverride !== undefined ? Math.min(yMinOverride, dataMin) : dataMin;
    const rawMax = yMaxOverride !== undefined ? Math.max(yMaxOverride, dataMax) : dataMax;
    const span = rawMax - rawMin || 1;

    let gridSvg = '';
    for (let i = 0; i <= 4; i++) {
      const y = padT + (plotH * i) / 4;
      const val = rawMax - (span * i) / 4;
      const labelTxt = span <= 10 ? val.toFixed(1) : String(Math.round(val));
      gridSvg += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#e7edf7" stroke-width="1"/>`;
      gridSvg += `<text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#5b677e">${labelTxt}</text>`;
    }

    const xStep = Math.max(1, Math.ceil(Math.max(1, labels.length - 1) / 6));
    let xLabelsSvg = '';
    labels.forEach((lbl, idx) => {
      if (idx % xStep === 0 || idx === labels.length - 1) {
        const x = labels.length === 1
          ? padL + plotW / 2
          : padL + (idx / (labels.length - 1)) * plotW;
        xLabelsSvg += `<text x="${x.toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="10.5" fill="#5b677e">${escapeHtml(lbl)}</text>`;
      }
    });

    const pathsSvg = seriesList
      .map((s) => {
        let d = '';
        let started = false;
        let validCount = 0;
        let lastPt = null;

        s.data.forEach((rawV, idx) => {
          if (rawV === null || rawV === undefined || !Number.isFinite(Number(rawV))) {
            started = false;
            return;
          }
          const v = Number(rawV);
          const x = s.data.length === 1
            ? padL + plotW / 2
            : padL + (idx / (s.data.length - 1)) * plotW;
          const y = padT + plotH - ((v - rawMin) / span) * plotH;
          d += `${started ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)} `;
          started = true;
          validCount += 1;
          lastPt = [x, y];
        });

        if (validCount === 1 && lastPt) {
          return `<circle cx="${lastPt[0].toFixed(1)}" cy="${lastPt[1].toFixed(1)}" r="3.5" fill="${s.color}"/>`;
        }
        return d ? `<path d="${d.trim()}" fill="none" stroke="${s.color}" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>` : '';
      })
      .join('');

    el.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}">
        ${gridSvg}
        ${xLabelsSvg}
        ${pathsSvg}
      </svg>
    `;
  }

  function findPeak(rows, key) {
    let peak = null;
    for (let i = 0; i < rows.length; i++) {
      const val = rows[i][key];
      if (val === null || val === undefined || !Number.isFinite(Number(val))) continue;
      if (!peak || Number(val) > Number(peak[key])) {
        peak = rows[i];
      }
    }
    return peak;
  }

  function renderMonitoringVisuals() {
    const inactive = isDeviceInactive();
    const isStale = inactive || connectionLost;
    updateChartTitles(isStale);

    if (connectionLost) {
      updateStatusIndicator('Koneksi terputus', 'is-muted');
      setMonitoringStale(true);
    } else if (inactive) {
      const statusLabel = currentDeviceStatus.state === 'standby'
        ? 'Nonaktif (Power OFF)'
        : 'Offline';
      updateStatusIndicator(statusLabel, 'is-muted');
      ['spark-suhu', 'spark-kelembapan', 'spark-gas', 'spark-debu'].forEach((id) => renderSparkline(id, []));
    } else {
      setMonitoringStale(false);
      if (chartRecords.length) {
        updateStatusIndicator(chartRecords[0].status);
      }
      const recent12 = chartRecords.slice(0, 12).reverse();
      renderSparkline('spark-suhu', recent12.map((r) => r.suhu));
      renderSparkline('spark-kelembapan', recent12.map((r) => r.kelembapan));
      renderSparkline('spark-gas', recent12.map((r) => r.gas));
      renderSparkline('spark-debu', recent12.map((r) => r.debu));
    }

    if (!chartRecords.length) {
      resetPeakSubtitles();
      buildLineChartSVG('chart-temp', [{ color: '#1557e0', data: [] }], [], 15, 35);
      buildLineChartSVG('chart-rh', [{ color: '#0b6b4b', data: [] }], [], 30, 95);
      buildLineChartSVG('chart-gas', [{ color: '#9a5b00', data: [] }], [], 0, 2400);
      buildLineChartSVG('chart-air-quality', [{ color: '#b42318', data: [] }], [], 0, 5, 1080, 200);
      return;
    }

    const latestTs = Number(chartRecords[0].ts_ms) || 0;
    const cutoffTs = latestTs - WINDOW_MS;
    const windowAsc = (
      latestTs > 0
        ? chartRecords.filter((r) => Number(r.ts_ms) >= cutoffTs)
        : chartRecords.slice()
    ).reverse();

    const labels = windowAsc.map((r) => r.time_short);
    const rangeTxt = windowAsc.length > 1
      ? ` (${windowAsc[0].time_short}–${windowAsc[windowAsc.length - 1].time_short})`
      : '';
    const staleSuffix = connectionLost
      ? ' · koneksi terputus'
      : (inactive ? ' · data terakhir' : '');

    const peakTemp = findPeak(windowAsc, 'suhu');
    const tempPeakEl = document.getElementById('temp-peak-sub');
    if (tempPeakEl) {
      tempPeakEl.textContent = peakTemp
        ? `Puncak ${fmtVal(peakTemp.suhu, 2)} °C pukul ${peakTemp.time_short}${rangeTxt}${staleSuffix}`
        : 'Puncak – °C pukul –';
    }
    buildLineChartSVG('chart-temp', [{ color: '#1557e0', data: windowAsc.map((r) => r.suhu) }], labels, 15, 35);

    const peakRh = findPeak(windowAsc, 'kelembapan');
    const rhPeakEl = document.getElementById('rh-peak-sub');
    if (rhPeakEl) {
      rhPeakEl.textContent = peakRh
        ? `Puncak ${fmtVal(peakRh.kelembapan, 1)} % RH pukul ${peakRh.time_short}${rangeTxt}${staleSuffix}`
        : 'Puncak – % RH pukul –';
    }
    buildLineChartSVG('chart-rh', [{ color: '#0b6b4b', data: windowAsc.map((r) => r.kelembapan) }], labels, 30, 95);

    const peakGas = findPeak(windowAsc, 'gas');
    const gasPeakEl = document.getElementById('gas-peak-sub');
    if (gasPeakEl) {
      gasPeakEl.textContent = peakGas
        ? `Puncak ${fmtVal(peakGas.gas, 0)} ADC pukul ${peakGas.time_short}${rangeTxt}${staleSuffix}`
        : 'Puncak – ADC pukul –';
    }
    buildLineChartSVG('chart-gas', [{ color: '#9a5b00', data: windowAsc.map((r) => r.gas) }], labels, 0, 2400);

    const peakDust = findPeak(windowAsc, 'debu');
    const dustPeakEl = document.getElementById('dust-peak-sub');
    if (dustPeakEl) {
      dustPeakEl.textContent = peakDust
        ? `Puncak ${fmtVal(peakDust.debu, 3)} µg/m³ pukul ${peakDust.time_short}${rangeTxt}${staleSuffix}`
        : 'Puncak – µg/m³ pukul –';
    }
    buildLineChartSVG('chart-air-quality', [{ color: '#b42318', data: windowAsc.map((r) => r.debu) }], labels, 0, 5, 1080, 200);
  }

  /* ---------- Auto-Refresh Tab Monitoring ---------- */
  async function fetchLiveMonitoring() {
    if (liveInFlight) return;
    liveInFlight = true;
    try {
      const res = await fetch(`${window.SPPG_CONFIG.apiDataUrl}?mode=monitoring`, {
        cache: 'no-store',
      });
      let data = null;
      try {
        data = await res.json();
      } catch (_) {
        data = null;
      }

      if (!res.ok || !data) {
        const errMsg = (data && data.error)
          ? data.error
          : `Gagal memperbarui data live (HTTP ${res.status}).`;
        markLiveConnectionError(errMsg);
        return;
      }

      lastLiveFetchAt = Date.now();
      setGlobalAlert('');
      if (Array.isArray(data.chart_records)) {
        chartRecords = data.chart_records;
      }
      updateMonitoringCards(data);
      if (isMonitoringTabActive()) {
        renderMonitoringVisuals();
      }
    } catch (_) {
      markLiveConnectionError('Koneksi internet atau server terputus. Pembaruan otomatis tertunda.');
    } finally {
      liveInFlight = false;
    }
  }

  /* ---------- Sinkronisasi Supabase Tab Riwayat Data ---------- */
  async function fetchRiwayatPage(page = 1, options = {}) {
    const showFeedback = Boolean(options.showFeedback);
    const includeCounts = Boolean(options.includeCounts);
    const refreshBtn = options.triggerBtn || null;
    const seq = ++riwayatSeq;

    const tanggalMulai = document.getElementById('dl-tanggal-mulai').value;
    const tanggalSelesai = document.getElementById('dl-tanggal-selesai').value;
    const jamMulai = document.getElementById('dl-jam-mulai').value;
    const jamSelesai = document.getElementById('dl-jam-selesai').value;

    const params = new URLSearchParams({
      mode: 'riwayat',
      page: String(page),
      page_size: String(PAGE_SIZE),
      status: statusFilter,
      urutan: sortOrder,
    });
    if (tanggalMulai) params.set('tanggal_mulai', tanggalMulai);
    if (tanggalSelesai) params.set('tanggal_selesai', tanggalSelesai);
    if (jamMulai) params.set('jam_mulai', jamMulai);
    if (jamSelesai) params.set('jam_selesai', jamSelesai);
    if (includeCounts) params.set('include_counts', '1');

    if (refreshBtn) refreshBtn.disabled = true;

    try {
      const res = await fetch(`${window.SPPG_CONFIG.apiDataUrl}?${params.toString()}`, {
        cache: 'no-store',
      });
      let data = null;
      try {
        data = await res.json();
      } catch (_) {
        data = null;
      }
      if (seq !== riwayatSeq) return;

      if (!res.ok || !data) {
        showToast((data && data.error) || `Gagal memuat data dari Supabase (HTTP ${res.status}).`, 'error');
        return;
      }

      viewCleared = false;
      pageRecords = Array.isArray(data.records) ? data.records : [];
      currentPage = Number(data.page) || page;
      totalFiltered = Number.isFinite(Number(data.total_filtered))
        ? Number(data.total_filtered)
        : pageRecords.length;

      if (data.counts && typeof data.counts === 'object') {
        supabaseCounts = data.counts;
      }

      setTruncationBanner(Boolean(data.truncated), data.max_scan_rows);
      renderRiwayat();
      if (showFeedback) {
        showToast('Data Supabase berhasil dimuat.');
      }
    } catch (_) {
      if (seq !== riwayatSeq) return;
      showToast('Gagal terhubung ke server Supabase.', 'error');
    } finally {
      if (refreshBtn) refreshBtn.disabled = false;
    }
  }

  /* ---------- Custom Pickers ---------- */
  function closeAllPickers(exceptId = null) {
    document.querySelectorAll('.sppg-picker').forEach((el) => {
      if (el.id !== exceptId) {
        el.classList.remove('open');
        const btn = el.querySelector('.picker-trigger');
        if (btn) btn.setAttribute('aria-expanded', 'false');
      }
    });
  }

  function setDateValue(role, isoStr, fetchFromServer = true) {
    const hidden = document.getElementById(`dl-tanggal-${role}`);
    const display = document.getElementById(`display-tanggal-${role}`);
    hidden.value = isoStr;
    if (!isoStr) {
      display.textContent = 'Pilih tanggal';
      display.classList.add('is-placeholder');
    } else {
      const [y, m, d] = isoStr.split('-');
      display.textContent = `${d}/${m}/${y}`;
      display.classList.remove('is-placeholder');
      calState[role].year = Number(y);
      calState[role].month = Number(m) - 1;
    }
    renderCalendar(role);
    currentPage = 1;

    if (fetchFromServer) {
      const startIso = document.getElementById('dl-tanggal-mulai').value;
      const endIso = document.getElementById('dl-tanggal-selesai').value;
      if (startIso && endIso && startIso > endIso) {
        showToast('Tanggal mulai melewati tanggal selesai. Periksa kembali rentang tanggal.', 'warn');
      }
      fetchRiwayatPage(1, { includeCounts: true });
    }
  }

  function renderCalendar(role) {
    const titleEl = document.getElementById(`cal-month-title-${role}`);
    const gridEl = document.getElementById(`cal-days-grid-${role}`);
    if (!titleEl || !gridEl) return;

    const { year, month } = calState[role];
    titleEl.textContent = `${BULAN_ID[month]} ${year}`;
    const firstDay = new Date(year, month, 1).getDay();
    const daysInMonth = new Date(year, month + 1, 0).getDate();
    const selectedIso = document.getElementById(`dl-tanggal-${role}`).value;

    const now = new Date();
    const todayIso = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;

    let html = '';
    for (let i = 0; i < firstDay; i++) {
      html += '<button type="button" class="cal-day-btn is-empty" disabled></button>';
    }
    for (let day = 1; day <= daysInMonth; day++) {
      const iso = `${year}-${String(month + 1).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
      const cls = [
        'cal-day-btn',
        iso === todayIso ? 'is-today' : '',
        iso === selectedIso ? 'is-selected' : '',
      ].filter(Boolean).join(' ');
      html += `<button type="button" class="${cls}" data-iso="${iso}">${day}</button>`;
    }
    gridEl.innerHTML = html;

    gridEl.querySelectorAll('.cal-day-btn[data-iso]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        setDateValue(role, btn.dataset.iso, true);
        closeAllPickers();
      });
    });
  }

  function setTimeValue(targetKey, hour, minute, fetchFromServer = true) {
    timeState[targetKey] = { hour, minute };
    const hidden = document.getElementById(`dl-${targetKey}`);
    const display = document.getElementById(`display-${targetKey}`);

    if (!hour && !minute) {
      hidden.value = '';
      display.textContent = '--:--';
      display.classList.add('is-placeholder');
    } else {
      const hh = hour || '00';
      const mm = minute || '00';
      timeState[targetKey] = { hour: hh, minute: mm };
      hidden.value = `${hh}:${mm}`;
      display.textContent = `${hh}:${mm}`;
      display.classList.remove('is-placeholder');
    }

    document.querySelectorAll(`.time-list[data-target="${targetKey}"]`).forEach((list) => {
      const unit = list.dataset.unit;
      const activeVal = timeState[targetKey][unit];
      list.querySelectorAll('.time-item-btn').forEach((b) => {
        b.classList.toggle('active', b.dataset.val === activeVal);
      });
    });

    currentPage = 1;
    if (fetchFromServer) {
      fetchRiwayatPage(1, { includeCounts: true });
    }
  }

  function initCustomPickers() {
    document.querySelectorAll('.sppg-picker').forEach((picker) => {
      const trigger = picker.querySelector('.picker-trigger');
      const popover = picker.querySelector('.picker-popover');

      trigger.addEventListener('click', (e) => {
        e.stopPropagation();
        const isOpen = picker.classList.contains('open');
        closeAllPickers();
        if (!isOpen) {
          picker.classList.add('open');
          trigger.setAttribute('aria-expanded', 'true');
        }
      });

      if (popover) {
        popover.addEventListener('click', (e) => e.stopPropagation());
      }
    });

    document.addEventListener('click', () => closeAllPickers());
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') closeAllPickers();
    });

    ['mulai', 'selesai'].forEach((role) => {
      renderCalendar(role);

      document.getElementById(`cal-prev-month-${role}`).addEventListener('click', () => {
        calState[role].month -= 1;
        if (calState[role].month < 0) {
          calState[role].month = 11;
          calState[role].year -= 1;
        }
        renderCalendar(role);
      });

      document.getElementById(`cal-next-month-${role}`).addEventListener('click', () => {
        calState[role].month += 1;
        if (calState[role].month > 11) {
          calState[role].month = 0;
          calState[role].year += 1;
        }
        renderCalendar(role);
      });

      document.getElementById(`cal-clear-btn-${role}`).addEventListener('click', () => {
        setDateValue(role, '', true);
        closeAllPickers();
      });

      document.getElementById(`cal-today-btn-${role}`).addEventListener('click', () => {
        const now = new Date();
        const iso = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
        setDateValue(role, iso, true);
        closeAllPickers();
      });
    });

    document.querySelectorAll('.time-list').forEach((list) => {
      const target = list.dataset.target;
      const unit = list.dataset.unit;
      const max = unit === 'hour' ? 23 : 55;
      const step = unit === 'hour' ? 1 : 5;
      let items = '';
      for (let v = 0; v <= max; v += step) {
        const str = String(v).padStart(2, '0');
        items += `<button type="button" class="time-item-btn" data-val="${str}">${str}</button>`;
      }
      list.innerHTML = items;

      list.querySelectorAll('.time-item-btn').forEach((btn) => {
        btn.addEventListener('click', () => {
          const cur = timeState[target];
          if (unit === 'hour') {
            setTimeValue(target, btn.dataset.val, cur.minute, true);
          } else {
            setTimeValue(target, cur.hour, btn.dataset.val, true);
          }
        });
      });
    });

    document.querySelectorAll('[data-clear-time]').forEach((btn) => {
      btn.addEventListener('click', () => {
        setTimeValue(btn.dataset.clearTime, '', '', true);
        closeAllPickers();
      });
    });

    document.querySelectorAll('[data-close-popover]').forEach((btn) => {
      btn.addEventListener('click', () => closeAllPickers());
    });

    document.querySelectorAll('#popover-status .dropdown-option').forEach((opt) => {
      opt.addEventListener('click', () => {
        const val = opt.dataset.statusVal;
        statusFilter = val;
        document.querySelectorAll('#popover-status .dropdown-option').forEach((o) => o.classList.remove('active'));
        opt.classList.add('active');

        const dotClass =
          val === 'Aman' ? 'is-aman' : val === 'Waspada' ? 'is-waspada' : val === 'Bahaya' ? 'is-bahaya' : 'is-all';
        const text = val === 'Semua' ? 'Semua status' : escapeHtml(val);
        document.getElementById('display-status').innerHTML = `<span class="status-dot-sm ${dotClass}"></span> ${text}`;

        closeAllPickers();
        fetchRiwayatPage(1, { includeCounts: true });
      });
    });

    document.querySelectorAll('#popover-order .dropdown-option').forEach((opt) => {
      opt.addEventListener('click', () => {
        const val = opt.dataset.orderVal;
        sortOrder = val;
        document.querySelectorAll('#popover-order .dropdown-option').forEach((o) => o.classList.remove('active'));
        opt.classList.add('active');
        document.getElementById('display-order').textContent = val === 'terbaru' ? 'Terbaru dulu' : 'Terlama dulu';

        closeAllPickers();
        fetchRiwayatPage(1, { includeCounts: false });
      });
    });
  }

  function updateSummaryCounts() {
    if (supabaseCounts) {
      document.getElementById('count-total').textContent = formatNumberId(supabaseCounts.total);
      document.getElementById('count-aman').textContent = formatNumberId(supabaseCounts.aman);
      document.getElementById('count-waspada').textContent = formatNumberId(supabaseCounts.waspada);
      document.getElementById('count-bahaya').textContent = formatNumberId(supabaseCounts.bahaya);
      return;
    }

    document.getElementById('count-total').textContent = '–';
    document.getElementById('count-aman').textContent = '–';
    document.getElementById('count-waspada').textContent = '–';
    document.getElementById('count-bahaya').textContent = '–';
  }

  function buildPageItems(current, totalPages) {
    if (totalPages <= 5) {
      return Array.from({ length: totalPages }, (_, i) => i + 1);
    }
    if (current <= 3) {
      return [1, 2, 3, '...', totalPages];
    }
    if (current >= totalPages - 2) {
      return [1, '...', totalPages - 2, totalPages - 1, totalPages];
    }
    return [1, '...', current - 1, current, current + 1, '...', totalPages];
  }

  function renderRiwayat() {
    updateSummaryCounts();
    document.getElementById('dl-row-count').textContent = totalFiltered
      ? `Total ${formatNumberId(totalFiltered)} baris di Supabase · ${PAGE_SIZE} baris per halaman`
      : supabaseCounts
        ? 'Tidak ada data yang cocok dengan filter.'
        : 'Memuat data Supabase...';

    const totalPages = Math.max(1, Math.ceil(totalFiltered / PAGE_SIZE));
    if (currentPage > totalPages) currentPage = totalPages;

    const startIdx = (currentPage - 1) * PAGE_SIZE;
    const tbody = document.getElementById('data-table-body');

    if (viewCleared) {
      tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;color:#5b677e;padding:24px;">Tampilan halaman ini dibersihkan. Klik "Muat Ulang" untuk menampilkan data kembali (data di Supabase tidak terhapus).</td></tr>';
    } else if (!pageRecords.length) {
      tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;color:#5b677e;padding:24px;">Tidak ada data yang cocok dengan filter.</td></tr>';
    } else {
      tbody.innerHTML = pageRecords
        .map((r, i) => {
          const safeStatus = ['Aman', 'Waspada', 'Bahaya'].includes(r.status) ? r.status : 'Aman';
          const badgeClass =
            safeStatus === 'Bahaya' ? 'badge-bahaya' : safeStatus === 'Waspada' ? 'badge-waspada' : 'badge-aman';
          return `
            <tr>
              <td>${formatNumberId(startIdx + i + 1)}</td>
              <td>${escapeHtml(r.timestamp)}</td>
              <td>${fmtVal(r.suhu, 2)}</td>
              <td>${fmtVal(r.kelembapan, 1)}</td>
              <td>${fmtVal(r.gas, 0)}</td>
              <td>${fmtVal(r.debu, 3)}</td>
              <td><span class="badge ${badgeClass}">${escapeHtml(safeStatus)}</span></td>
            </tr>
          `;
        })
        .join('');
    }

    if (viewCleared) {
      document.getElementById('pagination-info').textContent = 'Tampilan dibersihkan (data Supabase tetap tersimpan)';
    } else {
      const fromNum = totalFiltered ? startIdx + 1 : 0;
      const toNum = Math.min(startIdx + pageRecords.length, totalFiltered);
      document.getElementById('pagination-info').textContent = totalFiltered
        ? `Menampilkan ${formatNumberId(fromNum)}–${formatNumberId(toNum)} dari ${formatNumberId(totalFiltered)} data (${PAGE_SIZE}/halaman)`
        : 'Menampilkan 0–0 dari 0 data';
    }

    const pageItems = buildPageItems(currentPage, totalPages);
    const pageButtonsHtml = pageItems
      .map((item) => {
        if (item === '...') {
          return '<span class="page-dots">&hellip;</span>';
        }
        const activeClass = item === currentPage ? ' active' : '';
        return `<button type="button" class="page-btn${activeClass}" data-page="${item}">${formatNumberId(item)}</button>`;
      })
      .join('');

    const controls = document.getElementById('pagination-controls');
    controls.innerHTML = `
      <button type="button" class="page-btn" data-page="${currentPage - 1}" aria-label="Halaman sebelumnya" ${currentPage <= 1 ? 'disabled' : ''}>
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <polyline points="15 18 9 12 15 6"></polyline>
        </svg>
      </button>
      ${pageButtonsHtml}
      <button type="button" class="page-btn" data-page="${currentPage + 1}" aria-label="Halaman berikutnya" ${currentPage >= totalPages ? 'disabled' : ''}>
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <polyline points="9 18 15 12 9 6"></polyline>
        </svg>
      </button>
    `;

    controls.querySelectorAll('.page-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const target = Number(btn.dataset.page);
        if (target >= 1 && target <= totalPages && target !== currentPage) {
          fetchRiwayatPage(target, { includeCounts: false });
        }
      });
    });
  }

  async function handleDownloadCsv() {
    const btn = document.getElementById('btn-download-csv');
    const labelSpan = btn ? btn.querySelector('span') : null;
    const origLabel = labelSpan ? labelSpan.textContent : 'Download CSV';

    const params = new URLSearchParams({
      status: statusFilter,
      tanggal_mulai: document.getElementById('dl-tanggal-mulai').value,
      tanggal_selesai: document.getElementById('dl-tanggal-selesai').value,
      jam_mulai: document.getElementById('dl-jam-mulai').value,
      jam_selesai: document.getElementById('dl-jam-selesai').value,
      urutan: sortOrder,
    });

    if (btn) btn.disabled = true;
    if (labelSpan) labelSpan.textContent = 'Mengunduh...';

    try {
      const res = await fetch(`${window.SPPG_CONFIG.downloadCsvUrl}?${params.toString()}`);
      if (!res.ok) {
        const errText = (await res.text()).trim();
        showToast(errText || 'Gagal mengunduh CSV dari Supabase.', 'error');
        return;
      }

      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'riwayat_sppg.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);

      const truncated = res.headers.get('X-SPPG-Truncated') === 'true';
      const maxRows = res.headers.get('X-SPPG-Max-Rows') || '50000';
      if (truncated) {
        showToast(
          `CSV diunduh (dibatasi ${formatNumberId(maxRows)} baris). Persempit tanggal untuk mengunduh sisanya.`,
          'warn'
        );
      } else {
        showToast('CSV berhasil diunduh.');
      }
    } catch (_) {
      showToast('Gagal mengunduh CSV. Periksa koneksi jaringan.', 'error');
    } finally {
      if (btn) btn.disabled = false;
      if (labelSpan) labelSpan.textContent = origLabel;
    }
  }

  function initRiwayatControls() {
    document.getElementById('btn-reset-filter').addEventListener('click', () => {
      setDateValue('mulai', '', false);
      setDateValue('selesai', '', false);
      setTimeValue('jam-mulai', '', '', false);
      setTimeValue('jam-selesai', '', '', false);

      statusFilter = 'Semua';
      document.querySelectorAll('#popover-status .dropdown-option').forEach((o) => {
        o.classList.toggle('active', o.dataset.statusVal === 'Semua');
      });
      document.getElementById('display-status').innerHTML = '<span class="status-dot-sm is-all"></span> Semua status';

      sortOrder = 'terbaru';
      document.querySelectorAll('#popover-order .dropdown-option').forEach((o) => {
        o.classList.toggle('active', o.dataset.orderVal === 'terbaru');
      });
      document.getElementById('display-order').textContent = 'Terbaru dulu';

      fetchRiwayatPage(1, { includeCounts: true });
      showToast('Filter berhasil direset.');
    });

    document.getElementById('btn-download-csv').addEventListener('click', handleDownloadCsv);

    document.getElementById('btn-clear-filtered').addEventListener('click', () => {
      viewCleared = true;
      pageRecords = [];
      renderRiwayat();
      showToast('Tampilan halaman dibersihkan. Data di Supabase tidak terhapus.');
    });

    const refreshBtn = document.getElementById('btn-refresh-data');
    refreshBtn.addEventListener('click', () => {
      fetchRiwayatPage(currentPage, {
        showFeedback: true,
        includeCounts: true,
        triggerBtn: refreshBtn,
      });
    });
  }

  /* ---------- PWA (Service Worker & Instal Aplikasi) ---------- */
  let deferredInstallPrompt = null;

  function isStandaloneMode() {
    return (
      window.matchMedia('(display-mode: standalone)').matches ||
      window.navigator.standalone === true
    );
  }

  function initPwa() {
    const installBtn = document.getElementById('btn-install-app');
    const isIos =
      /iphone|ipad|ipod/i.test(navigator.userAgent) ||
      (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

    if (isStandaloneMode() && installBtn) {
      installBtn.hidden = true;
    }

    if (
      'serviceWorker' in navigator &&
      window.isSecureContext &&
      window.SPPG_CONFIG &&
      window.SPPG_CONFIG.swUrl
    ) {
      navigator.serviceWorker
        .register(window.SPPG_CONFIG.swUrl, { scope: '/' })
        .catch((err) => {
          console.warn('Registrasi Service Worker gagal:', err);
        });
    }

    window.addEventListener('beforeinstallprompt', (e) => {
      e.preventDefault();
      deferredInstallPrompt = e;
      if (installBtn && !isStandaloneMode()) {
        installBtn.hidden = false;
      }
    });

    window.addEventListener('appinstalled', () => {
      deferredInstallPrompt = null;
      if (installBtn) installBtn.hidden = true;
      showToast('Aplikasi Jaga Pangan berhasil dipasang.');
    });

    if (!installBtn) return;

    installBtn.addEventListener('click', async () => {
      if (isStandaloneMode()) {
        showToast('Aplikasi Jaga Pangan sudah terpasang.');
        return;
      }

      if (deferredInstallPrompt) {
        const promptEvent = deferredInstallPrompt;
        deferredInstallPrompt = null;
        try {
          await promptEvent.prompt();
          const choice = await promptEvent.userChoice;
          if (choice && choice.outcome === 'accepted') {
            showToast('Pemasangan Jaga Pangan dimulai...');
          } else {
            showToast('Pemasangan dibatalkan.', 'warn');
          }
        } catch (err) {
          console.warn('Dialog instalasi gagal dibuka:', err);
          showToast('Dialog instalasi gagal dibuka. Coba lewat menu browser.', 'warn');
        }
        return;
      }

      if (isIos) {
        showToast('Di Safari iOS: ketuk ikon Bagikan lalu pilih "Tambahkan ke Layar Utama".');
        return;
      }

      if (!window.isSecureContext) {
        showToast('Instalasi PWA memerlukan HTTPS atau localhost/127.0.0.1.', 'warn');
        return;
      }

      showToast(
        'Dialog instalasi otomatis belum tersedia. Buka menu browser lalu pilih "Instal aplikasi" atau "Tambahkan ke layar utama".',
        'warn'
      );
    });
  }

  /* ---------- Init ---------- */
  document.addEventListener('DOMContentLoaded', () => {
    loadInitialRecords();
    initNavigation();
    initCustomPickers();
    renderMonitoringVisuals();
    renderRiwayat();
    initRiwayatControls();

    if (!supabaseCounts || (!pageRecords.length && totalFiltered > 0)) {
      fetchRiwayatPage(1, { includeCounts: true });
    }

    setInterval(() => {
      if (document.visibilityState === 'visible' && isMonitoringTabActive()) {
        fetchLiveMonitoring();
      }
    }, AUTO_REFRESH_MS);

    document.addEventListener('visibilitychange', () => {
      if (
        document.visibilityState === 'visible' &&
        isMonitoringTabActive() &&
        Date.now() - lastLiveFetchAt > AUTO_REFRESH_MS
      ) {
        fetchLiveMonitoring();
      }
    });

    window.addEventListener('offline', () => {
      markLiveConnectionError('Perangkat sedang offline. Menunggu koneksi internet kembali...');
    });

    window.addEventListener('online', () => {
      if (isMonitoringTabActive()) {
        fetchLiveMonitoring();
      }
    });

    initPwa();
  });
})();
