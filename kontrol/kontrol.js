(function () {
  function updateLiveClock() {
    const el = document.getElementById('liveClock');
    if (!el) return;
    const now = new Date();
    const hh = String(now.getHours()).padStart(2, '0');
    const mm = String(now.getMinutes()).padStart(2, '0');
    const ss = String(now.getSeconds()).padStart(2, '0');
    el.textContent = `${hh}.${mm}.${ss}`;
  }

  function showToast(msg) {
    const toast = document.getElementById('sppg-toast');
    if (!toast) return;
    toast.textContent = msg;
    toast.classList.add('show');
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => toast.classList.remove('show'), 2600);
  }

  function updateUnitState(key, val) {
    const cell = document.getElementById(`cell-${key}`);
    const statusWrap = document.getElementById(`state-${key}`);
    const statusLabel = statusWrap ? statusWrap.querySelector('.unit-status-label') : null;

    if (key === 'power') {
      if (statusLabel) statusLabel.textContent = val ? 'Menyala' : 'Mati';
      if (statusWrap) statusWrap.classList.toggle('is-off', !val);
      if (cell) cell.classList.toggle('is-off', !val);
    } else if (key === 'mute') {
      if (statusLabel) statusLabel.textContent = val ? 'Dibisukan' : 'Berbunyi';
      if (statusWrap) statusWrap.classList.toggle('is-warn', val);
    } else if (['sht31', 'mq135', 'sharp'].includes(key)) {
      if (statusLabel) statusLabel.textContent = val ? 'Aktif' : 'Nonaktif';
      if (statusWrap) statusWrap.classList.toggle('is-off', !val);
      if (cell) cell.classList.toggle('is-off', !val);
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    updateLiveClock();
    setInterval(updateLiveClock, 1000);

    const menuBtn = document.getElementById('btn-mobile-menu');
    const nav = document.getElementById('sppg-nav');
    if (menuBtn && nav) {
      menuBtn.addEventListener('click', () => nav.classList.toggle('open'));
    }

    document.querySelectorAll('.ctrl-toggle').forEach((input) => {
      input.addEventListener('change', async () => {
        const key = input.dataset.key;
        const val = input.checked;

        updateUnitState(key, val);

        try {
          const res = await fetch(window.SPPG_KONTROL.apiToggleUrl, {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              'X-CSRFToken': window.SPPG_KONTROL.csrfToken,
            },
            body: JSON.stringify({ key, value: val }),
          });
          if (res.ok) {
            showToast(`Kontrol ${key.toUpperCase()} diperbarui.`);
          } else {
            showToast(`Gagal memperbarui ${key.toUpperCase()}.`);
          }
        } catch (err) {
          showToast(`Kontrol ${key.toUpperCase()} diperbarui secara lokal.`);
        }
      });
    });

    const enableAllBtn = document.getElementById('btn-enable-all-sensors');
    if (enableAllBtn) {
      enableAllBtn.addEventListener('click', () => {
        let changed = 0;
        document.querySelectorAll('.sensor-toggle').forEach((toggle) => {
          if (!toggle.checked) {
            toggle.checked = true;
            toggle.dispatchEvent(new Event('change'));
            changed += 1;
          }
        });
        if (changed === 0) {
          showToast('Semua sensor sudah aktif.');
        }
      });
    }

    document.getElementById('btn-install-app').addEventListener('click', () => {
      showToast('Aplikasi SPPG Monitor siap dipasang sebagai PWA.');
    });
  });
})();