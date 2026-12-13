(() => {
  const D = document;
  const pageRuntime = window.FuckClassroomPage?.current?.();
  const pageSignal = pageRuntime?.signal;
  const pageTimeout = pageRuntime?.setTimeout
    ? (callback, delay) => pageRuntime.setTimeout(callback, delay)
    : (callback, delay) => window.setTimeout(callback, delay);
  const pageClearTimeout = pageRuntime?.clearTimeout
    ? (timer) => pageRuntime.clearTimeout(timer)
    : (timer) => window.clearTimeout(timer);
  let pageDisposed = false;

  function disposed() {
    return pageDisposed || Boolean(pageSignal?.aborted);
  }

  function pageFetch(input, init = {}) {
    return window.fetch(input, { ...init, signal: pageSignal });
  }
  const parsePpt = window.parseClassroomPpt;
  const num = (value, fallback = 0) => (Number.isFinite(+value) ? +value : fallback);

  const workspace = D.querySelector("[data-course-media-workspace]");
  if (!workspace) return;

  const rows = [...D.querySelectorAll("[data-lesson-row]")];
  const currentLesson = workspace.querySelector("[data-current-lesson]");
  const video = workspace.querySelector("[data-course-video]");
  const videoEmpty = workspace.querySelector("[data-video-empty]");
  const videoExternal = workspace.querySelector("[data-video-external]");
  const videoTitle = workspace.querySelector("[data-video-title]");
  const liveBadge = workspace.querySelector("[data-live-badge]");
  const pptCard = workspace.querySelector("[data-ppt-card]");
  const pptStage = workspace.querySelector("[data-ppt-stage]");
  const pptStatus = workspace.querySelector("[data-ppt-status]");
  const pptDownload = workspace.querySelector("[data-ppt-download]");
  const pptFullscreen = workspace.querySelector("[data-ppt-fullscreen]");
  const pptCounter = workspace.querySelector("[data-ppt-counter]");
  const pptPrev = workspace.querySelector("[data-ppt-prev]");
  const pptNext = workspace.querySelector("[data-ppt-next]");
  const pptSource = workspace.querySelector("[data-ppt-source]");
  const pptCache = new Map();
  const pptSnapshotCache = new Map();

  let selectedRow = null;
  let pptPages = [];
  let pptIndex = 0;
  let pptLoadToken = 0;
  let livePptTimer = 0;
  let hlsPlayer = null;
  let videoLoadToken = 0;

  function setLinkState(link, href) {
    const enabled = Boolean(href);
    link.href = enabled ? href : "#";
    link.classList.toggle("disabled", !enabled);
    link.setAttribute("aria-disabled", String(!enabled));
    if (enabled) link.removeAttribute("tabindex");
    else link.setAttribute("tabindex", "-1");
  }

  function updatePptControls() {
    const hasSlides = pptPages.length > 0;
    pptCounter.textContent = hasSlides ? `${pptIndex + 1} / ${pptPages.length}` : "0 / 0";
    pptPrev.disabled = !hasSlides || pptIndex === 0;
    pptNext.disabled = !hasSlides || pptIndex === pptPages.length - 1;
  }

  function setPptSource(label, tone = "blue") {
    pptSource.textContent = label;
    pptSource.className = `status ${tone}${label ? "" : " hidden"}`;
    updatePptControls();
  }

  function updateLivePptAspect(page) {
    if (!pptCard.classList.contains("live-mode")) return;
    const image = page?.querySelector("img.live-ppt-image");
    if (!image?.naturalWidth || !image?.naturalHeight) return;
    pptStage.style.aspectRatio = `${image.naturalWidth} / ${image.naturalHeight}`;
  }

  function showPptPage(index) {
    if (!pptPages.length) return;
    pptIndex = Math.max(0, Math.min(index, pptPages.length - 1));
    pptPages.forEach((page, pageIndex) => page.classList.toggle("active", pageIndex === pptIndex));
    updateLivePptAspect(pptPages[pptIndex]);
    updatePptControls();
  }

  function resetPpt(message, state = "empty") {
    pptPages = [];
    pptIndex = 0;
    pptStage.replaceChildren(pptStatus);
    pptStatus.textContent = message;
    pptStatus.className = `ppt-status ${state}`;
    updatePptControls();
  }

  function stopLivePptPolling() {
    if (livePptTimer) pageClearTimeout(livePptTimer);
    livePptTimer = 0;
  }

  function destroyVideoSource() {
    video.pause();
    if (hlsPlayer) hlsPlayer.destroy();
    hlsPlayer = null;
    video.removeAttribute("src");
    video.load();
  }

  function appendSnapshotSlides(slides, followNewest = true) {
    if (!slides.length) return;
    const followLatest = followNewest && (!pptPages.length || pptIndex === pptPages.length - 1);
    pptStatus.classList.add("hidden");
    for (const slide of slides) {
      if (pptPages.some((page) => page.dataset.liveSlideId === String(slide.id))) continue;
      const page = D.createElement("div");
      page.className = "ppt-slide-page live-ppt-slide";
      page.dataset.liveSlideId = String(slide.id);
      const image = D.createElement("img");
      image.className = "live-ppt-image";
      image.alt = `课堂课件第 ${pptPages.length + 1} 页`;
      image.decoding = "async";
      image.width = 1280;
      image.height = 720;
      image.addEventListener("load", () => {
        if (page.classList.contains("active")) updateLivePptAspect(page);
      }, { once: true });
      image.src = slide.image_url;
      page.append(image);
      pptStage.append(page);
      pptPages.push(page);
    }
    pptFullscreen.disabled = !pptPages.length;
    if (followLatest) showPptPage(pptPages.length - 1);
    else if (pptPages.length && !pptPages.some((page) => page.classList.contains("active"))) showPptPage(0);
    else updatePptControls();
  }

  async function fetchPptSnapshots(endpoint) {
    if (!endpoint || disposed()) return [];
    if (pptSnapshotCache.has(endpoint)) return pptSnapshotCache.get(endpoint);
    const response = await pageFetch(endpoint, { credentials: "same-origin", cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const payload = await response.json();
    if (disposed()) return [];
    const slides = Array.isArray(payload.slides) ? payload.slides : [];
    pptSnapshotCache.set(endpoint, slides);
    return slides;
  }

  function loadLivePpt(row, token) {
    const endpoint = row.dataset.pptSlidesUrl || "";
    setLinkState(pptDownload, "");
    pptFullscreen.disabled = true;
    setPptSource("实时更新", "red");
    resetPpt("正在连接直播 PPT…", "loading");
    let afterId = 0;

    const poll = async () => {
      if (disposed() || token !== pptLoadToken || !endpoint) return;
      try {
        const separator = endpoint.includes("?") ? "&" : "?";
        const response = await pageFetch(`${endpoint}${separator}after_id=${afterId}`, { credentials: "same-origin" });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const payload = await response.json();
        if (disposed() || token !== pptLoadToken) return;
        const slides = Array.isArray(payload.slides) ? payload.slides : [];
        appendSnapshotSlides(slides);
        afterId = Math.max(afterId, num(payload.last_id), ...slides.map((slide) => num(slide.id)));
        if (!pptPages.length) resetPpt("等待教师推送 PPT…", "loading");
      } catch (error) {
        if (disposed() || error?.name === "AbortError" || token !== pptLoadToken) return;
        if (!pptPages.length) resetPpt(`直播 PPT 暂时不可用：${error.message || error}`, "error");
      }
      if (!disposed() && token === pptLoadToken) livePptTimer = pageTimeout(poll, 3000);
    };
    poll();
  }

  async function loadPpt(row) {
    if (disposed()) return;
    stopLivePptPolling();
    const token = ++pptLoadToken;
    if (row.dataset.live === "true") {
      loadLivePpt(row, token);
      return;
    }
    const url = row.dataset.pptUrl || "";
    const snapshotEndpoint = row.dataset.pptSlidesUrl || "";
    setLinkState(pptDownload, url);
    setPptSource("");
    pptFullscreen.disabled = true;
    resetPpt("正在读取课件…", "loading");
    let exportSlides = [];
    let exportError = null;
    let snapshotSlides = [];
    const snapshotPromise = fetchPptSnapshots(snapshotEndpoint).catch(() => []);

    if (url) {
      try {
        exportSlides = pptCache.get(url) || [];
        if (!exportSlides.length) {
          const response = await pageFetch(url, { credentials: "same-origin", cache: "no-store" });
          if (!response.ok) throw new Error(`HTTP ${response.status}`);
          exportSlides = await parsePpt(await response.arrayBuffer());
          pptCache.set(url, exportSlides);
        }
      } catch (error) {
        if (disposed() || error?.name === "AbortError") return;
        exportError = error;
      }
    }
    snapshotSlides = await snapshotPromise;
    if (disposed() || token !== pptLoadToken) return;

    if (snapshotSlides.length > exportSlides.length) {
      pptCard.classList.add("live-mode");
      resetPpt("正在打开完整课堂快照…", "loading");
      setPptSource(`完整快照 · ${snapshotSlides.length} 页`);
      appendSnapshotSlides(snapshotSlides, false);
      return;
    }

    if (exportSlides.length) {
      pptCard.classList.remove("live-mode");
      pptStage.style.removeProperty("aspect-ratio");
      setPptSource("录播课件");
      pptStatus.classList.add("hidden");
      pptPages = exportSlides.map((slide) => {
        const page = D.createElement("div");
        page.className = "ppt-slide-page";
        page.append(slide.cloneNode(true));
        pptStage.append(page);
        return page;
      });
      showPptPage(0);
      return;
    }

    if (!url && !snapshotSlides.length) {
      resetPpt("本课次暂无 PPT 课件");
      return;
    }
    resetPpt(`课件读取失败：${exportError?.message || exportError || "没有可用页面"}。`, "error");
  }

  function attachVideoSource(url, autoplay) {
    if (disposed()) return;
    if (video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = url;
      video.load();
      if (autoplay) video.play().catch(() => {});
      return;
    }
    if (window.Hls?.isSupported()) {
      const player = new window.Hls({ liveSyncDurationCount: 3, maxLiveSyncPlaybackRate: 1.25 });
      hlsPlayer = player;
      player.loadSource(url);
      player.attachMedia(video);
      player.on(window.Hls.Events.MANIFEST_PARSED, () => {
        if (disposed() || player !== hlsPlayer) return;
        if (autoplay) video.play().catch(() => {});
      });
      player.on(window.Hls.Events.ERROR, (_event, data) => {
        if (disposed() || player !== hlsPlayer || !data.fatal) return;
        if (data.type === window.Hls.ErrorTypes.NETWORK_ERROR) player.startLoad();
        else if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR) player.recoverMediaError();
        else {
          player.destroy();
          if (player === hlsPlayer) hlsPlayer = null;
          video.classList.add("hidden");
          videoEmpty.classList.remove("hidden");
          videoEmpty.textContent = "直播流连接失败，请稍后重试或在平台中打开";
        }
      });
      return;
    }
    throw new Error("当前浏览器不支持 HLS 直播播放");
  }

  async function loadVideo(row, autoplay = false) {
    if (disposed()) return;
    const token = ++videoLoadToken;
    const url = row.dataset.videoUrl || "";
    destroyVideoSource();
    if (row.dataset.live === "true") {
      video.classList.add("hidden");
      videoEmpty.classList.remove("hidden");
      videoEmpty.textContent = "正在连接直播画面…";
      setLinkState(videoExternal, "");
      try {
        const response = await pageFetch(row.dataset.liveInfoUrl, { credentials: "same-origin" });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.detail || `HTTP ${response.status}`);
        if (disposed() || token !== videoLoadToken) return;
        setLinkState(videoExternal, payload.official_url || "");
        if (!payload.is_live || !payload.playlist_url) throw new Error("直播流暂未就绪");
        videoEmpty.classList.add("hidden");
        video.classList.remove("hidden");
        attachVideoSource(payload.playlist_url, autoplay);
      } catch (error) {
        if (disposed() || error?.name === "AbortError" || token !== videoLoadToken) return;
        video.classList.add("hidden");
        videoEmpty.classList.remove("hidden");
        videoEmpty.textContent = `直播加载失败：${error.message || error}`;
      }
      return;
    }
    if (!url) {
      video.classList.add("hidden");
      videoEmpty.classList.remove("hidden");
      videoEmpty.textContent = "本课次暂无课堂录像";
      setLinkState(videoExternal, "");
      return;
    }

    setLinkState(videoExternal, url);
    videoEmpty.classList.add("hidden");
    video.classList.remove("hidden");
    video.src = url;
    video.load();
    if (autoplay) video.play().catch(() => {});
  }

  function selectLesson(row, options = {}) {
    if (!row || disposed()) return;
    selectedRow = row;
    rows.forEach((candidate) => {
      const active = candidate === row;
      candidate.classList.toggle("selected", active);
      candidate.setAttribute("aria-current", active ? "true" : "false");
    });
    currentLesson.textContent = row.dataset.lessonTitle || "当前课次";
    const isLive = row.dataset.live === "true";
    videoTitle.textContent = isLive ? "课堂直播" : "课堂录像";
    liveBadge.classList.toggle("hidden", !isLive);
    pptCard.classList.toggle("live-mode", isLive);
    if (!isLive) pptStage.style.removeProperty("aspect-ratio");
    loadVideo(row, options.autoplay === true);
    loadPpt(row);

    if (options.focus === "video") {
      workspace.querySelector("[data-video-card]")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } else if (options.focus === "ppt") {
      pptCard?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  for (const row of rows) {
    row.addEventListener("click", (event) => {
      const resourceButton = event.target.closest("[data-select-resource]");
      if (resourceButton) {
        event.preventDefault();
        const kind = resourceButton.dataset.selectResource;
        selectLesson(row, { autoplay: kind === "video", focus: kind });
        return;
      }

      const playButton = event.target.closest("[data-lesson-play]");
      if (playButton) {
        event.preventDefault();
        selectLesson(row, { autoplay: true, focus: "video" });
        return;
      }

      if (event.target.closest("a, form, button, input, select, textarea")) return;
      selectLesson(row);
    });
  }

  pptPrev.addEventListener("click", () => showPptPage(pptIndex - 1));
  pptNext.addEventListener("click", () => showPptPage(pptIndex + 1));
  pptFullscreen.addEventListener("click", async () => {
    try {
      if (D.fullscreenElement) await D.exitFullscreen();
      else await pptCard.requestFullscreen();
    } catch (_) {
      // Fullscreen can be unavailable in embedded or restricted browser contexts.
    }
  });

  D.addEventListener("keydown", (event) => {
    if (D.fullscreenElement !== pptCard) return;
    if (event.key === "ArrowLeft") showPptPage(pptIndex - 1);
    if (event.key === "ArrowRight") showPptPage(pptIndex + 1);
  }, { signal: pageSignal });

  const requestedLesson = new URLSearchParams(window.location.search).get("lesson");
  const initialRow = rows.find((row) => row.dataset.lessonId === requestedLesson)
    || rows.find((row) => row.dataset.live === "true")
    || rows.find((row) => row.dataset.videoUrl || row.dataset.pptUrl)
    || rows[0];
  if (initialRow) selectLesson(initialRow);

  function cleanupPage() {
    if (pageDisposed) return;
    pageDisposed = true;
    pptLoadToken += 1;
    videoLoadToken += 1;
    stopLivePptPolling();
    destroyVideoSource();
  }

  pageRuntime?.onDispose?.(cleanupPage);
  window.addEventListener("beforeunload", cleanupPage, { once: true });
})();
