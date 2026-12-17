(function () {
  const PAGE_SIZE = 50;
  const BULAN_ID = [
    'Januari', 'Februari', 'Maret', 'April', 'Mei', 'Juni',
    'Juli', 'Agustus', 'September', 'Oktober', 'November', 'Desember'
  ];

  let monitoringRecords = [];
  let pageRecords = [];
  let totalFiltered = 0;
  let supabaseCounts = null;
  let currentPage = 1;
  let statusFilter = 'Semua';
  let sortOrder = 'terbaru';

  const calState = {
    mulai: { year: 2026, month: 11 },
    selesai: { year: 2026, month: 11 },
  };
  const timeState = {
    'jam-mulai': { hour: '', minute: '' },
    'jam-selesai': { hour: '', minute: '' },
  };

  function formatNumberId(val) {
    const num = Number(val);
    return Number.isFinite(num) ? num.toLocaleString('id-ID') : '0';
  }

  function updateLiveClock() {
    const el = document.getElementById('header-status-text');
    if (!el) return;
    const now = new Date();
    const hh = String(now.getHours()).padStart(2, '0');
    const mm = String(now.getMinutes()).padStart(2, '0');
    const ss = String(now.getSeconds()).padStart(2, '0');
    el.textContent = `${hh}.${mm}.${ss}`;
  }

  function loadInitialRecords() {
    const el = document.getElementById('initial-records-data');
    if (el && el.textContent.trim()) {
      try {
        monitoringRecords = JSON.parse(el.textContent);
      } catch (err) {
        monitoringRecords = [];
      }
    }

    const countsEl = document.getElementById('initial-counts-data');
    if (countsEl && countsEl.textContent.trim()) {
      try {
        const parsed = JSON.parse(countsEl.textContent);
        if (parsed && typeof parsed === 'object') {
          supabaseCounts = parsed;
        }
      } catch (err) {
        supabaseCounts = null;
      }
    }

    pageRecords = monitoringRecords.slice(0, PAGE_SIZE);
    totalFiltered = supabaseCounts ? Number(supabaseCounts.total) || 0 : 0;

    if (monitoringRecords.length && monitoringRecords[0].iso_date) {
      const parts = monitoringRecords[0].iso_date.split('-');
      if (parts.length === 3) {
        const y = Number(parts[0]);
        const m = Number(parts[1]) - 1;
        calState.mulai = { year: y, month: m };
        calState.selesai = { year: y, month: m };
      }
    }
    if (window.SPPG_CONFIG && window.SPPG_CONFIG.supabaseError) {
      showToast(window.SPPG_CONFIG.supabaseError);
    }
  }

  function showToast(msg) {
    const toast = document.getElementById('sppg-toast');
    if (!toast) return;
    toast.textContent = msg;
    toast.classList.add('show');
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => toast.classList.remove('show'), 2600);
  }

  function updateStatusIndicator(status) {
    const label = ['Aman', 'Waspada', 'Bahaya'].includes(status) ? status : 'Aman';
    const badgeEl = document.getElementById('banner-status-badge');
    const textEl = document.getElementById('banner-status-text');

    if (textEl) textEl.textContent = label;
    if (badgeEl) {
      badgeEl.classList.remove('is-warn', 'is-danger');
      if (label === 'Waspada') badgeEl.classList.add('is-warn');
      if (label === 'Bahaya') badgeEl.classList.add('is-danger');
    }

    const headerDot = document.getElementById('header-status-dot');
    if (headerDot) headerDot.classList.remove('is-warn', 'is-danger');
  }

  /* ---------- Navigasi Tab ---------- */
  function activateTab(tabName) {
    const panels = document.querySelectorAll('.tab-panel');
    const buttons = document.querySelectorAll('.nav-tab[data-tab]');
    panels.forEach((p) => p.classList.toggle('active', p.id === `tab-${tabName}`));
    buttons.forEach((b) => b.classList.toggle('active', b.dataset.tab === tabName));

    const nav = document.getElementById('sppg-nav');
    if (nav) nav.classList.remove('open');

    if (tabName === 'monitoring') {
      renderMonitoringVisuals();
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
  function renderSparkline(containerId, values) {
    const box = document.getElementById(containerId);
    if (!box || !values.length) return;

    const w = 240;
    const h = 44;
    const min = Math.min(...values);
    const max = Math.max(...values);
    const span = max - min || 1;

    const pts = values.map((v, i) => {
      const x = (i / Math.max(1, values.length - 1)) * w;
      const y = h - 6 - ((v - min) / span) * (h - 14);
      return [x, y];
    });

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
    if (!el || !labels.length) return;

    const W = customW;
    const H = customH;
    const padL = 40;
    const padR = 14;
    const padT = 14;
    const padB = 28;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const allVals = seriesList.flatMap((s) => s.data);
    const rawMin = yMinOverride !== undefined ? yMinOverride : Math.min(...allVals);
    const rawMax = yMaxOverride !== undefined ? Math.max(yMaxOverride, ...allVals) : Math.max(...allVals);
    const span = rawMax - rawMin || 1;

    let gridSvg = '';
    for (let i = 0; i <= 4; i++) {
      const y = padT + (plotH * i) / 4;
      const val = Math.round(rawMax - (span * i) / 4);
      gridSvg += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#e7edf7" stroke-width="1"/>`;
      gridSvg += `<text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="10.5" fill="#5b677e">${val}</text>`;
    }

    const step = Math.max(1, Math.floor(labels.length / 7));
    let xLabelsSvg = '';
    labels.forEach((lbl, idx) => {
      if (idx % step === 0 || idx === labels.length - 1) {
        const x = padL + (idx / Math.max(1, labels.length - 1)) * plotW;
        xLabelsSvg += `<text x="${x.toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="10.5" fill="#5b677e">${lbl}</text>`;
      }
    });

    const pathsSvg = seriesList
      .map((s) => {
        const d = s.data
          .map((v, idx) => {
            const x = padL + (idx / Math.max(1, s.data.length - 1)) * plotW;
            const y = padT + plotH - ((v - rawMin) / span) * plotH;
            return `${idx === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`;
          })
          .join(' ');
        return `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>`;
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

  function renderMonitoringVisuals() {
    if (monitoringRecords.length) {
      updateStatusIndicator(monitoringRecords[0].status);
    }

    const recent12 = monitoringRecords.slice(0, 12).reverse();
    renderSparkline('spark-suhu', recent12.map((r) => r.suhu));
    renderSparkline('spark-kelembapan', recent12.map((r) => r.kelembapan));
    renderSparkline('spark-gas', recent12.map((r) => r.gas));
    renderSparkline('spark-debu', recent12.map((r) => r.debu));

    const last10 = monitoringRecords.slice(0, 10).reverse();
    if (!last10.length) return;
    const labels10 = last10.map((r) => r.time_short);

    const peakTemp = last10.reduce((acc, r) => (r.suhu > acc.suhu ? r : acc), last10[0]);
    const tempPeakEl = document.getElementById('temp-peak-sub');
    if (tempPeakEl) tempPeakEl.textContent = `Puncak ${peakTemp.suhu.toFixed(2)} °C pukul ${peakTemp.time_short}`;
    buildLineChartSVG('chart-temp', [{ color: '#1557e0', data: last10.map((r) => r.suhu) }], labels10, 15, 35);

    const peakRh = last10.reduce((acc, r) => (r.kelembapan > acc.kelembapan ? r : acc), last10[0]);
    const rhPeakEl = document.getElementById('rh-peak-sub');
    if (rhPeakEl) rhPeakEl.textContent = `Puncak ${peakRh.kelembapan.toFixed(1)} % RH pukul ${peakRh.time_short}`;
    buildLineChartSVG('chart-rh', [{ color: '#0b6b4b', data: last10.map((r) => r.kelembapan) }], labels10, 30, 95);

    const peakGas = last10.reduce((acc, r) => (r.gas > acc.gas ? r : acc), last10[0]);
    const gasPeakEl = document.getElementById('gas-peak-sub');
    if (gasPeakEl) gasPeakEl.textContent = `Puncak ${peakGas.gas} ADC pukul ${peakGas.time_short}`;
    buildLineChartSVG('chart-gas', [{ color: '#9a5b00', data: last10.map((r) => r.gas) }], labels10, 0, 1600);

    const peakDust = last10.reduce((acc, r) => (r.debu > acc.debu ? r : acc), last10[0]);
    const dustPeakEl = document.getElementById('dust-peak-sub');
    if (dustPeakEl) dustPeakEl.textContent = `Puncak ${peakDust.debu.toFixed(2)} µg/m³ pukul ${peakDust.time_short}`;
    buildLineChartSVG('chart-air-quality', [{ color: '#b42318', data: last10.map((r) => r.debu) }], labels10, 0, 60, 1080, 200);
  }

  /* ---------- Sinkronisasi Supabase (Server-Side Pagination 50/halaman) ---------- */
  async function fetchRiwayatPage(page = 1, showFeedback = false) {
    const tanggalMulai = document.getElementById('dl-tanggal-mulai').value;
    const tanggalSelesai = document.getElementById('dl-tanggal-selesai').value;
    const jamMulai = document.getElementById('dl-jam-mulai').value;
    const jamSelesai = document.getElementById('dl-jam-selesai').value;

    const params = new URLSearchParams({
      page: String(page),
      page_size: String(PAGE_SIZE),
      status: statusFilter,
      urutan: sortOrder,
    });
    if (tanggalMulai) params.set('tanggal_mulai', tanggalMulai);
    if (tanggalSelesai) params.set('tanggal_selesai', tanggalSelesai);
    if (jamMulai) params.set('jam_mulai', jamMulai);
    if (jamSelesai) params.set('jam_selesai', jamSelesai);

    try {
      const res = await fetch(`${window.SPPG_CONFIG.apiDataUrl}?${params.toString()}`);
      const data = await res.json();
      if (!res.ok) {
        showToast(data.error || 'Gagal memuat data dari Supabase.');
        return;
      }

      pageRecords = data.records || [];
      currentPage = Number(data.page) || page;
      totalFiltered = Number.isFinite(Number(data.total_filtered))
        ? Number(data.total_filtered)
        : pageRecords.length;

      if (data.counts && typeof data.counts === 'object') {
        supabaseCounts = data.counts;
      }
      if (data.updated_at) {
        const bnrTime = document.getElementById('banner-updated-time');
        if (bnrTime) bnrTime.textContent = data.updated_at;
      }

      renderRiwayat();
      if (showFeedback) {
        showToast('Data Supabase berhasil dimuat.');
      }
    } catch (err) {
      showToast('Gagal terhubung ke server Supabase.');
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
      fetchRiwayatPage(1, false);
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
      fetchRiwayatPage(1, false);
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
        const text = val === 'Semua' ? 'Semua status' : val;
        document.getElementById('display-status').innerHTML = `<span class="status-dot-sm ${dotClass}"></span> ${text}`;

        closeAllPickers();
        fetchRiwayatPage(1, false);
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
        fetchRiwayatPage(1, false);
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
      ? `Total ${formatNumberId(totalFiltered)} baris di Supabase · 50 baris per halaman`
      : supabaseCounts
        ? 'Tidak ada data yang cocok dengan filter.'
        : 'Memuat data Supabase...';

    const totalPages = Math.max(1, Math.ceil(totalFiltered / PAGE_SIZE));
    if (currentPage > totalPages) currentPage = totalPages;

    const startIdx = (currentPage - 1) * PAGE_SIZE;
    const tbody = document.getElementById('data-table-body');

    if (!pageRecords.length) {
      tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;color:#5b677e;padding:24px;">Tidak ada data yang cocok dengan filter.</td></tr>';
    } else {
      tbody.innerHTML = pageRecords
        .map((r, i) => {
          const badgeClass =
            r.status === 'Bahaya' ? 'badge-bahaya' : r.status === 'Waspada' ? 'badge-waspada' : 'badge-aman';
          return `
            <tr>
              <td>${formatNumberId(startIdx + i + 1)}</td>
              <td>${r.timestamp}</td>
              <td>${r.suhu.toFixed(2)}</td>
              <td>${r.kelembapan.toFixed(1)}</td>
              <td>${r.gas}</td>
              <td>${r.debu.toFixed(2)}</td>
              <td><span class="badge ${badgeClass}">${r.status}</span></td>
            </tr>
          `;
        })
        .join('');
    }

    const fromNum = totalFiltered ? startIdx + 1 : 0;
    const toNum = Math.min(startIdx + pageRecords.length, totalFiltered);
    document.getElementById('pagination-info').textContent = totalFiltered
      ? `Menampilkan ${formatNumberId(fromNum)}–${formatNumberId(toNum)} dari ${formatNumberId(totalFiltered)} data (50/halaman)`
      : 'Menampilkan 0–0 dari 0 data';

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
          fetchRiwayatPage(target, false);
        }
      });
    });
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

      fetchRiwayatPage(1, false);
      showToast('Filter berhasil direset.');
    });

    document.getElementById('btn-download-csv').addEventListener('click', () => {
      const params = new URLSearchParams({
        status: statusFilter,
        tanggal_mulai: document.getElementById('dl-tanggal-mulai').value,
        tanggal_selesai: document.getElementById('dl-tanggal-selesai').value,
        jam_mulai: document.getElementById('dl-jam-mulai').value,
        jam_selesai: document.getElementById('dl-jam-selesai').value,
        urutan: sortOrder,
      });
      window.location.href = `${window.SPPG_CONFIG.downloadCsvUrl}?${params.toString()}`;
    });

    document.getElementById('btn-reset-stress').addEventListener('click', () => {
      document.getElementById('risk-stress-hours').textContent = '0.00 jam';
      showToast('Jam stres kumulatif direset ke 0.00 jam.');
    });

    document.getElementById('btn-clear-filtered').addEventListener('click', () => {
      pageRecords = [];
      renderRiwayat();
      showToast('Baris halaman ini dibersihkan dari tampilan.');
    });

    document.getElementById('btn-refresh-data').addEventListener('click', () => {
      fetchRiwayatPage(currentPage, true);
    });
  }

  /* ---------- Init ---------- */
  document.addEventListener('DOMContentLoaded', () => {
    updateLiveClock();
    setInterval(updateLiveClock, 1000);
    loadInitialRecords();
    initNavigation();
    initCustomPickers();
    renderMonitoringVisuals();
    renderRiwayat();
    initRiwayatControls();

    if (!supabaseCounts || (!pageRecords.length && totalFiltered > 0)) {
      fetchRiwayatPage(1, false);
    }

    document.getElementById('btn-install-app').addEventListener('click', () => {
      showToast('Aplikasi SPPG Monitor siap dipasang sebagai PWA.');
    });
  });
})();
