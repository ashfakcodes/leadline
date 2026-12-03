(() => {
  'use strict';

  const state = {
    lastRadar: null,
    lastSimulation: null,
    ws: null,
    topTokens: [],
    customTokens: [],
    hiddenSeries: new Set(),
    chartCtx: null,
    chartAnimCleanup: null,
    pendingChartReveal: false,
    controllers: {
      radar: null,
      backtest: null,
      import: null,
    },
    seqs: {
      radar: 0,
      backtest: 0,
      import: 0,
    },
  };

  const els = {
    tabs: [...document.querySelectorAll('[role="tab"]')],
    panels: [...document.querySelectorAll('[role="tabpanel"]')],
    srStatus: document.getElementById('sr-status'),
    heroSection: document.getElementById('hero-section'),
    heroCollapsible: document.getElementById('hero-collapsible'),
    heroToggleBtn: document.getElementById('hero-toggle-btn'),
    heroToggleLabel: document.getElementById('hero-toggle-label'),
    heroDoodle: document.getElementById('hero-doodle'),
    heroDoodlePre: document.getElementById('hero-doodle-pre'),
    heroDoodleTag: document.getElementById('hero-doodle-tag'),

    importWorkspace: document.getElementById('import-json-workspace'),
    btnExportJson: document.getElementById('btn-export-json'),

    radarForm: document.getElementById('radar-form'),
    radarSearch: document.getElementById('radar-search'),
    radarResolveBtn: document.getElementById('radar-resolve-btn'),
    radarSymbol: document.getElementById('radar-symbol'),
    radarSymbolHint: document.getElementById('radar-symbol-hint'),
    radarSize: document.getElementById('radar-size'),
    radarSizeDropdown: document.getElementById('radar-size-dropdown'),
    radarSizeBtn: document.getElementById('radar-size-btn'),
    radarSizeLabel: document.getElementById('radar-size-label'),
    radarSizeMenu: document.getElementById('radar-size-menu'),
    radarSizeOptions: document.getElementById('radar-size-options'),
    radarSubmit: document.getElementById('radar-submit-btn'),
    radarError: document.getElementById('radar-error'),
    radarWarnings: document.getElementById('radar-warnings'),
    radarResults: document.getElementById('radar-results'),
    radRefPrice: document.getElementById('rad-ref-price'),
    rad24h: document.getElementById('rad-24h'),
    radBestCex: document.getElementById('rad-best-cex'),
    radBestDex: document.getElementById('rad-best-dex'),
    radSpread: document.getElementById('rad-spread'),
    radEndpoints: document.getElementById('rad-endpoints'),
    venuesTable: document.getElementById('venues-table'),
    venuesTbody: document.getElementById('venues-tbody'),
    btnSnapshot: document.getElementById('btn-snapshot-to-backtest'),

    wsStatus: document.getElementById('ws-status'),
    wsLog: document.getElementById('ws-log'),
    btnWsStop: document.getElementById('btn-ws-stop'),

    btForm: document.getElementById('backtest-form'),
    btSearch: document.getElementById('bt-search'),
    btResolveBtn: document.getElementById('bt-resolve-btn'),
    btSymbol: document.getElementById('bt-symbol'),
    btSymbolHint: document.getElementById('bt-symbol-hint'),
    btStart: document.getElementById('bt-start'),
    btEnd: document.getElementById('bt-end'),
    btPresetDropdown: document.getElementById('bt-preset-dropdown'),
    btPresetBtn: document.getElementById('bt-preset-btn'),
    btPresetLabel: document.getElementById('bt-preset-label'),
    btPresetMenu: document.getElementById('bt-preset-menu'),
    btPresetOptions: document.getElementById('bt-preset-options'),
    btRangeHint: document.getElementById('bt-range-hint'),
    unitTabs: [...document.querySelectorAll('.unit-tab')],
    btCapital: document.getElementById('bt-capital'),
    btCapitalDropdown: document.getElementById('bt-capital-dropdown'),
    btCapitalBtn: document.getElementById('bt-capital-btn'),
    btCapitalLabel: document.getElementById('bt-capital-label'),
    btCapitalMenu: document.getElementById('bt-capital-menu'),
    btCapitalOptions: document.getElementById('bt-capital-options'),
    btCost: document.getElementById('bt-cost'),
    btStrategy: document.getElementById('bt-strategy'),
    csvGroup: document.getElementById('csv-upload-group'),
    btCsv: document.getElementById('bt-csv'),
    btnLoadSampleCsv: document.getElementById('btn-load-sample-csv'),
    btSubmit: document.getElementById('bt-submit-btn'),
    btError: document.getElementById('bt-error'),
    btWarnings: document.getElementById('bt-warnings'),
    btResults: document.getElementById('bt-results'),
    btDragStrip: document.getElementById('bt-drag-strip'),
    dragGross: document.getElementById('drag-gross'),
    dragNetLabel: document.getElementById('drag-net-label'),
    dragNet: document.getElementById('drag-net'),
    dragDelta: document.getElementById('drag-delta'),
    dragSharpe: document.getElementById('drag-sharpe'),
    btOosStrip: document.getElementById('bt-oos-strip'),
    oosMode: document.getElementById('oos-mode'),
    oosP4: document.getElementById('oos-p4'),
    oosP5: document.getElementById('oos-p5'),
    oosSharpe: document.getElementById('oos-sharpe'),
    btRunTitle: document.getElementById('bt-run-title'),
    btEndpoints: document.getElementById('bt-endpoints'),
    metricsTbody: document.getElementById('metrics-tbody'),
    equityChart: document.getElementById('equity-chart'),
    chartLegend: document.getElementById('chart-legend'),
    chartReadout: document.getElementById('chart-readout'),
    btnReplayChart: document.getElementById('btn-replay-chart'),
    aiModelBadge: document.getElementById('ai-model-badge'),
    aiSummary: document.getElementById('ai-exec-summary'),
    aiDiagnostics: document.getElementById('ai-diagnostics'),
    aiParams: document.getElementById('ai-params'),
    aiRules: document.getElementById('ai-rules'),
    tradesTbody: document.getElementById('trades-tbody'),
  };

  const PRESETS_BY_UNIT = {
    minute: [
      { id: '30m', label: '30M (5m bars)', ms: 30 * 60 * 1000, interval: '5m' },
      { id: '2h', label: '2H (5m bars)', ms: 2 * 3600 * 1000, interval: '5m' },
      { id: '6h', label: '6H (15m bars)', ms: 6 * 3600 * 1000, interval: '15m' },
      { id: '12h', label: '12H (15m bars)', ms: 12 * 3600 * 1000, interval: '15m' },
      { id: 'custom', label: 'Custom', ms: null, interval: '15m' },
    ],
    hour: [
      { id: '5h', label: '5H (1h bars)', ms: 5 * 3600 * 1000, interval: '1h' },
      { id: '12h', label: '12H (1h bars)', ms: 12 * 3600 * 1000, interval: '1h' },
      { id: '24h', label: '1D / 24H (1h)', ms: 24 * 3600 * 1000, interval: '1h' },
      { id: '48h', label: '2D / 48H (1h)', ms: 48 * 3600 * 1000, interval: '1h' },
      { id: '7d_1h', label: '7D (1h bars)', ms: 7 * 86400 * 1000, interval: '1h' },
      { id: 'custom', label: 'Custom', ms: null, interval: '1h' },
    ],
    day: [
      { id: '1d', label: '1D (1h bars)', ms: 86400 * 1000, interval: '1h' },
      { id: '2d', label: '2D (1h bars)', ms: 2 * 86400 * 1000, interval: '1h' },
      { id: '7d', label: '7D', ms: 7 * 86400 * 1000, interval: '1d' },
      { id: '30d', label: '30D', ms: 30 * 86400 * 1000, interval: '1d' },
      { id: '90d', label: '90D', ms: 90 * 86400 * 1000, interval: '1d' },
      { id: '180d', label: '180D', ms: 180 * 86400 * 1000, interval: '1d' },
      { id: '365d', label: '365D', ms: 365 * 86400 * 1000, interval: '1d' },
      { id: 'custom', label: 'Custom', ms: null, interval: '1d' },
    ],
  };

  let activeUnit = 'day';
  let activePresetId = '90d';
  let activeInterval = '1d';

  function toLocalDatetimeValue(date) {
    const pad = (n) => String(n).padStart(2, '0');
    return (
      `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
      `T${pad(date.getHours())}:${pad(date.getMinutes())}`
    );
  }

  function setPresetMenuOpen(open) {
    els.btPresetMenu.hidden = !open;
    els.btPresetBtn.setAttribute('aria-expanded', String(open));
  }

  function setTimeframeUnit(unit) {
    activeUnit = unit;
    els.unitTabs.forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.unit === unit)));
  }

  function convertDateInputValue(raw, targetType) {
    const val = (raw || '').trim();
    if (!val) return '';
    if (targetType === 'date') {
      return /^\d{4}-\d{2}-\d{2}/.test(val) ? val.slice(0, 10) : '';
    }
    if (/^\d{4}-\d{2}-\d{2}$/.test(val)) {
      return `${val}T00:00`;
    }
    return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(val) ? val.slice(0, 16) : '';
  }

  function applyPreset(presetId) {
    const list = PRESETS_BY_UNIT[activeUnit] || PRESETS_BY_UNIT.day;
    const preset = list.find((p) => p.id === presetId) || list[0];
    activePresetId = preset.id;
    activeInterval = preset.interval;
    els.btPresetLabel.textContent = preset.label;

    const useDateTime = activeUnit !== 'day' || preset.interval !== '1d';
    const targetType = useDateTime ? 'datetime-local' : 'date';
    const prevStart = els.btStart.value;
    const prevEnd = els.btEnd.value;
    if (els.btStart.type !== targetType) els.btStart.type = targetType;
    if (els.btEnd.type !== targetType) els.btEnd.type = targetType;

    if (preset.ms !== null) {
      const end = new Date();
      const start = new Date(end.getTime() - preset.ms);
      if (targetType === 'datetime-local') {
        els.btEnd.value = toLocalDatetimeValue(end);
        els.btStart.value = toLocalDatetimeValue(start);
      } else {
        els.btEnd.value = end.toISOString().slice(0, 10);
        els.btStart.value = start.toISOString().slice(0, 10);
      }
    } else {
      const nextStart = convertDateInputValue(prevStart, targetType);
      const nextEnd = convertDateInputValue(prevEnd, targetType);
      if (nextStart) els.btStart.value = nextStart;
      if (nextEnd) els.btEnd.value = nextEnd;
    }
    els.btRangeHint.textContent = `${preset.label} — interval ${activeInterval}`;
    renderPresetOptions(activePresetId, false);
  }

  function renderPresetOptions(preferredId = null, shouldApply = true) {
    const list = PRESETS_BY_UNIT[activeUnit] || PRESETS_BY_UNIT.day;
    const targetId = preferredId || (activeUnit === 'day' ? '90d' : list[0].id);
    els.btPresetOptions.replaceChildren();
    for (const p of list) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'preset-option';
      btn.dataset.presetId = p.id;
      btn.setAttribute('aria-pressed', String(p.id === targetId));
      btn.textContent = p.label;
      btn.addEventListener('click', () => {
        applyPreset(p.id);
        setPresetMenuOpen(false);
        els.btPresetBtn.focus();
      });
      els.btPresetOptions.appendChild(btn);
    }
    if (shouldApply) {
      applyPreset(targetId);
    }
  }

  function bindMenuDismiss(dropdownEl, menuEl, triggerEl) {
    document.addEventListener('click', (e) => {
      if (!menuEl.hidden && !dropdownEl.contains(e.target)) {
        menuEl.hidden = true;
        triggerEl.setAttribute('aria-expanded', 'false');
      }
    });
    dropdownEl.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !menuEl.hidden) {
        e.preventDefault();
        menuEl.hidden = true;
        triggerEl.setAttribute('aria-expanded', 'false');
        triggerEl.focus();
      }
    });
  }

  els.btPresetBtn.addEventListener('click', () => {
    setPresetMenuOpen(els.btPresetMenu.hidden);
  });
  bindMenuDismiss(els.btPresetDropdown, els.btPresetMenu, els.btPresetBtn);

  // ---- USD Amount Presets & Custom Input (Radar Order Size + Backtest Capital) ----
  const AMOUNT_PRESETS = [
    { id: '1000', label: '$1,000', short: '$1k', value: 1000 },
    { id: '5000', label: '$5,000', short: '$5k', value: 5000 },
    { id: '10000', label: '$10,000', short: '$10k', value: 10000 },
    { id: '25000', label: '$25,000', short: '$25k', value: 25000 },
    { id: '50000', label: '$50,000', short: '$50k', value: 50000 },
    { id: '100000', label: '$100,000', short: '$100k', value: 100000 },
    { id: 'custom', label: 'Custom', short: 'Custom', value: null },
  ];

  function createAmountPresetControl({ inputEl, dropdownEl, btnEl, labelEl, menuEl, optionsEl }) {
    function renderOptions(activeId) {
      optionsEl.replaceChildren();
      for (const p of AMOUNT_PRESETS) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'preset-option';
        btn.setAttribute('aria-pressed', String(p.id === activeId));
        btn.textContent = p.label;
        btn.addEventListener('click', () => {
          menuEl.hidden = true;
          btnEl.setAttribute('aria-expanded', 'false');
          if (p.value !== null) {
            inputEl.value = String(p.value);
            labelEl.textContent = p.short;
            renderOptions(p.id);
            btnEl.focus();
          } else {
            labelEl.textContent = 'Custom';
            renderOptions('custom');
            inputEl.focus();
            inputEl.select();
          }
        });
        optionsEl.appendChild(btn);
      }
    }

    function syncFromInput() {
      const val = Number(inputEl.value);
      const match = AMOUNT_PRESETS.find((p) => p.value === val);
      labelEl.textContent = match ? match.short : 'Custom';
      renderOptions(match ? match.id : 'custom');
    }

    btnEl.addEventListener('click', () => {
      const opening = menuEl.hidden;
      menuEl.hidden = !opening;
      btnEl.setAttribute('aria-expanded', String(opening));
    });
    bindMenuDismiss(dropdownEl, menuEl, btnEl);
    inputEl.addEventListener('input', syncFromInput);
    syncFromInput();

    return { syncFromInput };
  }

  createAmountPresetControl({
    inputEl: els.radarSize,
    dropdownEl: els.radarSizeDropdown,
    btnEl: els.radarSizeBtn,
    labelEl: els.radarSizeLabel,
    menuEl: els.radarSizeMenu,
    optionsEl: els.radarSizeOptions,
  });

  const btCapitalControl = createAmountPresetControl({
    inputEl: els.btCapital,
    dropdownEl: els.btCapitalDropdown,
    btnEl: els.btCapitalBtn,
    labelEl: els.btCapitalLabel,
    menuEl: els.btCapitalMenu,
    optionsEl: els.btCapitalOptions,
  });

  els.unitTabs.forEach((btn) => {
    btn.addEventListener('click', () => {
      setTimeframeUnit(btn.dataset.unit);
      renderPresetOptions();
    });
  });

  [els.btStart, els.btEnd].forEach((input) => {
    input.addEventListener('change', () => {
      activePresetId = 'custom';
      els.btPresetLabel.textContent = 'Custom';
      const isDateOnly = els.btStart.type === 'date';
      activeInterval = isDateOnly ? '1d' : (activeUnit === 'minute' ? '15m' : '1h');
      els.btRangeHint.textContent = `Custom window — interval ${activeInterval}`;
      renderPresetOptions('custom', false);
    });
  });

  function setDefaultDates() {
    renderPresetOptions('90d');
  }

  function fmtUsd(val, digits = 2) {
    if (val === null || val === undefined || val === '') return '--';
    const num = Number(val);
    if (!Number.isFinite(num)) return '--';
    const d = Math.abs(num) > 0 && Math.abs(num) < 0.01 ? 6 : digits;
    return `$${num.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d })}`;
  }

  function fmtSignedPct(val) {
    if (val === null || val === undefined || val === '') return '--';
    const n = Number(val);
    if (!Number.isFinite(n)) return '--';
    return `${n >= 0 ? '+' : ''}${n.toFixed(2)}%`;
  }

  function announce(msg) {
    els.srStatus.textContent = msg;
  }

  function buildCellsRow(cells) {
    const tr = document.createElement('tr');
    for (const c of cells) {
      const td = document.createElement('td');
      if (c.dataValue !== undefined) td.dataset.value = String(c.dataValue);
      if (c.cls) td.className = c.cls;
      if (c.child) {
        td.appendChild(c.child);
      } else {
        td.textContent = c.text;
      }
      tr.appendChild(td);
    }
    return tr;
  }

  function setHeroCollapsed(collapsed) {
    if (!els.heroSection || !els.heroCollapsible || !els.heroToggleBtn) return;
    if (collapsed) {
      els.heroToggleBtn.hidden = false;
    }
    els.heroSection.classList.toggle('is-collapsed', collapsed);
    els.heroCollapsible.inert = collapsed;
    els.heroToggleBtn.setAttribute('aria-expanded', String(!collapsed));
    if (els.heroToggleLabel) {
      els.heroToggleLabel.textContent = collapsed ? 'show overview' : 'hide overview';
    }
  }

  if (els.heroToggleBtn) {
    els.heroToggleBtn.addEventListener('click', () => {
      const currentlyCollapsed = els.heroSection.classList.contains('is-collapsed');
      setHeroCollapsed(!currentlyCollapsed);
    });
  }

  function scrollChartIntoView() {
    const btPanel = els.panels[1];
    if (btPanel && btPanel.hasAttribute('hidden')) return;
    const chartTarget = els.equityChart.closest('.chart-block') || els.equityChart;
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    window.requestAnimationFrame(() => {
      if (btPanel && btPanel.hasAttribute('hidden')) return;
      chartTarget.scrollIntoView({
        behavior: reduceMotion ? 'auto' : 'smooth',
        block: 'center',
      });
    });
  }

  // ---- Tabs (with keyboard & beforematch support) ----
  function selectTab(targetTab, moveFocus = false) {
    setHeroCollapsed(true);
    els.tabs.forEach((tab, idx) => {
      const active = tab === targetTab;
      tab.setAttribute('aria-selected', String(active));
      tab.setAttribute('tabindex', active ? '0' : '-1');
      tab.toggleAttribute('focusgroupstart', active);
      const panel = els.panels[idx];
      if (active) {
        panel.removeAttribute('hidden');
        panel.setAttribute('tabindex', '0');
        if (idx === 1 && state.pendingChartReveal && state.lastSimulation) {
          state.pendingChartReveal = false;
          window.requestAnimationFrame(() => {
            if (state.lastSimulation && !panel.hasAttribute('hidden')) {
              renderEquityChart(state.lastSimulation, true);
              scrollChartIntoView();
            }
          });
        }
      } else {
        panel.setAttribute('hidden', 'until-found');
        panel.removeAttribute('tabindex');
      }
    });
    if (moveFocus) {
      targetTab.focus();
    }
  }

  els.tabs.forEach((tab, idx) => {
    tab.addEventListener('click', () => selectTab(tab));
    tab.addEventListener('keydown', (e) => {
      if (Object.hasOwn(HTMLElement.prototype, 'focusGroup')) return;
      let nextIdx = null;
      if (e.key === 'ArrowRight') nextIdx = (idx + 1) % els.tabs.length;
      if (e.key === 'ArrowLeft') nextIdx = (idx - 1 + els.tabs.length) % els.tabs.length;
      if (e.key === 'Home') nextIdx = 0;
      if (e.key === 'End') nextIdx = els.tabs.length - 1;
      if (nextIdx !== null) {
        e.preventDefault();
        selectTab(els.tabs[nextIdx], true);
      }
    });
  });

  els.panels.forEach((panel, idx) => {
    panel.addEventListener('beforematch', () => selectTab(els.tabs[idx]));
  });

  // ---- Shared Top-100 & Contract Token Pickers ----
  const pickers = [];

  function formatTokenLabel(tok) {
    const rankPrefix = tok.rank ? `#${tok.rank} ` : '[resolved] ';
    const addrSuffix = tok.contract_address
      ? ` (${tok.platform_name || 'contract'}: ${tok.contract_address.slice(0, 6)}...${tok.contract_address.slice(-4)})`
      : '';
    return `${rankPrefix}${tok.symbol} — ${tok.name}${addrSuffix}`;
  }

  function createTokenPicker({ selectEl, searchEl, resolveBtn, hintEl, errorEl, defaultHint }) {
    function getSelected() {
      const opt = selectEl.selectedOptions[0];
      if (!opt) return { symbol: 'SOL', cmc_id: null };
      const rawId = opt.dataset.cmcId;
      return {
        symbol: opt.value,
        cmc_id: rawId ? Number(rawId) : null,
      };
    }

    function render(preferredCmcId = null, preferredSymbol = null) {
      const prev = getSelected();
      const targetId = preferredCmcId ?? prev.cmc_id;
      const targetSym = preferredSymbol ?? prev.symbol;
      const q = searchEl.value.trim().toLowerCase();

      const combined = [...state.customTokens, ...state.topTokens];
      const filtered = q
        ? combined.filter((t) => {
            const addr = (t.contract_address || '').toLowerCase();
            return (
              t.symbol.toLowerCase().includes(q) ||
              t.name.toLowerCase().includes(q) ||
              (addr && addr.includes(q))
            );
          })
        : combined;

      selectEl.replaceChildren();
      if (!filtered.length) {
        const emptyOpt = document.createElement('option');
        emptyOpt.value = '';
        emptyOpt.textContent = 'No top-100 match — click resolve to search CMC';
        selectEl.appendChild(emptyOpt);
        return;
      }

      for (const tok of filtered) {
        const opt = document.createElement('option');
        opt.value = tok.symbol;
        if (tok.cmc_id) opt.dataset.cmcId = String(tok.cmc_id);
        opt.textContent = formatTokenLabel(tok);
        if ((targetId && tok.cmc_id === targetId) || (!targetId && tok.symbol === targetSym)) {
          opt.selected = true;
        }
        selectEl.appendChild(opt);
      }
    }

    let resolveController = null;
    let resolveSeq = 0;

    async function resolveQuery() {
      const q = searchEl.value.trim();
      if (!q) {
        render();
        return;
      }
      setHeroCollapsed(true);
      if (resolveController) {
        resolveController.abort();
      }
      resolveController = new AbortController();
      const seq = ++resolveSeq;
      errorEl.hidden = true;
      resolveBtn.disabled = true;
      resolveBtn.textContent = 'resolving...';
      try {
        const body = await fetchJson(`/api/tokens/resolve?q=${encodeURIComponent(q)}`, {
          signal: resolveController.signal,
        });
        if (seq !== resolveSeq) return;
        selectOrInsertToken(body.token, apiTargetPicker);
        hintEl.textContent = `Matched (${body.matched_by}): ${body.token.symbol} — ${body.token.name}`;
        announce(`Resolved ${body.token.symbol} (${body.token.name})`);
      } catch (err) {
        if (err.name === 'AbortError' || seq !== resolveSeq) return;
        errorEl.textContent = err.message;
        errorEl.hidden = false;
      } finally {
        if (seq === resolveSeq) {
          resolveBtn.disabled = false;
          resolveBtn.textContent = 'resolve';
        }
      }
    }

    const apiTargetPicker = { render, getSelected, hintEl, defaultHint, searchEl };

    searchEl.addEventListener('input', () => {
      hintEl.textContent = defaultHint;
      render();
    });

    searchEl.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing) {
        e.preventDefault();
        resolveQuery();
      }
    });

    resolveBtn.addEventListener('click', resolveQuery);
    pickers.push(apiTargetPicker);
    return apiTargetPicker;
  }

  function extractApiError(body, status) {
    const detail = body && body.detail;
    if (Array.isArray(detail)) {
      return detail
        .map((item) => (typeof item === 'string' ? item : item?.msg || JSON.stringify(item)))
        .join('; ') || `HTTP ${status}`;
    }
    if (detail && typeof detail === 'object') {
      return detail.msg || JSON.stringify(detail);
    }
    return detail || `HTTP ${status}`;
  }

  async function fetchJson(url, options = {}) {
    const res = await fetch(url, options);
    const raw = await res.text();
    let body = null;
    if (raw) {
      try {
        body = JSON.parse(raw);
      } catch {
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}: ${raw.slice(0, 120) || res.statusText || 'Request failed'}`);
        }
        throw new Error('Unexpected non-JSON response from server.');
      }
    }
    if (!res.ok) {
      throw new Error(extractApiError(body, res.status));
    }
    return body;
  }

  function startRequest(key) {
    if (state.controllers[key]) {
      state.controllers[key].abort();
    }
    const controller = new AbortController();
    state.controllers[key] = controller;
    const seq = ++state.seqs[key];
    return { controller, seq };
  }

  function selectOrInsertToken(tok, targetPicker) {
    const sameToken = (a, b) => (a.cmc_id && b.cmc_id ? a.cmc_id === b.cmc_id : a.symbol === b.symbol);
    const inTop = state.topTokens.some((t) => sameToken(t, tok));
    const inCustom = state.customTokens.some((t) => sameToken(t, tok));
    if (!inTop && !inCustom) {
      state.customTokens.unshift(tok);
    }
    if (targetPicker) {
      targetPicker.searchEl.value = '';
      targetPicker.render(tok.cmc_id, tok.symbol);
    }
    for (const p of pickers) {
      if (p !== targetPicker) p.render();
    }
  }

  const radarPicker = createTokenPicker({
    selectEl: els.radarSymbol,
    searchEl: els.radarSearch,
    resolveBtn: els.radarResolveBtn,
    hintEl: els.radarSymbolHint,
    errorEl: els.radarError,
    defaultHint: 'Select top 100 or paste contract + resolve',
  });

  const btPicker = createTokenPicker({
    selectEl: els.btSymbol,
    searchEl: els.btSearch,
    resolveBtn: els.btResolveBtn,
    hintEl: els.btSymbolHint,
    errorEl: els.btError,
    defaultHint: 'Top 100 or contract-resolved vs. BTC',
  });

  async function loadTopTokens() {
    try {
      const tokens = await fetchJson('/api/tokens/top?limit=100');
      if (Array.isArray(tokens) && tokens.length) {
        state.topTokens = tokens;
        for (const p of pickers) {
          const cur = p.getSelected();
          p.render(cur.cmc_id, cur.symbol || 'SOL');
        }
      }
    } catch (err) {
      // Keep default SOL fallback option if network/API key isn't active yet
      console.warn('Top tokens load skipped:', err.message);
    }
  }

  // ---- Sortable Table (invoker commands + fallback + moveBefore) ----
  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

  function sortVenuesTable(button) {
    const th = button.closest('th');
    const tbody = els.venuesTbody;
    const direction = th.getAttribute('aria-sort') === 'ascending' ? 'descending' : 'ascending';
    for (const header of els.venuesTable.tHead.rows[0].cells) {
      header.removeAttribute('aria-sort');
    }
    th.setAttribute('aria-sort', direction);

    const colIdx = th.cellIndex;
    const type = th.dataset.type || 'text';
    const factor = direction === 'ascending' ? 1 : -1;
    const rows = [...tbody.rows];
    rows.sort((a, b) => {
      const va = a.cells[colIdx].dataset.value ?? a.cells[colIdx].textContent.trim();
      const vb = b.cells[colIdx].dataset.value ?? b.cells[colIdx].textContent.trim();
      if (type === 'number') {
        return factor * (Number(va) - Number(vb));
      }
      return factor * collator.compare(va, vb);
    });

    for (const row of rows) {
      if (typeof tbody.moveBefore === 'function') {
        tbody.moveBefore(row, null);
      } else {
        tbody.appendChild(row);
      }
    }
    announce(`Sorted venues by ${button.textContent.trim()}, ${direction}, ${rows.length} rows`);
  }

  els.venuesTable.addEventListener('command', (event) => {
    if (event.command === '--sort' && event.source) {
      sortVenuesTable(event.source);
    }
  });

  if (!('commandForElement' in HTMLButtonElement.prototype)) {
    for (const btn of els.venuesTable.tHead.querySelectorAll('button[command="--sort"]')) {
      btn.addEventListener('click', () => sortVenuesTable(btn));
    }
  }

  // ---- Tab 1: Radar ----
  function renderRadar(data) {
    state.lastRadar = data;
    els.radarResults.hidden = false;
    els.radRefPrice.textContent = fmtUsd(data.reference_price_usd);

    els.rad24h.textContent = fmtSignedPct(data.change_24h_pct);
    els.rad24h.className = `kv-val ${data.change_24h_pct >= 0 ? 'val-pos' : 'val-neg'}`;

    els.radBestCex.textContent = data.best_cex
      ? `${data.best_cex.est_total_cost_bps.toFixed(1)} bps (${data.best_cex.exchange_name})`
      : 'n/a';
    els.radBestDex.textContent = data.best_dex
      ? `${data.best_dex.est_total_cost_bps.toFixed(1)} bps (${data.best_dex.exchange_name})`
      : 'n/a';
    els.radSpread.textContent = data.cex_dex_spread_bps !== null
      ? `${data.cex_dex_spread_bps >= 0 ? '+' : ''}${data.cex_dex_spread_bps.toFixed(1)} bps`
      : 'n/a';
    els.radEndpoints.textContent = data.endpoints_used.join(' | ');

    if (data.warnings && data.warnings.length) {
      els.radarWarnings.textContent = data.warnings.join(' | ');
      els.radarWarnings.hidden = false;
    } else {
      els.radarWarnings.hidden = true;
    }

    const headers = [...els.venuesTable.tHead.rows[0].cells];
    headers.forEach((header, idx) => {
      if (idx === 6) {
        header.setAttribute('aria-sort', 'ascending');
      } else {
        header.removeAttribute('aria-sort');
      }
    });

    els.venuesTbody.replaceChildren();
    for (const v of data.venues) {
      let streamCell;
      if (v.venue_type === 'DEX' && v.pair_address && v.network_slug) {
        const wsBtn = document.createElement('button');
        wsBtn.type = 'button';
        wsBtn.className = 'btn-ghost';
        wsBtn.textContent = 'stream';
        wsBtn.addEventListener('click', () => connectDexWs(v.network_slug, v.pair_address, v.pair));
        streamCell = { child: wsBtn };
      } else {
        streamCell = { text: '--' };
      }

      const tr = buildCellsRow([
        {
          dataValue: v.venue_type,
          text: v.venue_type,
          cls: v.venue_type === 'DEX' ? 'badge-dex' : 'badge-cex',
        },
        { dataValue: v.exchange_name, text: v.exchange_name },
        {
          dataValue: `${v.pair} ${v.network}`,
          text: v.venue_type === 'DEX' ? `${v.pair} (${v.network})` : v.pair,
        },
        { dataValue: v.price_usd, text: fmtUsd(v.price_usd, 4) },
        {
          dataValue: v.liquidity_usd ?? -1,
          text: v.liquidity_usd !== null ? fmtUsd(v.liquidity_usd, 0) : '--',
        },
        {
          dataValue: v.spread_vs_ref_bps,
          text: `${v.spread_vs_ref_bps >= 0 ? '+' : ''}${v.spread_vs_ref_bps.toFixed(1)}`,
        },
        { dataValue: v.est_total_cost_bps, text: v.est_total_cost_bps.toFixed(1) },
        streamCell,
      ]);
      els.venuesTbody.appendChild(tr);
    }
  }

  els.radarForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!els.radarForm.reportValidity()) return;
    setHeroCollapsed(true);

    const picked = radarPicker.getSelected();
    const payload = {
      symbol: picked.symbol,
      cmc_id: picked.cmc_id,
      order_size_usd: Number(document.getElementById('radar-size').value),
      network_slug: document.getElementById('radar-network').value.trim() || null,
    };

    const { controller, seq } = startRequest('radar');
    els.radarError.hidden = true;
    els.radarSubmit.disabled = true;
    els.radarSubmit.textContent = 'scanning...';

    try {
      const body = await fetchJson('/api/radar', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal: controller.signal,
      });
      if (seq !== state.seqs.radar) return;
      renderRadar(body);
      announce(`Loaded ${body.venues.length} execution venues for ${body.symbol}`);
    } catch (err) {
      if (err.name === 'AbortError' || seq !== state.seqs.radar) return;
      els.radarError.textContent = err.message;
      els.radarError.hidden = false;
    } finally {
      if (seq === state.seqs.radar) {
        els.radarSubmit.disabled = false;
        els.radarSubmit.textContent = 'scan venues';
      }
    }
  });

  // ---- WebSocket DEX Relay ----
  const WS_MAX_LINES = 80;

  function prependWsLog(line) {
    const existing = els.wsLog.textContent ? els.wsLog.textContent.split('\n') : [];
    const lines = [line, ...existing].slice(0, WS_MAX_LINES);
    els.wsLog.textContent = lines.join('\n');
  }

  function disconnectDexWs() {
    const prev = state.ws;
    state.ws = null;
    if (prev) {
      prev.close();
    }
    els.btnWsStop.hidden = true;
    els.wsStatus.textContent = 'disconnected';
  }

  function connectDexWs(networkSlug, pairAddress, label) {
    setHeroCollapsed(true);
    disconnectDexWs();
    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
    const url = `${proto}://${window.location.host}/ws/dex?network_slug=${encodeURIComponent(networkSlug)}&pair_address=${encodeURIComponent(pairAddress)}`;
    els.wsStatus.textContent = `connecting ${label}...`;
    els.wsLog.textContent = `> subscribing ${networkSlug}:${pairAddress}`;
    els.btnWsStop.hidden = false;

    const ws = new WebSocket(url);
    state.ws = ws;

    ws.onmessage = (evt) => {
      if (state.ws !== ws) return;
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === 'status') {
          els.wsStatus.textContent = msg.message;
        } else if (msg.type === 'error') {
          els.wsStatus.textContent = 'stream error';
          prependWsLog(`[err] ${msg.message}`);
        } else {
          prependWsLog(`${new Date().toISOString()} ${JSON.stringify(msg.payload)}`);
        }
      } catch {
        prependWsLog(`${evt.data}`);
      }
    };

    ws.onerror = () => {
      if (state.ws !== ws) return;
      els.wsStatus.textContent = 'stream error';
      prependWsLog('[err] WebSocket connection error');
    };

    ws.onclose = () => {
      if (state.ws !== ws) return;
      state.ws = null;
      els.btnWsStop.hidden = true;
      if (els.wsStatus.textContent.startsWith('connecting') || els.wsStatus.textContent.startsWith('Subscribed')) {
        els.wsStatus.textContent = 'closed';
      }
    };
  }

  els.btnWsStop.addEventListener('click', disconnectDexWs);

  els.btnSnapshot.addEventListener('click', () => {
    if (!state.lastRadar) return;
    selectOrInsertToken(
      {
        cmc_id: state.lastRadar.cmc_id ?? null,
        symbol: state.lastRadar.symbol,
        name: state.lastRadar.name || state.lastRadar.symbol,
      },
      btPicker,
    );
    const rawOrder = Number(state.lastRadar.order_size_usd);
    const snapSize = Number.isFinite(rawOrder) ? Math.max(rawOrder, 100) : 10000;
    els.btCapital.value = snapSize.toFixed(2).replace(/\.?0+$/, '');
    btCapitalControl.syncFromInput();
    const rawCost = Number(state.lastRadar.recommended_cost_bps);
    const snapCost = Number.isFinite(rawCost) ? Math.min(Math.max(rawCost, 0), 2000) : 15;
    els.btCost.value = String(snapCost);
    if (els.btStrategy.value === 'custom_csv' && !els.btCsv.value.trim()) {
      els.btStrategy.value = 'momentum_crossover';
    }
    selectTab(els.tabs[1], true);
    announce(
      `Running backtest for ${state.lastRadar.symbol} ($${snapSize.toLocaleString()}) at ${snapCost} bps`
    );
    els.btForm.requestSubmit();
  });

  // ---- Tab 2: Backtester & Simulation Preview ----
  els.btStrategy.addEventListener('change', () => {
    if (els.btStrategy.value !== 'custom_csv') {
      els.csvGroup.open = false;
    }
  });

  els.btnLoadSampleCsv.addEventListener('click', () => {
    setHeroCollapsed(true);
    const startRaw = (els.btStart.value || '2026-09-01').slice(0, 10);
    const endRaw = (els.btEnd.value || '2026-11-29').slice(0, 10);
    const eMs = Date.parse(`${endRaw}T00:00:00Z`) || Date.now();
    let sMs = Date.parse(`${startRaw}T00:00:00Z`);
    if (Number.isNaN(sMs) || eMs - sMs < 5 * 86400 * 1000) {
      setTimeframeUnit('day');
      renderPresetOptions('30d', true);
      sMs = eMs - 30 * 86400 * 1000;
      els.btStart.value = new Date(sMs).toISOString().slice(0, 10);
      els.btEnd.value = new Date(eMs).toISOString().slice(0, 10);
    }
    const span = eMs - sMs;
    const fmtD = (ms) => new Date(ms).toISOString().slice(0, 10);
    const cap = Number(els.btCapital.value) || 10000;
    const half = Math.round(cap * 0.5);

    els.btCsv.value = [
      'entry_date,exit_date,side,size_usd',
      `${fmtD(sMs + span * 0.08)},${fmtD(sMs + span * 0.28)},LONG,${half}`,
      `${fmtD(sMs + span * 0.36)},${fmtD(sMs + span * 0.58)},SHORT,${half}`,
      `${fmtD(sMs + span * 0.65)},${fmtD(sMs + span * 0.92)},LONG,${cap}`,
    ].join('\n');
    els.btStrategy.value = 'custom_csv';
    els.csvGroup.open = true;
    announce('Loaded 3 sample trades into CSV journal and selected custom_csv mode');
  });

  function updateChartCrosshair(barIdx, shouldAnnounce = false) {
    const ctx = state.chartCtx;
    if (!ctx || !ctx.baseCurve.length) return;
    const idx = Math.max(0, Math.min(barIdx, ctx.baseCurve.length - 1));
    ctx.activeIdx = idx;

    const x = ctx.baseCurve.length > 1
      ? ctx.padL + (idx / (ctx.baseCurve.length - 1)) * ctx.plotW
      : ctx.padL + ctx.plotW / 2;

    ctx.crosshair.setAttribute('x1', x.toFixed(1));
    ctx.crosshair.setAttribute('x2', x.toFixed(1));
    ctx.crosshair.removeAttribute('visibility');

    ctx.markers.forEach(({ dot, series }) => {
      const val = series.points[idx];
      if (!Number.isFinite(val)) {
        dot.setAttribute('visibility', 'hidden');
        return;
      }
      const y = ctx.padT + ((ctx.maxV - val) / ctx.span) * ctx.plotH;
      dot.setAttribute('cx', x.toFixed(1));
      dot.setAttribute('cy', y.toFixed(1));
      dot.removeAttribute('visibility');
    });

    const bar = ctx.baseCurve[idx];
    els.chartReadout.replaceChildren();
    const metaChip = document.createElement('span');
    metaChip.className = 'readout-chip';
    const fgTxt = bar.fear_greed !== null && bar.fear_greed !== undefined ? ` | F&G ${bar.fear_greed}` : '';
    metaChip.textContent = `${bar.date} | ${ctx.symbol} ${fmtUsd(bar.price, 4)}${fgTxt}`;
    els.chartReadout.appendChild(metaChip);

    for (const s of ctx.visibleSeries) {
      const val = s.points[idx];
      if (!Number.isFinite(val)) continue;
      const retPct = ctx.initialCap > 0 ? ((val / ctx.initialCap) - 1) * 100 : 0;
      const chip = document.createElement('span');
      chip.className = 'readout-chip';
      const sw = document.createElement('span');
      sw.className = 'legend-swatch';
      sw.style.backgroundColor = s.color;
      const labelTxt = document.createTextNode(
        `${s.label}: ${fmtUsd(val, 0)} (${fmtSignedPct(retPct)})`
      );
      chip.append(sw, labelTxt);
      els.chartReadout.appendChild(chip);
    }

    if (shouldAnnounce) {
      announce([...els.chartReadout.children].map((el) => el.textContent).join(' | '));
    }
  }

  function renderEquityChart(artifact, animate = true) {
    if (typeof state.chartAnimCleanup === 'function') {
      state.chartAnimCleanup();
      state.chartAnimCleanup = null;
    }
    const svg = els.equityChart;
    svg.replaceChildren();
    els.chartLegend.replaceChildren();

    const seriesDefs = [
      ...artifact.passes.map((p, idx) => ({
        label: p.name,
        color: ['#768390', '#58a6ff', '#d29922', '#d3d3ff'][idx % 4],
        points: p.equity_curve.map((pt) => pt.equity),
      })),
    ];

    if (artifact.ai_counterfactual_pass) {
      seriesDefs.push({
        label: 'AI Counterfactual',
        color: '#f0883e',
        points: artifact.ai_counterfactual_pass.equity_curve.map((pt) => pt.equity),
      });
    }

    const baseCurve = artifact.passes[0]?.equity_curve || [];
    if (baseCurve.some((pt) => Number.isFinite(pt.btc_equity))) {
      seriesDefs.push({
        label: 'BTC Hold Benchmark',
        color: '#a371f7',
        points: baseCurve.map((pt) => pt.btc_equity),
      });
    }

    for (const s of seriesDefs) {
      const hidden = state.hiddenSeries.has(s.label);
      const item = document.createElement('button');
      item.type = 'button';
      item.className = 'legend-item';
      item.setAttribute('aria-pressed', String(!hidden));
      const sw = document.createElement('span');
      sw.className = 'legend-swatch';
      sw.style.backgroundColor = s.color;
      item.append(sw, document.createTextNode(s.label));
      item.addEventListener('click', () => {
        if (state.hiddenSeries.has(s.label)) {
          state.hiddenSeries.delete(s.label);
        } else if (state.hiddenSeries.size < seriesDefs.length - 1) {
          state.hiddenSeries.add(s.label);
        }
        renderEquityChart(artifact, false);
      });
      els.chartLegend.appendChild(item);
    }

    const visibleSeries = seriesDefs.filter((s) => !state.hiddenSeries.has(s.label));
    const activeSeries = visibleSeries.length ? visibleSeries : seriesDefs;
    const allVals = activeSeries.flatMap((s) => s.points).filter((v) => Number.isFinite(v));
    if (!allVals.length || !baseCurve.length) {
      state.chartCtx = null;
      els.chartReadout.textContent = 'No finite equity data available.';
      return;
    }

    let minV = Infinity;
    let maxV = -Infinity;
    for (const v of allVals) {
      if (v < minV) minV = v;
      if (v > maxV) maxV = v;
    }
    if (maxV === minV) {
      const flatPad = Math.max(Math.abs(maxV) * 0.05, 1);
      minV -= flatPad;
      maxV += flatPad;
    }
    const span = maxV - minV;

    const W = 920;
    const H = 300;
    const padL = 68;
    const padR = 16;
    const padT = 16;
    const padB = 30;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const ns = 'http://www.w3.org/2000/svg';
    for (let g = 0; g <= 4; g++) {
      const y = padT + (plotH * g) / 4;
      const val = maxV - (span * g) / 4;
      const line = document.createElementNS(ns, 'line');
      line.setAttribute('x1', String(padL));
      line.setAttribute('x2', String(W - padR));
      line.setAttribute('y1', String(y));
      line.setAttribute('y2', String(y));
      line.setAttribute('stroke', '#21262d');
      line.setAttribute('stroke-width', '1');
      svg.appendChild(line);

      const txt = document.createElementNS(ns, 'text');
      txt.setAttribute('x', String(padL - 8));
      txt.setAttribute('y', String(y + 4));
      txt.setAttribute('text-anchor', 'end');
      txt.setAttribute('fill', '#768390');
      txt.setAttribute('font-size', '11');
      txt.setAttribute('font-family', 'ui-monospace, monospace');
      txt.textContent = `$${Math.round(val).toLocaleString()}`;
      svg.appendChild(txt);
    }

    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const btPanel = els.panels[1];
    const panelVisible = (!btPanel || !btPanel.hasAttribute('hidden')) && els.equityChart.isConnected;
    state.pendingChartReveal = Boolean(animate && !panelVisible);
    const shouldAnimatePaths = Boolean(animate && panelVisible && !reduceMotion);
    const markers = [];
    const pendingDraws = [];

    for (const s of activeSeries) {
      const cmds = [];
      let segOpen = false;
      let singlePoint = null;
      let finiteCount = 0;
      const nPts = s.points.length;

      for (let i = 0; i < nPts; i++) {
        const val = s.points[i];
        if (!Number.isFinite(val)) {
          segOpen = false;
          continue;
        }
        const x = nPts > 1 ? padL + (i / (nPts - 1)) * plotW : padL + plotW / 2;
        const y = padT + ((maxV - val) / span) * plotH;
        cmds.push(`${segOpen ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)}`);
        segOpen = true;
        finiteCount += 1;
        singlePoint = { x, y };
      }

      if (finiteCount >= 2) {
        const path = document.createElementNS(ns, 'path');
        path.setAttribute('d', cmds.join(' '));
        path.setAttribute('fill', 'none');
        path.setAttribute('stroke', s.color);
        path.setAttribute('stroke-width', s.label.includes('Net') || s.label.includes('AI') ? '2.2' : '1.4');
        svg.appendChild(path);

        if (shouldAnimatePaths && typeof path.getTotalLength === 'function' && typeof path.animate === 'function') {
          try {
            const len = Math.max(path.getTotalLength(), 1);
            path.style.strokeDasharray = `${len}`;
            path.style.strokeDashoffset = `${len}`;
            pendingDraws.push({ path, len, index: pendingDraws.length });
          } catch {
            // Render static SVG path when layout geometry isn't measurable yet
          }
        }
      } else if (finiteCount === 1 && singlePoint) {
        const ptCircle = document.createElementNS(ns, 'circle');
        ptCircle.setAttribute('cx', singlePoint.x.toFixed(1));
        ptCircle.setAttribute('cy', singlePoint.y.toFixed(1));
        ptCircle.setAttribute('r', '4');
        ptCircle.setAttribute('fill', s.color);
        ptCircle.setAttribute('stroke', '#0b0d10');
        ptCircle.setAttribute('stroke-width', '1.5');
        svg.appendChild(ptCircle);
      }

      const dot = document.createElementNS(ns, 'circle');
      dot.setAttribute('r', '4');
      dot.setAttribute('fill', s.color);
      dot.setAttribute('stroke', '#0b0d10');
      dot.setAttribute('stroke-width', '1.5');
      dot.setAttribute('visibility', 'hidden');
      dot.style.pointerEvents = 'none';
      markers.push({ dot, series: s });
    }

    if (baseCurve.length === 1) {
      const lbl = document.createElementNS(ns, 'text');
      lbl.setAttribute('x', String(padL + plotW / 2));
      lbl.setAttribute('y', String(H - 8));
      lbl.setAttribute('text-anchor', 'middle');
      lbl.setAttribute('fill', '#768390');
      lbl.setAttribute('font-size', '11');
      lbl.setAttribute('font-family', 'ui-monospace, monospace');
      lbl.textContent = baseCurve[0].date;
      svg.appendChild(lbl);
    } else if (baseCurve.length >= 2) {
      for (const [idx, anchor] of [[0, 'start'], [baseCurve.length - 1, 'end']]) {
        const x = idx === 0 ? padL : W - padR;
        const lbl = document.createElementNS(ns, 'text');
        lbl.setAttribute('x', String(x));
        lbl.setAttribute('y', String(H - 8));
        lbl.setAttribute('text-anchor', anchor);
        lbl.setAttribute('fill', '#768390');
        lbl.setAttribute('font-size', '11');
        lbl.setAttribute('font-family', 'ui-monospace, monospace');
        lbl.textContent = baseCurve[idx].date;
        svg.appendChild(lbl);
      }
    }

    const oosSplitDate = artifact.oos_validation?.validation_mode === 'out_of_sample_60_40'
      ? artifact.oos_validation.split_date
      : null;
    if (oosSplitDate && baseCurve.length >= 2) {
      const splitIdx = baseCurve.findIndex((pt) => pt.date >= oosSplitDate);
      if (splitIdx > 0 && splitIdx < baseCurve.length - 1) {
        const splitX = padL + (splitIdx / (baseCurve.length - 1)) * plotW;
        const splitLine = document.createElementNS(ns, 'line');
        splitLine.setAttribute('x1', splitX.toFixed(1));
        splitLine.setAttribute('x2', splitX.toFixed(1));
        splitLine.setAttribute('y1', String(padT));
        splitLine.setAttribute('y2', String(padT + plotH));
        splitLine.setAttribute('stroke', '#f0883e');
        splitLine.setAttribute('stroke-width', '1');
        splitLine.setAttribute('stroke-dasharray', '4 4');
        svg.appendChild(splitLine);

        const nearRight = splitX > W - padR - 64;
        const splitLbl = document.createElementNS(ns, 'text');
        splitLbl.setAttribute('x', (nearRight ? splitX - 5 : splitX + 5).toFixed(1));
        splitLbl.setAttribute('y', String(padT + 12));
        splitLbl.setAttribute('text-anchor', nearRight ? 'end' : 'start');
        splitLbl.setAttribute('fill', '#f0883e');
        splitLbl.setAttribute('font-size', '10');
        splitLbl.setAttribute('font-family', 'ui-monospace, monospace');
        splitLbl.textContent = 'OOS 40%';
        svg.appendChild(splitLbl);
      }
    }

    const crosshair = document.createElementNS(ns, 'line');
    crosshair.setAttribute('y1', String(padT));
    crosshair.setAttribute('y2', String(padT + plotH));
    crosshair.setAttribute('stroke', '#768390');
    crosshair.setAttribute('stroke-width', '1');
    crosshair.setAttribute('stroke-dasharray', '3 3');
    crosshair.setAttribute('visibility', 'hidden');
    crosshair.style.pointerEvents = 'none';
    svg.appendChild(crosshair);
    for (const m of markers) svg.appendChild(m.dot);

    const prevIdx = state.chartCtx?.activeIdx;
    state.chartCtx = {
      symbol: artifact.symbol,
      initialCap: artifact.initial_capital_usd,
      baseCurve,
      visibleSeries: activeSeries,
      markers,
      crosshair,
      W,
      padL,
      padT,
      plotW,
      plotH,
      maxV,
      span,
      activeIdx: typeof prevIdx === 'number' ? Math.min(prevIdx, baseCurve.length - 1) : baseCurve.length - 1,
    };
    updateChartCrosshair(state.chartCtx.activeIdx);

    if (pendingDraws.length) {
      let started = false;
      let observer = null;
      let fallbackTimer = null;
      let delayTimer = null;
      const activeAnims = [];

      const runDraw = () => {
        if (started) return;
        started = true;
        if (observer) {
          observer.disconnect();
          observer = null;
        }
        if (fallbackTimer) {
          window.clearTimeout(fallbackTimer);
          fallbackTimer = null;
        }
        if (btPanel && btPanel.hasAttribute('hidden')) {
          for (const item of pendingDraws) {
            item.path.style.strokeDasharray = '';
            item.path.style.strokeDashoffset = '';
          }
          state.pendingChartReveal = true;
          return;
        }
        for (const item of pendingDraws) {
          const anim = item.path.animate(
            [{ strokeDashoffset: item.len }, { strokeDashoffset: 0 }],
            {
              duration: 2400,
              delay: item.index * 150,
              easing: 'cubic-bezier(0.33, 0, 0.25, 1)',
              fill: 'forwards',
            }
          );
          anim.onfinish = () => {
            item.path.style.strokeDasharray = '';
            item.path.style.strokeDashoffset = '';
          };
          activeAnims.push(anim);
        }
      };

      state.chartAnimCleanup = () => {
        started = true;
        if (observer) observer.disconnect();
        if (fallbackTimer) window.clearTimeout(fallbackTimer);
        if (delayTimer) window.clearTimeout(delayTimer);
        for (const anim of activeAnims) anim.cancel();
      };

      if (typeof IntersectionObserver === 'function') {
        observer = new IntersectionObserver(
          (entries) => {
            if (entries.some((entry) => entry.isIntersecting)) {
              if (observer) {
                observer.disconnect();
                observer = null;
              }
              delayTimer = window.setTimeout(runDraw, 220);
            }
          },
          { threshold: 0.2 }
        );
        observer.observe(svg);
        fallbackTimer = window.setTimeout(runDraw, 1100);
      } else {
        window.requestAnimationFrame(runDraw);
      }
    }
  }

  function scrubChartFromClientX(clientX) {
    const ctx = state.chartCtx;
    if (!ctx || ctx.baseCurve.length < 2) return;
    const rect = els.equityChart.getBoundingClientRect();
    if (!rect.width) return;
    const xSvg = ((clientX - rect.left) / rect.width) * ctx.W;
    const ratio = Math.max(0, Math.min(1, (xSvg - ctx.padL) / ctx.plotW));
    const idx = Math.round(ratio * (ctx.baseCurve.length - 1));
    updateChartCrosshair(idx);
  }

  els.equityChart.addEventListener('pointermove', (e) => scrubChartFromClientX(e.clientX));
  els.equityChart.addEventListener('pointerdown', (e) => scrubChartFromClientX(e.clientX));
  els.equityChart.addEventListener('pointerleave', () => {
    if (state.chartCtx) updateChartCrosshair(state.chartCtx.baseCurve.length - 1);
  });
  els.equityChart.addEventListener('keydown', (e) => {
    const ctx = state.chartCtx;
    if (!ctx) return;
    if (e.key === 'ArrowLeft') {
      e.preventDefault();
      updateChartCrosshair(ctx.activeIdx - 1, true);
    } else if (e.key === 'ArrowRight') {
      e.preventDefault();
      updateChartCrosshair(ctx.activeIdx + 1, true);
    } else if (e.key === 'Home') {
      e.preventDefault();
      updateChartCrosshair(0, true);
    } else if (e.key === 'End') {
      e.preventDefault();
      updateChartCrosshair(ctx.baseCurve.length - 1, true);
    }
  });
  els.btnReplayChart.addEventListener('click', () => {
    if (state.lastSimulation) renderEquityChart(state.lastSimulation, true);
  });

  function renderSimulation(artifact) {
    state.lastSimulation = artifact;
    state.hiddenSeries.clear();
    state.chartCtx = null;
    els.btnExportJson.disabled = false;
    els.btResults.hidden = false;

    els.btRunTitle.textContent = `${artifact.symbol} // ${artifact.strategy} (${artifact.time_start} → ${artifact.time_end} @ ${artifact.interval || '1d'}) — 4-Pass Stress Pipeline`;
    els.btEndpoints.textContent = artifact.endpoints_used.join(' | ');

    if (artifact.warnings && artifact.warnings.length) {
      els.btWarnings.textContent = artifact.warnings.join(' | ');
      els.btWarnings.hidden = false;
    } else {
      els.btWarnings.hidden = true;
    }

    const p3 = artifact.passes[2];
    const p4 = artifact.passes[3];
    if (p3 && p4 && p3.equity_curve.length && p4.equity_curve.length) {
      const grossEq = p3.equity_curve[p3.equity_curve.length - 1].equity;
      const netEq = p4.equity_curve[p4.equity_curve.length - 1].equity;
      const diffUsd = netEq - grossEq;
      const diffPct = p4.metrics.total_return_pct - p3.metrics.total_return_pct;
      const sharpeDiff = p4.metrics.sharpe_ratio - p3.metrics.sharpe_ratio;
      els.dragGross.textContent = `${fmtUsd(grossEq, 0)} (${fmtSignedPct(p3.metrics.total_return_pct)})`;
      els.dragNetLabel.textContent = `NET (PASS 4 @ CURRENT ${artifact.execution_cost_bps} BPS)`;
      els.dragNet.textContent = `${fmtUsd(netEq, 0)} (${fmtSignedPct(p4.metrics.total_return_pct)})`;
      els.dragDelta.textContent = `${diffUsd >= 0 ? '+' : '-'}${fmtUsd(Math.abs(diffUsd), 2)} (${fmtSignedPct(diffPct)})`;
      els.dragDelta.className = `kv-val ${diffUsd >= 0 ? 'val-pos' : 'val-neg'}`;
      els.dragSharpe.textContent = `${sharpeDiff >= 0 ? '+' : ''}${sharpeDiff.toFixed(2)}`;
      els.dragSharpe.className = `kv-val ${sharpeDiff >= 0 ? 'val-pos' : 'val-neg'}`;
      els.btDragStrip.hidden = false;
    } else {
      els.btDragStrip.hidden = true;
    }

    const allPasses = [...artifact.passes];
    if (artifact.ai_counterfactual_pass) {
      allPasses.push(artifact.ai_counterfactual_pass);
    }

    els.metricsTbody.replaceChildren();
    for (const p of allPasses) {
      const m = p.metrics;
      els.metricsTbody.appendChild(
        buildCellsRow([
          { text: p.name },
          { text: fmtSignedPct(m.total_return_pct), cls: m.total_return_pct >= 0 ? 'val-pos' : 'val-neg' },
          { text: m.sharpe_ratio.toFixed(2) },
          { text: m.sortino_ratio.toFixed(2) },
          { text: m.profit_factor.toFixed(2) },
          { text: `${m.var_95_pct.toFixed(2)}%` },
          { text: `${m.max_drawdown_pct.toFixed(2)}%`, cls: 'val-neg' },
          { text: `${m.win_rate_pct.toFixed(1)}%` },
          { text: fmtSignedPct(m.alpha_vs_btc_pct), cls: m.alpha_vs_btc_pct >= 0 ? 'val-pos' : 'val-neg' },
          { text: `+${m.avg_mfe_pct.toFixed(1)}% / ${m.avg_mae_pct.toFixed(1)}%` },
        ])
      );
    }

    renderEquityChart(artifact, true);
    scrollChartIntoView();

    const ai = artifact.ai_analysis;
    els.aiModelBadge.textContent = `${ai.model} [${ai.ai_status}]`;
    els.aiSummary.textContent = ai.executive_summary + (ai.raw_error ? ` (${ai.raw_error})` : '');

    const oos = artifact.oos_validation;
    if (oos && oos.validation_mode === 'out_of_sample_60_40' && oos.oos_net_pass4_metrics && oos.oos_ai_pass5_metrics) {
      const p4 = oos.oos_net_pass4_metrics;
      const p5 = oos.oos_ai_pass5_metrics;
      const sDelta = p5.sharpe_ratio - p4.sharpe_ratio;
      els.oosMode.textContent = `60/40 OOS (${oos.split_date})`;
      els.oosP4.textContent = `${fmtSignedPct(p4.total_return_pct)} | SR ${p4.sharpe_ratio.toFixed(2)}`;
      els.oosP5.textContent = `${fmtSignedPct(p5.total_return_pct)} | SR ${p5.sharpe_ratio.toFixed(2)}`;
      els.oosP5.className = `kv-val ${p5.total_return_pct >= p4.total_return_pct ? 'val-pos' : 'val-neg'}`;
      els.oosSharpe.textContent = `${sDelta >= 0 ? '+' : ''}${sDelta.toFixed(2)}`;
      els.oosSharpe.className = `kv-val ${sDelta >= 0 ? 'val-pos' : 'val-neg'}`;
      els.btOosStrip.hidden = false;
    } else if (oos) {
      els.oosMode.textContent = `In-sample (${oos.in_sample_bars} bars)`;
      els.oosP4.textContent = '--';
      els.oosP5.textContent = '--';
      els.oosP5.className = 'kv-val';
      els.oosSharpe.textContent = '--';
      els.oosSharpe.className = 'kv-val';
      els.btOosStrip.hidden = false;
    } else {
      els.btOosStrip.hidden = true;
    }

    els.aiDiagnostics.replaceChildren();
    for (const d of ai.regime_diagnostics || []) {
      const li = document.createElement('li');
      li.textContent = `${d.regime}: ${d.observation} — ${d.impact_summary}`;
      els.aiDiagnostics.appendChild(li);
    }

    els.aiParams.textContent = JSON.stringify(ai.recommended_params, null, 2);

    els.aiRules.replaceChildren();
    for (const r of ai.actionable_rules || []) {
      const li = document.createElement('li');
      li.textContent = r;
      els.aiRules.appendChild(li);
    }

    const netPass = artifact.passes[artifact.passes.length - 1];
    els.tradesTbody.replaceChildren();
    for (const t of (netPass?.trades || [])) {
      els.tradesTbody.appendChild(
        buildCellsRow([
          { text: t.entry_date },
          { text: t.exit_date },
          { text: t.side },
          { text: fmtUsd(t.entry_price, 4) },
          { text: fmtUsd(t.exit_price, 4) },
          { text: `${t.position_weight.toFixed(2)}x` },
          { text: fmtSignedPct(t.net_return_pct), cls: t.net_return_pct >= 0 ? 'val-pos' : 'val-neg' },
          { text: `+${t.mfe_pct.toFixed(1)}% / ${t.mae_pct.toFixed(1)}%` },
          { text: t.fear_greed_entry !== null && t.fear_greed_entry !== undefined ? String(t.fear_greed_entry) : '--' },
          { text: t.btc_return_pct !== null && t.btc_return_pct !== undefined ? fmtSignedPct(t.btc_return_pct) : '--' },
        ])
      );
    }
  }

  els.btForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!els.btForm.reportValidity()) return;
    if (els.btStrategy.value === 'custom_csv' && !els.btCsv.value.trim()) {
      els.csvGroup.open = true;
      els.btCsv.focus();
      els.btError.textContent = 'Paste Trade Journal CSV rows to replay in custom_csv mode.';
      els.btError.hidden = false;
      return;
    }

    const serializeTime = (input) => {
      if (input.type !== 'datetime-local') return input.value;
      const ms = Date.parse(input.value);
      if (Number.isNaN(ms)) {
        throw new Error('Select valid start and end timestamps before running the backtest.');
      }
      return `${new Date(ms).toISOString().slice(0, 19)}Z`;
    };

    if (state.controllers.import) {
      state.controllers.import.abort();
      state.seqs.import += 1;
    }
    const { controller, seq } = startRequest('backtest');
    setHeroCollapsed(true);
    els.btError.hidden = true;
    els.btSubmit.disabled = true;
    els.btSubmit.textContent = 'running math + ai...';

    try {
      const picked = btPicker.getSelected();
      const payload = {
        symbol: picked.symbol,
        cmc_id: picked.cmc_id,
        time_start: serializeTime(els.btStart),
        time_end: serializeTime(els.btEnd),
        interval: activeInterval,
        initial_capital_usd: Number(els.btCapital.value),
        execution_cost_bps: Number(els.btCost.value),
        strategy: els.btStrategy.value,
        trades_csv: els.btStrategy.value === 'custom_csv' ? els.btCsv.value : null,
      };
      const body = await fetchJson('/api/backtest', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal: controller.signal,
      });
      if (seq !== state.seqs.backtest) return;
      renderSimulation(body);
      announce(`Completed 4-pass backtest and AI analysis for ${body.symbol}`);
    } catch (err) {
      if (err.name === 'AbortError' || seq !== state.seqs.backtest) return;
      els.btError.textContent = err.message;
      els.btError.hidden = false;
    } finally {
      if (seq === state.seqs.backtest) {
        els.btSubmit.disabled = false;
        els.btSubmit.textContent = 'run 4-pass + ai';
      }
    }
  });

  // ---- JSON Export & Re-Import Preview ----
  els.btnExportJson.addEventListener('click', () => {
    if (!state.lastSimulation) return;
    const blob = new Blob([JSON.stringify(state.lastSimulation, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    const safeSym = String(state.lastSimulation.symbol || 'sim').toLowerCase().replace(/[^a-z0-9_-]/gi, '_');
    const safeStart = String(state.lastSimulation.time_start || '').replace(/[^a-z0-9_-]/gi, '_');
    a.download = `leadline-${safeSym}-${safeStart}.json`;
    a.click();
    URL.revokeObjectURL(url);
  });

  async function handleJsonImport(file) {
    if (!file) return;
    setHeroCollapsed(true);
    if (state.controllers.backtest) {
      state.controllers.backtest.abort();
      state.seqs.backtest += 1;
      els.btSubmit.disabled = false;
      els.btSubmit.textContent = 'run 4-pass + ai';
    }
    const { controller, seq } = startRequest('import');
    els.btError.hidden = true;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      const validated = await fetchJson('/api/simulation/validate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(parsed),
        signal: controller.signal,
      });
      if (seq !== state.seqs.import) return;
      selectTab(els.tabs[1], true);
      renderSimulation(validated);
      announce(`Imported Leadline JSON simulation for ${validated.symbol}`);
    } catch (err) {
      if (err.name === 'AbortError' || seq !== state.seqs.import) return;
      selectTab(els.tabs[1], true);
      els.btError.textContent = `JSON import failed: ${err.message}`;
      els.btError.hidden = false;
    }
  }

  els.importWorkspace.addEventListener('change', (e) => {
    const file = e.target.files?.[0];
    handleJsonImport(file);
    els.importWorkspace.value = '';
  });

  // ---- Interactive Animated Hero Candlestick Doodle ----
  const HERO_DOODLE_TAPES = [
    {
      tag: '[SLIPPAGE // BACKTEST]',
      phaseTags: ['[ENTRY SCAN]', '[DEPTH CHECK]', '[4-PASS BREAKOUT]', '[+$ ALPHA REPLAY]'],
      rows: [
        [
          { zone: 0, text: '     ', cls: '' },
          { zone: 1, text: '│   ', cls: '' },
          { zone: 2, text: '┌── ╱╲   ', cls: 'is-slope' },
          { zone: 3, text: '+$', cls: 'is-peak' },
        ],
        [
          { zone: 0, text: ' ┌─┐ ', cls: '' },
          { zone: 1, text: '│ ┌─┴┐ ', cls: '' },
          { zone: 2, text: '╱  ╲╱', cls: 'is-slope' },
          { zone: 3, text: '', cls: '' },
        ],
        [
          { zone: 0, text: ' │ │ ', cls: '' },
          { zone: 1, text: '├─┤  ├─', cls: '' },
          { zone: 2, text: '╯', cls: 'is-slope' },
          { zone: 3, text: '', cls: '' },
        ],
        [
          { zone: 0, text: '─┴─┴─', cls: 'is-dim' },
          { zone: 1, text: '┴─┴──┴─', cls: 'is-dim' },
          { zone: 2, text: '──────', cls: 'is-dim' },
          { zone: 3, text: '───', cls: 'is-dim' },
        ],
      ],
    },
    {
      tag: '[VOL KELLY // PASS 3]',
      phaseTags: ['[14D REALIZED]', '[REGIME CAP]', '[TARGET VOL 35%]', '[▲ OPT SIZING]'],
      rows: [
        [
          { zone: 0, text: '   │   ', cls: '' },
          { zone: 1, text: '    ', cls: '' },
          { zone: 2, text: '╱╲   ', cls: 'is-slope' },
          { zone: 3, text: '▲ OPT', cls: 'is-peak' },
        ],
        [
          { zone: 0, text: ' ┌─┴┐ ', cls: '' },
          { zone: 1, text: '┌─┐ ', cls: '' },
          { zone: 2, text: '╱  ╲──', cls: 'is-slope' },
          { zone: 3, text: '╯', cls: 'is-slope' },
        ],
        [
          { zone: 0, text: ' │  ', cls: '' },
          { zone: 1, text: '├─┤ ├─', cls: '' },
          { zone: 2, text: '╯', cls: 'is-slope' },
          { zone: 3, text: '', cls: '' },
        ],
        [
          { zone: 0, text: '─┴──┴─', cls: 'is-dim' },
          { zone: 1, text: '┴─┴───', cls: 'is-dim' },
          { zone: 2, text: '──────', cls: 'is-dim' },
          { zone: 3, text: '───', cls: 'is-dim' },
        ],
      ],
    },
    {
      tag: '[CEX ↔ DEX // SPREAD]',
      phaseTags: ['[CEX L2 BOOK]', '[POOL DEPTH]', '[NET COST BPS]', '[▶ BEST ROUTE $]'],
      rows: [
        [
          { zone: 0, text: '     ', cls: '' },
          { zone: 1, text: '┌─┐     ', cls: '' },
          { zone: 2, text: '  ┌─', cls: 'is-slope' },
          { zone: 3, text: '▶ $', cls: 'is-peak' },
        ],
        [
          { zone: 0, text: ' ┌─┐ ', cls: '' },
          { zone: 1, text: '│ └─┐ ', cls: '' },
          { zone: 2, text: '┌─┐ │', cls: 'is-slope' },
          { zone: 3, text: '', cls: '' },
        ],
        [
          { zone: 0, text: '─┴─┴─', cls: '' },
          { zone: 1, text: '┴───┴─', cls: '' },
          { zone: 2, text: '┴─┴─┴', cls: 'is-slope' },
          { zone: 3, text: '──', cls: 'is-dim' },
        ],
        [
          { zone: 0, text: '──────', cls: 'is-dim' },
          { zone: 1, text: '──────', cls: 'is-dim' },
          { zone: 2, text: '─────', cls: 'is-dim' },
          { zone: 3, text: '────', cls: 'is-dim' },
        ],
      ],
    },
  ];

  function initHeroDoodle() {
    if (!els.heroDoodle || !els.heroDoodlePre || !els.heroDoodleTag) return;
    let tapeIdx = 0;
    let hovering = false;
    let activeZone = -1;
    let segmentEls = [];

    function setZoneHighlight(zone) {
      activeZone = zone;
      const tape = HERO_DOODLE_TAPES[tapeIdx];
      for (const el of segmentEls) {
        el.classList.toggle('is-lit', zone >= 0 && Number(el.dataset.zone) === zone);
      }
      els.heroDoodleTag.textContent = zone >= 0 ? tape.phaseTags[zone] : tape.tag;
    }

    function renderTape(animateSwitch = false) {
      const tape = HERO_DOODLE_TAPES[tapeIdx];
      els.heroDoodlePre.replaceChildren();
      segmentEls = [];
      for (const row of tape.rows) {
        const lineEl = document.createElement('span');
        lineEl.className = 'hero-doodle-line';
        for (const seg of row) {
          if (!seg.text) continue;
          const span = document.createElement('span');
          span.className = `doodle-seg ${seg.cls}`.trim();
          span.dataset.zone = String(seg.zone);
          span.textContent = seg.text;
          segmentEls.push(span);
          lineEl.appendChild(span);
        }
        els.heroDoodlePre.appendChild(lineEl);
      }
      setZoneHighlight(hovering ? activeZone : -1);
      if (animateSwitch) {
        els.heroDoodle.classList.remove('is-switching');
        void els.heroDoodle.offsetWidth;
        els.heroDoodle.classList.add('is-switching');
      }
    }

    els.heroDoodle.addEventListener('pointermove', (e) => {
      hovering = true;
      const rect = els.heroDoodle.getBoundingClientRect();
      const ratio = rect.width > 0 ? Math.max(0, Math.min(0.999, (e.clientX - rect.left) / rect.width)) : 0;
      const zone = Math.min(3, Math.floor(ratio * 4));
      if (zone !== activeZone) setZoneHighlight(zone);
    });

    els.heroDoodle.addEventListener('pointerleave', () => {
      hovering = false;
      setZoneHighlight(-1);
    });

    els.heroDoodle.addEventListener('click', () => {
      tapeIdx = (tapeIdx + 1) % HERO_DOODLE_TAPES.length;
      renderTape(true);
    });

    // Friendly subtle wave across candles when idle & motion allowed
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    let waveStep = 0;
    if (!reduceMotion) {
      window.setInterval(() => {
        if (hovering || els.heroSection?.classList.contains('is-collapsed')) return;
        const zone = waveStep % 6;
        setZoneHighlight(zone < 4 ? zone : -1);
        waveStep += 1;
      }, 950);
    }

    renderTape(true);
  }

  setDefaultDates();
  initHeroDoodle();
  loadTopTokens();
})();
