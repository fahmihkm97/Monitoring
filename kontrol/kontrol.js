(function () {
  const SENSOR_KEYS = ['sht30', 'mq135', 'sharp'];
  const ALL_KEYS = ['power', 'mute', ...SENSOR_KEYS];
  const LABELS = {
    power: 'Power utama',
    mute: 'Mute alarm',
    sht30: 'SHT30',
    mq135: 'MQ-135',
    sharp: 'Sharp GP2Y1010AU0F',
  };

  const state = {
    power: true,
    mute: false,
    sht30: true,
    mq135: true,
    sharp: true,
  };
  const pendingKeys = new Set();
  let deferredInstallPrompt = null;

  function isLoaded() {
    return !(window.SPPG_KONTROL && window.SPPG_KONTROL.loaded === false);
  }

  function isStandaloneMode() {
    return (
      window.matchMedia('(display-mode: standalone)').matches ||
      window.navigator.standalone === true
    );
  }

  function updateHeaderStatus(ds) {
    if (!ds || typeof ds !== 'object') return;
    const pill = document.getElementById('header-status-pill');
    const dot = document.getElementById('header-status-dot');
    const text = document.getElementById('header-status-text');

    if (pill && ds.detail) pill.title = ds.detail;
    if (text && ds.label) text.textContent = ds.label;
    if (dot) {
      dot.classList.remove('is-warn', 'is-danger', 'is-muted');
      if (ds.state === 'delayed') dot.classList.add('is-warn');
      else if (ds.state === 'offline') dot.classList.add('is-danger');
      else if (ds.state === 'standby') dot.classList.add('is-muted');
    }
  }

  function showToast(msg, isError = false) {
    const toast = document.getElementById('sppg-toast');
    if (!toast) return;
    toast.textContent = msg;
    toast.classList.toggle('is-error', Boolean(isError));
    toast.classList.add('show');
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => toast.classList.remove('show'), isError ? 3400 : 2600);
  }

  function syncDisabledState() {
    const loaded = isLoaded();
    document.querySelectorAll('.ctrl-toggle').forEach((input) => {
      const key = input.dataset.key;
      input.disabled = !loaded || pendingKeys.has(key);
    });

    const enableAllBtn = document.getElementById('btn-enable-all-sensors');
    if (enableAllBtn) {
      const anySensorPending = SENSOR_KEYS.some((k) => pendingKeys.has(k));
      enableAllBtn.disabled = !loaded || anySensorPending;
    }
  }

  function syncKeyUI(key) {
    const val = Boolean(state[key]);
    const input = document.querySelector(`.ctrl-toggle[data-key="${key}"]`);
    if (input) input.checked = val;

    const cell = document.getElementById(`cell-${key}`);
    const statusWrap = document.getElementById(`state-${key}`);
    const statusLabel = statusWrap ? statusWrap.querySelector('.unit-status-label') : null;

    if (key === 'power') {
      if (statusLabel) statusLabel.textContent = val ? 'Menyala' : 'Mati';
      if (statusWrap) statusWrap.classList.toggle('is-off', !val);
      if (cell) cell.classList.toggle('is-off', !val);
      return;
    }

    if (key === 'mute') {
      if (statusLabel) statusLabel.textContent = val ? 'Dibisukan' : 'Berbunyi';
      if (statusWrap) statusWrap.classList.toggle('is-warn', val);
      return;
    }

    if (SENSOR_KEYS.includes(key)) {
      const powerOn = Boolean(state.power);
      if (statusLabel) {
        if (!val) statusLabel.textContent = 'Nonaktif';
        else if (!powerOn) statusLabel.textContent = 'Standby';
        else statusLabel.textContent = 'Aktif';
      }
      if (statusWrap) {
        statusWrap.classList.toggle('is-off', !val);
        statusWrap.classList.toggle('is-warn', val && !powerOn);
      }
      if (cell) cell.classList.toggle('is-off', !val);
    }
  }

  function syncAllUI() {
    const sensorGroup = document.getElementById('sensor-group');
    const sensorHint = document.getElementById('sensor-group-hint');
    if (sensorGroup) sensorGroup.classList.toggle('is-power-off', !state.power);
    if (sensorHint) sensorHint.hidden = Boolean(state.power);

    ALL_KEYS.forEach(syncKeyUI);
    syncDisabledState();
  }

  function applyServerState(data) {
    const source = (data && data.controls) || (data && data.updated) || null;
    if (source && typeof source === 'object') {
      ALL_KEYS.forEach((k) => {
        if (!pendingKeys.has(k) && typeof source[k] === 'boolean') {
          state[k] = source[k];
        }
      });
    }
    if (data && data.device_status) {
      updateHeaderStatus(data.device_status);
    }
  }

  async function sendControlPatch(body) {
    const res = await fetch(window.SPPG_KONTROL.apiToggleUrl, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': window.SPPG_KONTROL.csrfToken,
      },
      body: JSON.stringify(body),
    });

    let data = null;
    try {
      data = await res.json();
    } catch (_) {
      data = null;
    }

    if (!res.ok || !data || data.ok !== true) {
      const msg = (data && data.error) || `Gagal memperbarui (HTTP ${res.status}).`;
      throw new Error(msg);
    }
    return data;
  }

  function formatSingleToast(key, val) {
    const label = LABELS[key] || key.toUpperCase();
    if (key === 'power') return `${label}: ${val ? 'Menyala' : 'Mati'}.`;
    if (key === 'mute') return `${label}: ${val ? 'Dibisukan' : 'Berbunyi'}.`;
    if (SENSOR_KEYS.includes(key)) {
      if (!val) return `${label}: Nonaktif.`;
      return state.power ? `${label}: Aktif.` : `${label}: Aktif (standby, power utama mati).`;
    }
    return `${label} diperbarui.`;
  }

  async function handleSingleToggle(key, nextVal) {
    if (!isLoaded() || pendingKeys.has(key)) return;

    const prevVal = state[key];
    state[key] = nextVal;
    pendingKeys.add(key);
    syncAllUI();

    try {
      const data = await sendControlPatch({ key, value: nextVal });
      pendingKeys.delete(key);
      applyServerState(data);
      syncAllUI();
      showToast(formatSingleToast(key, state[key]));
    } catch (err) {
      pendingKeys.delete(key);
      state[key] = prevVal;
      syncAllUI();
      showToast(err.message || `Gagal memperbarui ${LABELS[key] || key.toUpperCase()}.`, true);
    }
  }

  async function handleEnableAllSensors() {
    if (!isLoaded()) return;
    if (SENSOR_KEYS.some((k) => pendingKeys.has(k))) return;

    const toEnable = SENSOR_KEYS.filter((k) => !state[k]);
    if (toEnable.length === 0) {
      showToast(
        state.power
          ? 'Semua sensor sudah aktif.'
          : 'Semua sensor sudah aktif (standby, power utama mati).'
      );
      return;
    }

    const prevSnapshot = {};
    const updates = {};
    toEnable.forEach((k) => {
      prevSnapshot[k] = state[k];
      state[k] = true;
      updates[k] = true;
      pendingKeys.add(k);
    });
    syncAllUI();

    try {
      const data = await sendControlPatch({ updates });
      toEnable.forEach((k) => pendingKeys.delete(k));
      applyServerState(data);
      syncAllUI();
      showToast(
        state.power
          ? 'Semua sensor diaktifkan.'
          : 'Semua sensor disetel aktif (standby, power utama mati).'
      );
    } catch (err) {
      toEnable.forEach((k) => {
        pendingKeys.delete(k);
        state[k] = prevSnapshot[k];
      });
      syncAllUI();
      showToast(err.message || 'Gagal mengaktifkan semua sensor.', true);
    }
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
      window.SPPG_KONTROL &&
      window.SPPG_KONTROL.swUrl
    ) {
      navigator.serviceWorker
        .register(window.SPPG_KONTROL.swUrl, { scope: '/' })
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
            showToast('Pemasangan dibatalkan.');
          }
        } catch (err) {
          console.warn('Dialog instalasi gagal dibuka:', err);
          showToast('Dialog instalasi gagal dibuka. Coba lewat menu browser.', true);
        }
        return;
      }

      if (isIos) {
        showToast('Di Safari iOS: ketuk ikon Bagikan lalu pilih "Tambahkan ke Layar Utama".');
        return;
      }

      if (!window.isSecureContext) {
        showToast('Instalasi PWA memerlukan HTTPS atau localhost/127.0.0.1.', true);
        return;
      }

      showToast(
        'Dialog instalasi otomatis belum tersedia. Buka menu browser lalu pilih "Instal aplikasi" atau "Tambahkan ke layar utama".'
      );
    });
  }

  document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('.ctrl-toggle').forEach((input) => {
      const key = input.dataset.key;
      if (ALL_KEYS.includes(key)) {
        state[key] = Boolean(input.checked);
      }
      input.addEventListener('change', () => {
        handleSingleToggle(key, input.checked);
      });
    });

    syncAllUI();

    const menuBtn = document.getElementById('btn-mobile-menu');
    const nav = document.getElementById('sppg-nav');
    if (menuBtn && nav) {
      menuBtn.addEventListener('click', () => {
        const isOpen = nav.classList.toggle('open');
        menuBtn.setAttribute('aria-expanded', String(isOpen));
      });
      nav.querySelectorAll('.nav-tab').forEach((link) => {
        link.addEventListener('click', () => {
          nav.classList.remove('open');
          menuBtn.setAttribute('aria-expanded', 'false');
        });
      });
    }

    const enableAllBtn = document.getElementById('btn-enable-all-sensors');
    if (enableAllBtn) {
      enableAllBtn.addEventListener('click', handleEnableAllSensors);
    }

    initPwa();
  });
})();
