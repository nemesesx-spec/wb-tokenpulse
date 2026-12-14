/* WB TokenPulse — DiskPulse Frontend Controller */
(function () {
  const state = {
    viewMode: localStorage.getItem('dp_view_mode') || 'details', // 'details' | 'content'
    period: 'today',
    drive: 'all',
    severity: 'all',
    sort: 'added_desc',
    search: '',
    includeParents: false,
    lastData: null,
    searchTimer: null,
  };

  const GB = 1024 * 1024 * 1024;
  const MB = 1024 * 1024;

  function fmtBytes(b) {
    const v = Number(b || 0);
    const sign = v < 0 ? '-' : '';
    const abs = Math.abs(v);
    if (abs >= GB) return `${sign}${(abs / GB).toFixed(2)} GB`;
    if (abs >= MB) return `${sign}${(abs / MB).toFixed(1)} MB`;
    if (abs >= 1024) return `${sign}${(abs / 1024).toFixed(0)} KB`;
    return `${sign}${abs} B`;
  }

  function fmtDelta(b) {
    const v = Number(b || 0);
    if (v <= 0) return '0 MB';
    return '+' + fmtBytes(v);
  }

  function fmtWhen(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return '—';
    return d.toLocaleString('pt-BR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
  }

  function esc(s) {
    return String(s || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function isAgentAttr(attr) {
    const a = (attr || '').toLowerCase();
    return ['codex', 'claude', 'antigravity', 'chatwb', 'jv2', 'ia local', 'wb routers', 'docker'].some((k) => a.includes(k));
  }

  function sevBadge(f) {
    if (f.whitelisted && f.severity === 'ok') return '<span class="dp-sev wl">✓ Esperado</span>';
    if (f.severity === 'red') return '<span class="dp-sev red">🔴 &gt;5 GB</span>';
    if (f.severity === 'yellow') return '<span class="dp-sev yellow">🟡 &gt;3 GB</span>';
    return '<span class="dp-sev ok">🟢 Normal</span>';
  }

  function notify(msg) {
    if (typeof window.toast === 'function') window.toast(msg);
  }

  async function loadDisks() {
    const qs = new URLSearchParams({
      period: state.period,
      drive: state.drive,
      severity: state.severity,
      sort: state.sort,
      search: state.search,
      include_parents: state.includeParents ? 'true' : 'false',
      limit: '120',
    });
    const res = await fetch(`/api/disks/status?${qs.toString()}`);
    const data = await res.json();
    state.lastData = data;
    renderAll(data);
  }

  function renderAll(data) {
    renderDrives(data.drives || []);
    renderSummary(data);
    renderChart(data.folders || [], data.config || {});
    renderFolders(data.folders || []);
    renderWriters(data.top_writers || []);
    fillConfig(data.config || {});
    syncDriveSelect(data.drives || []);
  }

  function syncDriveSelect(drives) {
    const sel = document.getElementById('dp-drive-select');
    if (!sel) return;
    const cur = state.drive;
    const opts = ['<option value="all">Todos os Discos</option>'].concat(
      drives.map((d) => `<option value="${esc(d.drive)}" ${d.drive === cur ? 'selected' : ''}>Disco ${esc(d.drive)}</option>`)
    );
    sel.innerHTML = opts.join('');
  }

  function renderSummary(data) {
    const sum = data.summary || {};
    const meta = data.scan_meta || {};
    const elStatus = document.getElementById('dp-scan-status');
    if (elStatus) {
      if (meta.status === 'scanning') {
        elStatus.textContent = 'Varrendo discos em segundo plano...';
      } else if (meta.last_scan_utc) {
        elStatus.textContent = `Última varredura: ${fmtWhen(meta.last_scan_utc)} (${meta.last_duration_sec || 0}s · ${meta.folders_indexed || 0} pastas · gatilho: ${meta.last_trigger || 'auto'})`;
      } else {
        elStatus.textContent = 'Preparando linha de base inicial dos discos...';
      }
    }
    const badgeEl = document.getElementById('dp-alert-pills');
    if (badgeEl) {
      const r = sum.red_count || 0;
      const y = sum.yellow_count || 0;
      badgeEl.innerHTML = `
        <span class="dp-sev ${r > 0 ? 'red' : 'ok'}">🔴 ${r} crítico(s)</span>
        <span class="dp-sev ${y > 0 ? 'yellow' : 'ok'}">🟡 ${y} atenção</span>
        <span class="pill mono">Total adicionado no filtro: <strong>+${Number(sum.total_added_gb || 0).toFixed(2)} GB</strong></span>
      `;
    }
  }

  function renderDrives(drives) {
    const grid = document.getElementById('dp-drive-grid');
    if (!grid) return;
    if (!drives.length) {
      grid.innerHTML = '<div class="dp-drive-card">Nenhum disco detectado.</div>';
      return;
    }
    grid.innerHTML = drives
      .map((d) => {
        const freeGb = d.free_bytes / GB;
        const freeCls = freeGb < 10 ? 'low' : freeGb < 25 ? 'warn' : 'ok';
        const barCls = d.pct_used >= 92 ? 'crit' : d.pct_used >= 82 ? 'warn' : '';
        const isActive = state.drive === d.drive;
        const deltaTxt =
          d.delta_used_bytes > MB
            ? `<span style="color:var(--amber);">+${fmtBytes(d.delta_used_bytes)} no período</span>`
            : d.delta_used_bytes < -MB
            ? `<span style="color:var(--green);">${fmtBytes(d.delta_used_bytes)} liberado</span>`
            : '<span>estável no período</span>';
        return `
          <div class="dp-drive-card ${isActive ? 'active' : ''} ${freeGb < 10 ? 'crit' : ''}" data-drive="${esc(d.drive)}">
            <div class="dp-drive-head">
              <div class="dp-drive-name">💾 ${esc(d.drive)} <span style="font-size:11px;color:var(--muted);font-weight:500;">${esc(d.fstype)}</span></div>
              <div class="dp-drive-free ${freeCls} mono">${freeGb.toFixed(1)} GB livres</div>
            </div>
            <div class="dp-meter"><div class="dp-meter-fill ${barCls}" style="width:${Math.min(100, d.pct_used)}%"></div></div>
            <div class="dp-drive-meta mono">
              <span>${fmtBytes(d.used_bytes)} / ${fmtBytes(d.total_bytes)} (${d.pct_used}%)</span>
              ${deltaTxt}
            </div>
          </div>
        `;
      })
      .join('');

    grid.querySelectorAll('.dp-drive-card').forEach((card) => {
      card.addEventListener('click', () => {
        const drv = card.dataset.drive;
        state.drive = state.drive === drv ? 'all' : drv;
        loadDisks();
      });
    });
  }

  function renderChart(folders, cfg) {
    const host = document.getElementById('dp-chart-bars');
    const sub = document.getElementById('dp-chart-sub');
    if (!host) return;

    const useTotal = state.sort === 'size_desc';
    const top = folders.slice(0, 12);
    if (sub) {
      sub.textContent = useTotal
        ? `Exibindo Top ${top.length} por Tamanho Total · Limites de adição: 🟡 >${cfg.yellow_gb || 3} GB | 🔴 >${cfg.red_gb || 5} GB`
        : `Exibindo Top ${top.length} por Espaço Adicionado (+GB) · Limites: 🟡 >${cfg.yellow_gb || 3} GB | 🔴 >${cfg.red_gb || 5} GB · Clique na barra para inspecionar`;
    }

    if (!top.length) {
      host.innerHTML =
        '<p style="color:var(--muted);padding:16px 0;">Nenhuma pasta com alteração registrada neste filtro ainda. Clique em <strong>Varrer Discos Agora</strong> ou mude o período.</p>';
      return;
    }

    const maxVal = Math.max(...top.map((f) => (useTotal ? f.size_bytes : f.added_bytes) || 1), 1);
    host.innerHTML = top
      .map((f) => {
        const val = useTotal ? f.size_bytes : f.added_bytes;
        const pct = Math.max(2, (val / maxVal) * 100);
        const color =
          f.severity === 'red'
            ? 'linear-gradient(90deg,#ef4444,#fb7185)'
            : f.severity === 'yellow'
            ? 'linear-gradient(90deg,#f59e0b,#fbbf24)'
            : 'linear-gradient(90deg,#38bdf8,#2dd4bf)';
        return `
          <div class="dp-bar-row" data-path="${esc(f.folder_path)}" title="Clique para inspecionar ${esc(f.folder_path)}">
            <div class="dp-bar-top">
              <div class="dp-bar-path">
                ${sevBadge(f)}
                <strong style="margin-left:6px;">${esc(f.folder_name)}</strong>
                <span class="mono" style="color:var(--muted);font-size:11px;margin-left:6px;">${esc(f.folder_path)}</span>
              </div>
              <div class="mono" style="white-space:nowrap;">
                <strong style="color:${f.severity === 'red' ? '#fca5a5' : f.severity === 'yellow' ? '#fde68a' : 'var(--cyan)'};">${fmtDelta(f.added_bytes)}</strong>
                <span style="color:var(--muted);font-size:11.5px;"> · total ${fmtBytes(f.size_bytes)}</span>
              </div>
            </div>
            <div class="dp-bar-track">
              <div class="dp-bar-fill" style="width:${pct.toFixed(1)}%;background:${color};"></div>
            </div>
          </div>
        `;
      })
      .join('');

    host.querySelectorAll('.dp-bar-row').forEach((row) => {
      row.addEventListener('click', () => inspectFolder(row.dataset.path));
    });
  }

  function renderFolders(folders) {
    const detailsWrap = document.getElementById('dp-details-wrap');
    const contentWrap = document.getElementById('dp-content-wrap');
    const tbody = document.getElementById('dp-details-tbody');
    if (!detailsWrap || !contentWrap || !tbody) return;

    const isContent = state.viewMode === 'content';
    detailsWrap.style.display = isContent ? 'none' : 'block';
    contentWrap.style.display = isContent ? 'grid' : 'none';

    document.querySelectorAll('.dp-seg-btn[data-view]').forEach((b) => {
      b.classList.toggle('active', b.dataset.view === state.viewMode);
    });

    if (!folders.length) {
      tbody.innerHTML = '<tr><td colspan="8" style="color:var(--muted);text-align:center;padding:24px;">Nenhuma pasta encontrada para os filtros atuais.</td></tr>';
      contentWrap.innerHTML = '<div class="dp-folder-card" style="color:var(--muted);">Nenhuma pasta encontrada para os filtros atuais.</div>';
      return;
    }

    if (!isContent) {
      tbody.innerHTML = folders
        .map(
          (f) => `
          <tr>
            <td>${sevBadge(f)}</td>
            <td>
              <div style="font-weight:700;">${esc(f.folder_name)}</div>
              <div class="dp-path-cell mono" style="font-size:11px;color:var(--muted);" title="${esc(f.folder_path)}">${esc(f.folder_path)}</div>
            </td>
            <td class="mono">${esc(f.drive)}</td>
            <td class="mono" style="font-weight:700;color:${f.severity === 'red' ? '#fca5a5' : f.severity === 'yellow' ? '#fde68a' : 'var(--cyan)'};">${fmtDelta(f.added_bytes)}</td>
            <td class="mono">${fmtBytes(f.size_bytes)}</td>
            <td><span class="dp-attr-badge ${isAgentAttr(f.attribution) ? 'agent' : ''}">${esc(f.attribution)}</span></td>
            <td class="mono" style="font-size:11.5px;color:var(--muted);">${fmtWhen(f.latest_mtime_utc)}</td>
            <td style="white-space:nowrap;">
              <button class="dp-btn-xs" data-act="inspect" data-path="${esc(f.folder_path)}">Inspecionar</button>
              <button class="dp-btn-xs" data-act="open" data-path="${esc(f.folder_path)}">Explorer</button>
              <button class="dp-btn-xs" data-act="wl" data-path="${esc(f.folder_path)}" data-size="${f.size_bytes}" data-wl="${f.whitelisted ? '1' : '0'}">${f.whitelisted ? 'Reativar' : 'Esperado'}</button>
            </td>
          </tr>
        `
        )
        .join('');
    } else {
      contentWrap.innerHTML = folders
        .map((f) => {
          const filesHtml = (f.top_files || []).length
            ? (f.top_files || [])
                .slice(0, 3)
                .map(
                  (tf) => `
                <div class="dp-fc-file-row">
                  <span class="dp-fc-file-name mono" title="${esc(tf.path)}">${esc(tf.name)}</span>
                  <span class="mono" style="color:var(--cyan);white-space:nowrap;">${fmtBytes(tf.size_bytes)}</span>
                </div>`
                )
                .join('')
            : '<div style="color:var(--muted);">Sem arquivos individuais acima de 10 MB no topo.</div>';

          return `
            <div class="dp-folder-card ${f.severity}">
              <div class="dp-fc-head">
                <div>
                  <div class="dp-fc-name">📁 ${esc(f.folder_name)}</div>
                  <div class="dp-fc-path mono">${esc(f.folder_path)}</div>
                </div>
                ${sevBadge(f)}
              </div>
              <div class="dp-fc-metrics mono">
                <span>Adicionado: <strong style="color:var(--cyan);">${fmtDelta(f.added_bytes)}</strong></span>
                <span>Total: <strong>${fmtBytes(f.size_bytes)}</strong></span>
                <span>Arquivos: <strong>${Number(f.file_count || 0).toLocaleString('pt-BR')}</strong></span>
              </div>
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
                <span class="dp-attr-badge ${isAgentAttr(f.attribution) ? 'agent' : ''}">Origem: ${esc(f.attribution)}</span>
                <span class="mono" style="font-size:11px;color:var(--muted);">${fmtWhen(f.latest_mtime_utc)}</span>
              </div>
              <div class="dp-fc-files">${filesHtml}</div>
              <div class="dp-fc-actions">
                <button class="dp-btn-xs primary" data-act="inspect" data-path="${esc(f.folder_path)}">Ver Conteúdo</button>
                <button class="dp-btn-xs" data-act="open" data-path="${esc(f.folder_path)}">Abrir no Explorer</button>
                <button class="dp-btn-xs" data-act="wl" data-path="${esc(f.folder_path)}" data-size="${f.size_bytes}" data-wl="${f.whitelisted ? '1' : '0'}">${f.whitelisted ? 'Remover Whitelist' : 'Marcar Esperado'}</button>
              </div>
            </div>
          `;
        })
        .join('');
    }

    // Bind action buttons
    const container = isContent ? contentWrap : tbody;
    container.querySelectorAll('button[data-act]').forEach((btn) => {
      btn.addEventListener('click', async (ev) => {
        ev.stopPropagation();
        const act = btn.dataset.act;
        const p = btn.dataset.path;
        if (act === 'inspect') {
          await inspectFolder(p);
        } else if (act === 'open') {
          await openFolder(p);
        } else if (act === 'wl') {
          const isWl = btn.dataset.wl === '1';
          if (isWl) {
            await fetch(`/api/disks/whitelist?path=${encodeURIComponent(p)}`, { method: 'DELETE' });
            notify('Pasta removida da whitelist.');
          } else {
            await fetch('/api/disks/whitelist', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({
                folder_path: p,
                note: 'Marcado como esperado na UI',
                whitelisted_bytes: Number(btn.dataset.size || 0),
              }),
            });
            notify('Pasta marcada como esperada (silenciada até novo crescimento).');
          }
          loadDisks();
        }
      });
    });
  }

  function renderWriters(writers) {
    const el = document.getElementById('dp-writers-list');
    if (!el) return;
    if (!writers.length) {
      el.innerHTML = '<div class="dp-writer-row" style="color:var(--muted);">Nenhum processo com escrita pesada detectada neste ciclo.</div>';
      return;
    }
    el.innerHTML = writers
      .map(
        (w) => `
        <div class="dp-writer-row mono">
          <span><strong>${esc(w.name)}</strong> <span style="color:var(--muted);">(PID ${w.pid})</span></span>
          <span>
            <strong style="color:${w.rate_mb_s >= 5 ? 'var(--rose)' : w.rate_mb_s >= 1 ? 'var(--amber)' : 'var(--teal)'};">${w.rate_mb_s.toFixed(2)} MB/s</strong>
            <span style="color:var(--muted);"> · total ${w.total_written_mb.toFixed(0)} MB</span>
          </span>
        </div>
      `
      )
      .join('');
  }

  function fillConfig(cfg) {
    const map = {
      'dp-cfg-yellow': cfg.yellow_gb ?? 3.0,
      'dp-cfg-red': cfg.red_gb ?? 5.0,
      'dp-cfg-trigger': cfg.watch_trigger_mb ?? 200,
      'dp-cfg-interval': cfg.scan_interval_sec ?? 600,
    };
    Object.entries(map).forEach(([id, val]) => {
      const inp = document.getElementById(id);
      if (inp && document.activeElement !== inp) inp.value = val;
    });
  }

  async function openFolder(path) {
    const r = await fetch('/api/disks/open-folder', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path }),
    });
    const j = await r.json();
    notify(j.ok ? `Abrindo no Explorer: ${path}` : j.error || 'Falha ao abrir pasta.');
  }

  async function inspectFolder(path) {
    const backdrop = document.getElementById('dp-modal-backdrop');
    const title = document.getElementById('dp-modal-title');
    const body = document.getElementById('dp-modal-body');
    if (!backdrop || !title || !body) return;
    title.textContent = `📁 ${path}`;
    body.innerHTML = '<p style="color:var(--muted);">Lendo conteúdo da pasta...</p>';
    backdrop.classList.add('open');

    const r = await fetch(`/api/disks/inspect?path=${encodeURIComponent(path)}`);
    const j = await r.json();
    if (!j.ok) {
      body.innerHTML = `<p style="color:var(--rose);">${esc(j.error || 'Erro ao inspecionar pasta.')}</p>`;
      return;
    }

    const filesRows = (j.top_files || []).length
      ? j.top_files
          .map(
            (f) => `
          <tr>
            <td class="mono">${esc(f.name)}</td>
            <td class="mono" style="color:var(--cyan);font-weight:700;">${fmtBytes(f.size_bytes)}</td>
            <td class="mono" style="color:var(--muted);">${fmtWhen(f.mtime_utc)}</td>
          </tr>`
          )
          .join('')
      : '<tr><td colspan="3" style="color:var(--muted);">Nenhum arquivo direto nesta pasta.</td></tr>';

    const subHtml = (j.subfolders || []).length
      ? j.subfolders
          .map(
            (sf) =>
              `<button class="dp-btn-xs" style="margin:3px;" data-sub="${esc(sf.path)}">📁 ${esc(sf.name)}</button>`
          )
          .join('')
      : '<span style="color:var(--muted);font-size:12px;">Sem subpastas diretas.</span>';

    body.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:12px;">
        <span class="dp-attr-badge ${isAgentAttr(j.attribution) ? 'agent' : ''}">Origem: ${esc(j.attribution)}</span>
        <button class="dp-btn-xs primary" id="dp-modal-open-exp">Abrir no Explorer</button>
      </div>
      <div style="font-weight:700;font-size:13px;margin-bottom:6px;">Subpastas Diretas (clique para navegar)</div>
      <div style="margin-bottom:14px;">${subHtml}</div>
      <div style="font-weight:700;font-size:13px;margin-bottom:6px;">Maiores Arquivos Diretos (Top 20)</div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Arquivo</th><th>Tamanho</th><th>Modificado</th></tr></thead>
          <tbody>${filesRows}</tbody>
        </table>
      </div>
    `;

    const openBtn = document.getElementById('dp-modal-open-exp');
    if (openBtn) openBtn.addEventListener('click', () => openFolder(path));
    body.querySelectorAll('button[data-sub]').forEach((b) => {
      b.addEventListener('click', () => inspectFolder(b.dataset.sub));
    });
  }

  function bindEvents() {
    document.querySelectorAll('.dp-seg-btn[data-view]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.viewMode = btn.dataset.view;
        localStorage.setItem('dp_view_mode', state.viewMode);
        if (state.lastData) renderFolders(state.lastData.folders || []);
      });
    });

    const periodSel = document.getElementById('dp-period-select');
    if (periodSel) {
      periodSel.addEventListener('change', () => {
        state.period = periodSel.value;
        loadDisks();
      });
    }

    const driveSel = document.getElementById('dp-drive-select');
    if (driveSel) {
      driveSel.addEventListener('change', () => {
        state.drive = driveSel.value;
        loadDisks();
      });
    }

    const sevSel = document.getElementById('dp-sev-select');
    if (sevSel) {
      sevSel.addEventListener('change', () => {
        state.severity = sevSel.value;
        loadDisks();
      });
    }

    const sortSel = document.getElementById('dp-sort-select');
    if (sortSel) {
      sortSel.addEventListener('change', () => {
        state.sort = sortSel.value;
        loadDisks();
      });
    }

    const searchInp = document.getElementById('dp-search-input');
    if (searchInp) {
      searchInp.addEventListener('input', () => {
        clearTimeout(state.searchTimer);
        state.searchTimer = setTimeout(() => {
          state.search = searchInp.value.trim();
          loadDisks();
        }, 200);
      });
    }

    const parentsChk = document.getElementById('dp-include-parents');
    if (parentsChk) {
      parentsChk.addEventListener('change', () => {
        state.includeParents = parentsChk.checked;
        loadDisks();
      });
    }

    const btnScan = document.getElementById('dp-btn-scan');
    if (btnScan) {
      btnScan.addEventListener('click', async () => {
        btnScan.disabled = true;
        btnScan.textContent = 'Varrendo...';
        notify('Varrendo discos em segundo plano...');
        try {
          const r = await fetch('/api/disks/scan', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ drives: state.drive }),
          });
          const j = await r.json();
          if (j.ok) {
            notify(`Varredura concluída (${j.meta.folders_indexed} pastas em ${j.meta.last_duration_sec}s).`);
          } else if (j.busy) {
            notify('Já há uma varredura em andamento...');
          }
          await loadDisks();
        } finally {
          btnScan.disabled = false;
          btnScan.textContent = 'Varrer Discos Agora';
        }
      });
    }

    const btnSaveCfg = document.getElementById('dp-btn-save-cfg');
    if (btnSaveCfg) {
      btnSaveCfg.addEventListener('click', async () => {
        const payload = {
          yellow_gb: Number(document.getElementById('dp-cfg-yellow').value || 3),
          red_gb: Number(document.getElementById('dp-cfg-red').value || 5),
          watch_trigger_mb: Number(document.getElementById('dp-cfg-trigger').value || 200),
          scan_interval_sec: Number(document.getElementById('dp-cfg-interval').value || 600),
        };
        await fetch('/api/disks/config', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        notify('Limites de semáforo de disco salvos!');
        loadDisks();
      });
    }

    const btnTestY = document.getElementById('dp-btn-test-yellow');
    if (btnTestY) {
      btnTestY.addEventListener('click', async () => {
        await fetch('/api/alarms/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ level: 'yellow', category: 'disk' }),
        });
        notify('Alarme 🟡 Amarelo de Disco disparado (verifique a bandeja do Windows).');
      });
    }

    const btnTestR = document.getElementById('dp-btn-test-red');
    if (btnTestR) {
      btnTestR.addEventListener('click', async () => {
        await fetch('/api/alarms/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ level: 'red', category: 'disk' }),
        });
        notify('Alarme 🔴 Vermelho de Disco disparado (verifique a bandeja do Windows).');
      });
    }

    const closeModal = document.getElementById('dp-modal-close');
    const backdrop = document.getElementById('dp-modal-backdrop');
    if (closeModal && backdrop) {
      closeModal.addEventListener('click', () => backdrop.classList.remove('open'));
      backdrop.addEventListener('click', (e) => {
        if (e.target === backdrop) backdrop.classList.remove('open');
      });
    }

    // Ordenação clicando nos cabeçalhos da tabela Modo Detalhes
    document.querySelectorAll('.dp-table th.sortable').forEach((th) => {
      th.addEventListener('click', () => {
        const key = th.dataset.sort;
        if (!key) return;
        state.sort = key;
        const sortSel2 = document.getElementById('dp-sort-select');
        if (sortSel2) sortSel2.value = key;
        loadDisks();
      });
    });
  }

  window.DiskPulse = {
    init() {
      bindEvents();
    },
    load: loadDisks,
    onDiskUpdate() {
      const pane = document.getElementById('tab-disks');
      if (pane && pane.classList.contains('active')) {
        loadDisks();
      }
    },
  };

  document.addEventListener('DOMContentLoaded', () => {
    window.DiskPulse.init();
  });
})();
