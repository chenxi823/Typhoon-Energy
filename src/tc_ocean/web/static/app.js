(() => {
  "use strict";

  const state = {
    candidates: [],
    selectedCandidate: null,
    searchRevision: 0,
  };

  const els = {
    cmemsBtn: document.getElementById("cmems-status-btn"),
    cmemsDot: document.getElementById("cmems-dot"),
    cmemsText: document.getElementById("cmems-status-text"),
    openOutputBtn: document.getElementById("open-output-btn"),
    searchForm: document.getElementById("search-form"),
    searchBtn: document.getElementById("search-btn"),
    qInput: document.getElementById("q-input"),
    yearInput: document.getElementById("year-input"),
    basinSelect: document.getElementById("basin-select"),
    searchStatus: document.getElementById("search-status"),
    candidateList: document.getElementById("candidate-list"),
    trackFileInput: document.getElementById("track-file-input"),
    localNameInput: document.getElementById("local-name-input"),
    agencySelect: document.getElementById("agency-select"),
    useCache: document.getElementById("use-cache-input"),
    renderForm: document.getElementById("render-form"),
    renderBtn: document.getElementById("render-btn"),
    extW: document.getElementById("ext-w"),
    extE: document.getElementById("ext-e"),
    extS: document.getElementById("ext-s"),
    extN: document.getElementById("ext-n"),
    clearExtentBtn: document.getElementById("clear-extent-btn"),
    progressPanel: document.getElementById("progress-panel"),
    progressStage: document.getElementById("progress-stage"),
    progressPct: document.getElementById("progress-pct"),
    progressBar: document.getElementById("progress-bar"),
    progressMsg: document.getElementById("progress-message"),
    errorBanner: document.getElementById("error-banner"),
    warningBanner: document.getElementById("warning-banner"),
    telemetryStrip: document.getElementById("telemetry-strip"),
    statStorm: document.getElementById("stat-storm"),
    statTrackSource: document.getElementById("stat-track-source"),
    statPeak: document.getElementById("stat-peak"),
    statPeakCoord: document.getElementById("stat-peak-coord"),
    statSst: document.getElementById("stat-sst"),
    statSstSrc: document.getElementById("stat-sst-src"),
    statOhc: document.getElementById("stat-ohc"),
    statOhcSrc: document.getElementById("stat-ohc-src"),
    emptyState: document.getElementById("empty-state"),
    previewGallery: document.getElementById("preview-gallery"),
    cmemsDialog: document.getElementById("cmems-dialog"),
    cmemsForm: document.getElementById("cmems-form"),
    cmemsUser: document.getElementById("cmems-user"),
    cmemsPass: document.getElementById("cmems-pass"),
    togglePassBtn: document.getElementById("toggle-pass-btn"),
    cmemsSaveMsg: document.getElementById("cmems-save-msg"),
    lightboxDialog: document.getElementById("lightbox-dialog"),
    lightboxImg: document.getElementById("lightbox-img"),
    lightboxCaption: document.getElementById("lightbox-caption"),
    lightboxDownload: document.getElementById("lightbox-download"),
  };

  // Fallback for browsers without native <dialog closedby="any"> support
  function installDialogLightDismissFallback(dialog) {
    if ("closedBy" in HTMLDialogElement.prototype) return;
    dialog.addEventListener("click", (event) => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      const inside =
        rect.top <= event.clientY &&
        event.clientY <= rect.top + rect.height &&
        rect.left <= event.clientX &&
        event.clientX <= rect.left + rect.width;
      if (!inside) dialog.close();
    });
  }

  installDialogLightDismissFallback(els.cmemsDialog);
  installDialogLightDismissFallback(els.lightboxDialog);

  document.querySelectorAll("[data-close-dialog]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const dlg = document.getElementById(btn.dataset.closeDialog);
      if (dlg) dlg.close();
    });
  });

  async function refreshCmemsStatus() {
    try {
      const res = await fetch("/api/cmems/status");
      const data = await res.json();
      if (data.configured) {
        els.cmemsDot.classList.add("ok");
        els.cmemsText.textContent = `CMEMS GLO12 已就绪 (${data.source})`;
      } else {
        els.cmemsDot.classList.remove("ok");
        els.cmemsText.textContent = "CMEMS 未配置（将降级 NOAA TCHP）";
      }
    } catch {
      els.cmemsText.textContent = "无法连接后端状态";
    }
  }

  els.cmemsBtn.addEventListener("click", () => {
    els.cmemsSaveMsg.textContent = "";
    els.cmemsDialog.showModal();
  });

  els.togglePassBtn.addEventListener("click", () => {
    const isHidden = els.cmemsPass.type === "password";
    els.cmemsPass.type = isHidden ? "text" : "password";
    els.togglePassBtn.setAttribute("aria-pressed", String(isHidden));
    els.togglePassBtn.textContent = isHidden ? "隐藏" : "显示";
  });

  els.cmemsDialog.addEventListener("close", () => {
    els.cmemsPass.value = "";
    els.cmemsPass.type = "password";
    els.togglePassBtn.textContent = "显示";
    els.togglePassBtn.setAttribute("aria-pressed", "false");
  });

  els.cmemsForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const username = els.cmemsUser.value.trim();
    const password = els.cmemsPass.value.trim();
    if (!username || !password) return;
    try {
      const res = await fetch("/api/cmems/credentials", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      if (!res.ok) throw new Error("请检查用户名和密码，确认工作目录可写。");
      els.cmemsSaveMsg.textContent = "凭证已保存至本地 .env 文件。";
      els.cmemsPass.value = "";
      await refreshCmemsStatus();
      setTimeout(() => els.cmemsDialog.close(), 650);
    } catch (err) {
      els.cmemsSaveMsg.textContent = `保存失败：${err.message}`;
    }
  });

  els.openOutputBtn.addEventListener("click", async () => {
    await fetch("/api/open-output-dir", { method: "POST" });
  });

  els.clearExtentBtn.addEventListener("click", () => {
    els.extW.value = "";
    els.extE.value = "";
    els.extS.value = "";
    els.extN.value = "";
  });

  function renderCandidateList() {
    els.candidateList.replaceChildren();
    state.candidates.forEach((cand) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "candidate-item";
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", String(state.selectedCandidate === cand));

      const top = document.createElement("div");
      top.className = "cand-top";

      const nameSpan = document.createElement("span");
      nameSpan.className = "cand-name";
      nameSpan.textContent = `${cand.name} (${cand.year} · ${cand.basin})`;

      const windSpan = document.createElement("span");
      windSpan.className = "cand-wind";
      windSpan.textContent = cand.max_wind_kt != null ? `${Math.round(cand.max_wind_kt)} kt` : "N/A";

      top.append(nameSpan, windSpan);

      const meta = document.createElement("div");
      meta.className = "cand-meta";
      const startStr = cand.start_time ? cand.start_time.slice(0, 10) : "?";
      const endStr = cand.end_time ? cand.end_time.slice(0, 10) : "?";
      meta.textContent = `${cand.storm_id} · ${startStr} ~ ${endStr} · ${cand.source_label}`;

      btn.append(top, meta);
      btn.addEventListener("click", () => {
        state.selectedCandidate = cand;
        renderCandidateList();
      });

      els.candidateList.append(btn);
    });
  }

  function resetSearch() {
    state.searchRevision++;
    state.candidates = [];
    state.selectedCandidate = null;
    els.candidateList.replaceChildren();
    els.searchBtn.disabled = false;
    els.searchStatus.textContent = els.trackFileInput.value.trim()
      ? "将使用本地路径文件。重新搜索会切回在线路径。"
      : "";
  }

  for (const field of [els.qInput, els.yearInput, els.basinSelect, els.agencySelect, els.trackFileInput]) {
    field.addEventListener("input", resetSearch);
  }

  els.searchForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = els.qInput.value.trim();
    if (!q) return;

    els.trackFileInput.value = "";
    resetSearch();
    const revision = state.searchRevision;
    els.searchBtn.disabled = true;
    els.searchStatus.textContent = "正在检索路径资料，首次使用需要下载并索引历史数据…";

    const params = new URLSearchParams({ q });
    if (els.yearInput.value.trim()) params.set("year", els.yearInput.value.trim());
    if (els.basinSelect.value) params.set("basin", els.basinSelect.value);
    params.set("agency", els.agencySelect.value);
    params.set("use_cache", String(els.useCache.checked));

    try {
      const res = await fetch(`/api/search?${params.toString()}`);
      const data = await res.json();
      if (revision !== state.searchRevision) return;
      if (!res.ok) throw new Error(data.detail || "搜索失败");
      state.candidates = data.candidates || [];
      if (state.candidates.length === 0) {
        els.searchStatus.textContent = `未找到匹配 “${q}” 的气旋记录，可尝试调整年份或海盆。`;
      } else {
        const total = data.count || state.candidates.length;
        const countLabel =
          total > state.candidates.length
            ? `找到 ${total} 条记录（显示前 ${state.candidates.length} 条）`
            : `找到 ${state.candidates.length} 条记录`;
        els.searchStatus.textContent = `${countLabel}，已默认选中首项。`;
        state.selectedCandidate = state.candidates[0];
        renderCandidateList();
      }
    } catch (err) {
      if (revision === state.searchRevision) els.searchStatus.textContent = `检索出错：${err.message}`;
    } finally {
      if (revision === state.searchRevision) els.searchBtn.disabled = false;
    }
  });

  function showResult(result) {
    els.emptyState.hidden = true;
    els.telemetryStrip.hidden = false;

    els.statStorm.textContent = `${result.storm.name} (${result.storm.year} · ${result.storm.basin})`;
    els.statTrackSource.textContent = result.storm.source_label;

    const peakTimeShort = result.peak.time.replace("T", " ").slice(0, 16) + " UTC";
    const wind = result.peak.vmax_kt == null ? "N/A" : `${Math.round(result.peak.vmax_kt)} kt`;
    els.statPeak.textContent = `${wind} · ${peakTimeShort}`;
    els.statPeakCoord.textContent = `${result.peak.coord_label} · 背景场 ${result.peak.target_date}`;

    els.statSst.textContent =
      result.stats.sst_c != null ? `${result.stats.sst_c.toFixed(2)} °C` : "N/A";
    els.statSstSrc.textContent = `${result.sst_source_label} (${result.sst_from_cache ? "缓存命中" : "新下载"})`;

    els.statOhc.textContent =
      result.stats.ohc_kj_cm2 != null ? `${result.stats.ohc_kj_cm2.toFixed(1)} kJ/cm²` : "N/A";
    els.statOhcSrc.textContent = `${result.ohc_source_label} (${result.ohc_from_cache ? "缓存命中" : "新下载"})`;

    // Populate computed extent placeholders so user can easily tweak & re-render
    if (result.extent) {
      els.extW.placeholder = String(result.extent.west);
      els.extE.placeholder = String(result.extent.east);
      els.extS.placeholder = String(result.extent.south);
      els.extN.placeholder = String(result.extent.north);
    }

    if (result.warnings && result.warnings.length > 0) {
      els.warningBanner.textContent = result.warnings.join(" | ");
      els.warningBanner.hidden = false;
    } else {
      els.warningBanner.hidden = true;
    }

    els.previewGallery.replaceChildren();
    (result.files || []).forEach((file) => {
      const card = document.createElement("article");
      card.className = "preview-card";

      const bar = document.createElement("div");
      bar.className = "preview-card-bar";

      const fname = document.createElement("span");
      fname.className = "preview-filename";
      fname.textContent = file.name;

      const dl = document.createElement("a");
      dl.className = "secondary-btn small";
      dl.href = file.url;
      dl.download = file.name;
      dl.textContent = "下载 PNG";

      bar.append(fname, dl);

      const imgBtn = document.createElement("button");
      imgBtn.type = "button";
      imgBtn.className = "preview-img-btn";
      imgBtn.setAttribute("aria-label", `放大预览 ${file.name}`);

      const img = document.createElement("img");
      img.src = file.url;
      img.alt = `${result.storm.name} SST and OHC visualization (${file.name})`;

      imgBtn.append(img);
      imgBtn.addEventListener("click", () => {
        els.lightboxImg.src = file.url;
        els.lightboxCaption.textContent = file.name;
        els.lightboxDownload.href = file.url;
        els.lightboxDownload.download = file.name;
        els.lightboxDialog.showModal();
      });

      card.append(bar, imgBtn);
      els.previewGallery.append(card);
    });
  }

  function monitorJob(jobId) {
    const url = `/api/jobs/${jobId}`;
    return new Promise((resolve, reject) => {
      function update(snap) {
        els.progressBar.value = snap.percent;
        els.progressPct.textContent = `${snap.percent}%`;
        els.progressStage.textContent = snap.status === "queued" ? "已排队" : `阶段：${snap.stage}`;
        els.progressMsg.textContent = snap.message || "";
        if (snap.status === "completed") resolve(snap.result);
        else if (snap.status === "failed") reject(new Error(snap.error || snap.message));
        else return false;
        return true;
      }

      // Continue watching the same job after an interrupted event stream.
      async function poll(failures = 0) {
        try {
          const res = await fetch(url, { cache: "no-store" });
          if (res.status === 404) return reject(new Error("找不到任务记录，请检查输出目录。"));
          if (!res.ok) throw new Error();
          if (!update(await res.json())) setTimeout(poll, 1000);
        } catch {
          if (failures >= 2) return reject(new Error("无法获取进度，任务可能仍在运行，请检查输出目录。"));
          setTimeout(() => poll(failures + 1), 1500);
        }
      }

      if (!window.EventSource) return void poll();
      const evt = new EventSource(`${url}/events`);
      evt.onmessage = (msg) => {
        if (update(JSON.parse(msg.data))) evt.close();
      };
      evt.onerror = () => {
        evt.close();
        poll();
      };
    });
  }

  els.renderForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (els.renderBtn.disabled) return;
    const formData = new FormData(els.renderForm);
    const trackFile = els.trackFileInput.value.trim();
    const queryFallback = trackFile ? els.localNameInput.value.trim() : els.qInput.value.trim();

    if (!state.selectedCandidate && !trackFile && !queryFallback) {
      els.errorBanner.textContent = "请先在左侧搜索并选择一场热带气旋，或填写本地路径文件。";
      els.errorBanner.hidden = false;
      els.qInput.focus();
      return;
    }

    if (!trackFile && !els.searchForm.reportValidity()) return;
    let extent = null;
    const extVals = [els.extW.value, els.extE.value, els.extS.value, els.extN.value];
    if (extVals.some((v) => v.trim() !== "")) {
      if (extVals.some((v) => v.trim() === "")) {
        els.errorBanner.textContent = "自定义地图视域需要同时填写 W、E、S、N 四个边界值。";
        els.errorBanner.hidden = false;
        return;
      }
      extent = extVals.map((v) => Number(v));
    }

    const payload = {
      candidate: trackFile ? null : state.selectedCandidate,
      query: queryFallback || null,
      year: !trackFile && els.yearInput.value.trim() ? Number(els.yearInput.value.trim()) : null,
      basin: trackFile ? null : els.basinSelect.value || null,
      track_file: trackFile || null,
      layout: formData.get("layout") || "vertical",
      lang: formData.get("lang") || "en",
      lead_days: Number(formData.get("lead_days") || 2),
      ohc_source: formData.get("ohc_source") || "auto",
      agency: formData.get("agency") || "usa",
      extent,
      legend_loc: formData.get("legend_loc") || "auto",
      watermark: String(formData.get("watermark") || "").trim() || null,
      reanalysis: String(formData.get("reanalysis") || "").trim() || null,
      dpi: Number(formData.get("dpi") || 300),
      use_cache: els.useCache.checked,
    };

    els.errorBanner.hidden = true;
    els.warningBanner.hidden = true;
    els.progressPanel.hidden = false;
    els.progressBar.value = 0;
    els.progressPct.textContent = "0%";
    els.progressStage.textContent = "正在提交任务...";
    els.progressMsg.textContent = "初始化渲染管线";
    els.renderBtn.disabled = true;

    try {
      const res = await fetch("/api/render", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "提交任务失败");

      showResult(await monitorJob(data.job_id));
    } catch (err) {
      els.errorBanner.textContent = `生成失败：${err.message}`;
      els.errorBanner.hidden = false;
    } finally {
      els.renderBtn.disabled = false;
      els.progressPanel.hidden = true;
    }
  });

  refreshCmemsStatus();
})();
