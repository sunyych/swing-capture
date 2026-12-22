const state = {
  data: null,
  sourceId: null,
  candidateId: null,
  rangeId: null,
  pose: null,
  poseSource: null,
  poseLoading: null,
  markStartMs: null,
  dragStartX: null,
  stopAtMs: null,
  candidateFilter: "all",
  audioScanStatus: "",
  requestedSourceId: new URLSearchParams(window.location.search).get("source"),
  requestedFilter: new URLSearchParams(window.location.search).get("filter"),
  labeling: false,
  reviewComplete: false,
  pendingSeekHandler: null,
  initialCandidateSeekPending: false,
};

const els = {
  banner: document.getElementById("banner"),
  extractStat: document.getElementById("extractStat"),
  sampleStat: document.getElementById("sampleStat"),
  trainStat: document.getElementById("trainStat"),
  trainBtn: document.getElementById("trainBtn"),
  videoList: document.getElementById("videoList"),
  libraryHint: document.getElementById("libraryHint"),
  currentTitle: document.getElementById("currentTitle"),
  player: document.getElementById("player"),
  overlay: document.getElementById("overlay"),
  timeline: document.getElementById("timeline"),
  rangeList: document.getElementById("rangeList"),
  candidateList: document.getElementById("candidateList"),
  timelineComplete: document.getElementById("timelineComplete"),
  trainLogs: document.getElementById("trainLogs"),
  backupBox: document.getElementById("backupBox"),
  markHint: document.getElementById("markHint"),
  swingCount: document.getElementById("swingCount"),
  audioScanStatus: document.getElementById("audioScanStatus"),
};

const CONNECTIONS = [
  ["nose", "left_shoulder"],
  ["nose", "right_shoulder"],
  ["left_shoulder", "right_shoulder"],
  ["left_shoulder", "left_elbow"],
  ["left_elbow", "left_wrist"],
  ["right_shoulder", "right_elbow"],
  ["right_elbow", "right_wrist"],
  ["left_shoulder", "left_hip"],
  ["right_shoulder", "right_hip"],
  ["left_hip", "right_hip"],
];

async function api(path, options) {
  const response = await fetch(path, options);
  const payload = await response.json();
  if (!response.ok) {
    throw new Error(payload.error || `请求失败: ${path}`);
  }
  return payload;
}

function showBanner(message) {
  els.banner.textContent = message || "";
  els.banner.classList.toggle("hidden", !message);
}

function currentVideo() {
  return (state.data?.library?.videos || []).find((item) => item.source_id === state.sourceId) || null;
}

function currentCandidates() {
  return (state.data?.manifest?.candidates || []).filter(
    (item) => item.source_id === state.sourceId && item.candidate_kind === "pose_candidate",
  );
}

function visibleCandidates() {
  const candidates = currentCandidates();
  if (state.candidateFilter === "audio") return candidates.filter((item) => Number.isFinite(item.audio_peak_ms));
  if (state.candidateFilter === "model") return candidates.filter((item) => Number.isFinite(item.rgb_score)).sort((a, b) => a.window_start_ms - b.window_start_ms);
  return candidates;
}

function currentRanges() {
  return state.data?.ranges?.[state.sourceId] || [];
}

function render() {
  const data = state.data;
  if (!data) return;
  const videos = data.library.videos || [];
  if (!state.sourceId && videos.length) {
    state.sourceId = videos.some((item) => item.source_id === state.requestedSourceId)
      ? state.requestedSourceId
      : videos[0].source_id;
    state.candidateFilter = ["audio", "model"].includes(state.requestedFilter) ? state.requestedFilter : "all";
    document.querySelectorAll(".candidate-filters [data-filter]").forEach((item) => item.classList.toggle("active", item.dataset.filter === state.candidateFilter));
    const labels = data.labels || {};
    const firstUnreviewed = visibleCandidates().find((item) => !labels[item.candidate_id]);
    if (firstUnreviewed) state.candidateId = firstUnreviewed.candidate_id;
    else if (visibleCandidates().length) {
      state.candidateId = visibleCandidates()[0].candidate_id;
      state.reviewComplete = true;
    }
    state.initialCandidateSeekPending = Boolean(state.candidateId);
  }
  const video = currentVideo();
  els.libraryHint.textContent = data.library.video_dir_exists
    ? `默认目录：${data.library.video_dir}`
    : `默认目录不存在：${data.library.video_dir}。请导入视频，或把文件放回该目录。`;
  els.videoList.innerHTML = videos.map((item) => `
    <div class="video-item ${item.source_id === state.sourceId ? "active" : ""}" data-source="${item.source_id}">
      <div class="name">${item.name}</div>
      <div class="meta">${item.candidate_count || 0} 个候选 · ${item.labeled_count || 0} 已标 · ${item.range_count || 0} 段 swing</div>
      <span class="badge ${item.status}">${statusText(item)}</span>
      ${item.error ? `<div class="meta">${item.error}</div>` : ""}
    </div>
  `).join("") || `<div class="hint">没有找到 MP4。</div>`;

  els.currentTitle.textContent = video ? video.name : "选择一段视频";
  els.swingCount.textContent = video
    ? `这段已有 ${video.candidate_count || 0} 个自动候选、${video.range_count || 0} 段手标 swing。一段视频可以有多次挥棒。`
    : "一段视频可以包含多次 swing。";
  els.timelineComplete.checked = Boolean(video?.timeline_complete);
  els.timelineComplete.disabled = !video || video.status !== "ready";

  const extract = data.extract;
  els.extractStat.textContent = extract
    ? `骨架：${extract.name} ${extract.progress || 0}%`
    : `骨架：${videos.filter((item) => item.status === "ready").length}/${videos.length} 完成`;
  els.sampleStat.textContent = `样本：${data.samples.sample_count}（swing ${data.samples.positive_count} / other ${data.samples.negative_count}）`;
  const gate = data.train_gate;
  els.trainBtn.disabled = !gate.can_train;
  els.trainBtn.title = gate.can_train ? "开始训练" : gate.reasons.join("；");
  const job = data.train_job;
  els.trainStat.textContent = job ? `训练：${job.message || job.status}` : (gate.can_train ? "训练：可以开始" : `训练：${gate.reasons[0] || "未就绪"}`);
  els.trainLogs.textContent = job?.logs?.length ? job.logs.join("\n") : "还没有训练任务。";
  els.backupBox.innerHTML = (data.backups || []).slice(0, 5).map((item) => `
    <button type="button" data-backup="${item.id}">还原备份 ${item.id}</button>
  `).join("");

  renderCandidates();
  if (state.reviewComplete) showBanner("当前视频和筛选下的候选已全部标注。可手动选择候选重播，或切换视频/筛选。");
  renderRanges();
  renderTimeline();
  if (video && els.player.dataset.source !== video.source_id) {
    loadVideo(video);
  } else if (
    video &&
    video.status === "ready" &&
    state.poseSource !== video.source_id &&
    state.poseLoading !== video.source_id
  ) {
    loadPose(video);
  }
}

function statusText(item) {
  if (item.status === "extracting") return `提取中 ${item.progress || 0}%`;
  if (item.status === "ready") return "可标注";
  if (item.status === "failed") return "失败，可重试";
  if (item.status === "duplicate") return `重复于 ${item.duplicate_of}`;
  return "等待提取";
}

function formatTimestampMs(value) {
  const totalSeconds = Math.max(0, Math.floor(Number(value || 0) / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  return `${String(minutes).padStart(2, "0")}:${String(totalSeconds % 60).padStart(2, "0")}`;
}

function renderCandidates() {
  const labels = state.data.labels || {};
  const candidates = visibleCandidates();
  const reviewed = candidates.filter((item) => Boolean(labels[item.candidate_id])).length;
  const actionNames = state.candidateFilter === "model"
    ? { baseball_swing: "Yes (D/Y)", other: "No (A)", not_complete: "Not Complete (N)", skip: "Skip (S)" }
    : { baseball_swing: "Swing (D)", other: "Other (A)", not_complete: "Not Complete (N)", skip: "Skip (S)" };
  document.querySelectorAll(".review-bar [data-label]").forEach((button) => { button.textContent = actionNames[button.dataset.label]; });
  if (state.candidateFilter === "model") els.swingCount.textContent = `模型复核进度：${reviewed}/${candidates.length} 已标注；预测仅供参考。`;
  if (!state.candidateId && candidates.length) state.candidateId = candidates[0].candidate_id;
  document.querySelectorAll(".review-bar [data-label]").forEach((button) => { button.disabled = !candidates.some((item) => item.candidate_id === state.candidateId); });
  els.audioScanStatus.textContent = state.audioScanStatus || (state.candidateFilter === "audio" && !candidates.length ? "没有音频候选，请扫描有声原视频或切换到全部。" : "");
  els.candidateList.innerHTML = candidates.map((item, index) => {
    const rawLabel = labels[item.candidate_id]?.label;
    const labelText = ({ baseball_swing: "Yes", other: "No", not_complete: "Not Complete", skip: "Skip" })[rawLabel] || "未复核";
    const automatic = labels[item.candidate_id]?.labelSource === "timeline_complete";
    const label = automatic ? `${labelText}（自动填入）` : labelText;
    const audio = Number.isFinite(item.audio_peak_ms);
    const model = state.candidateFilter === "model";
    const suggestionName = (value) => (value === "baseball_swing" ? "Yes" : "No");
    const holdout = item.holdout_test
      ? `<span class="badge">31:06 后测试 · 原图建议：${suggestionName(item.holdout_rgb_suggestion)} ${Math.round(Number(item.holdout_rgb_score) * 100)}%</span>
        <span class="badge">骨架建议：${item.holdout_pose_suggestion ? suggestionName(item.holdout_pose_suggestion) : "无"} ${Number.isFinite(item.holdout_pose_score) ? Math.round(Number(item.holdout_pose_score) * 100) + "%" : ""}</span>`
      : "";
    return `
      <div class="candidate-item ${audio ? "audio-candidate" : ""} ${item.candidate_id === state.candidateId ? "active" : ""}" data-candidate="${item.candidate_id}">
        <div class="name">第 ${index + 1} 次</div>
        <div class="meta">${formatTimestampMs(item.window_start_ms)} - ${formatTimestampMs(item.window_end_ms)}</div>
        ${audio ? `<span class="badge audio">音频候选 · 峰值 ${Math.round(item.audio_peak_ms)} ms</span>` : ""}
        ${model && !item.holdout_test ? `<span class="badge">模型建议：${Number(item.rgb_score) >= 0.5 ? "Yes" : "No"} · 挥棒分数 ${Math.round(Number(item.rgb_score) * 100)}%</span>` : ""}
        ${holdout}
        <span class="badge">${label}</span>
      </div>
    `;
  }).join("") || (state.candidateFilter === "audio" ? `<div class="hint">没有音频候选，请扫描有声原视频或切换到全部。</div>` : `<div class="hint">这段视频还没有候选。等骨架提取完成后会出现。</div>`);
}

function renderRanges() {
  els.rangeList.innerHTML = currentRanges().map((item, index) => `
    <div class="range-item ${item.range_id === state.rangeId ? "active" : ""}" data-range="${item.range_id}">
      第 ${index + 1} 次 swing · ${Math.round(item.start_ms)} - ${Math.round(item.end_ms)} ms
    </div>
  `).join("") || `<div class="hint">还没有手标 swing。拖时间轴或用 I/O 可以连续添加多次。</div>`;
}

function renderTimeline() {
  const duration = (els.player.duration || 0) * 1000;
  const blocks = [];
  for (const item of visibleCandidates()) {
    if (state.candidateFilter === "audio" && Number.isFinite(item.audio_peak_ms)) {
      if (duration > 0) {
        const left = Math.max(0, Math.min(100, (item.audio_peak_ms / duration) * 100));
        blocks.push(`<div class="block audio-peak" style="left:${left}%;width:1px;height:42px;top:0;background:#fbbf24"></div>`);
      }
    } else if (state.candidateFilter === "model" && Number.isFinite(item.rgb_score)) {
      const at = Number.isFinite(item.rgb_peak_ms) ? item.rgb_peak_ms : (item.window_start_ms + item.window_end_ms) / 2;
      if (duration > 0) blocks.push(`<div class="block model-point" style="left:${Math.max(0, Math.min(100, (at / duration) * 100))}%;width:1px;height:42px;top:0;background:#a78bfa"></div>`);
    } else {
      blocks.push(blockHtml(item.window_start_ms, item.window_end_ms, duration, "candidate"));
    }
  }
  for (const item of currentRanges()) {
    blocks.push(blockHtml(item.start_ms, item.end_ms, duration, "swing"));
  }
  const playhead = duration ? ((els.player.currentTime * 1000) / duration) * 100 : 0;
  els.timeline.innerHTML = `${blocks.join("")}<div class="block playhead" style="left:${playhead}%"></div>`;
}

function blockHtml(startMs, endMs, duration, kind) {
  if (!duration) return "";
  const left = Math.max(0, (startMs / duration) * 100);
  const width = Math.max(0.4, ((endMs - startMs) / duration) * 100);
  return `<div class="block ${kind}" style="left:${left}%;width:${width}%"></div>`;
}

async function loadVideo(video) {
  els.player.dataset.source = video.source_id;
  els.player.src = `/api/video/${video.source_id}`;
  if (state.initialCandidateSeekPending) {
    const sourceId = video.source_id;
    const seekInitialCandidate = () => {
      if (state.sourceId !== sourceId || !state.initialCandidateSeekPending) return;
      const candidate = currentCandidates().find((item) => item.candidate_id === state.candidateId);
      if (candidate) els.player.currentTime = candidate.window_start_ms / 1000;
      state.initialCandidateSeekPending = false;
      els.player.removeEventListener("loadedmetadata", seekInitialCandidate);
    };
    els.player.addEventListener("loadedmetadata", seekInitialCandidate);
  }
  state.pose = null;
  state.poseSource = null;
  if (video.status === "ready") {
    await loadPose(video);
  }
}

async function loadPose(video) {
  state.poseLoading = video.source_id;
  try {
    const pose = await api(`/api/pose/${video.source_id}`);
    if (state.sourceId === video.source_id) {
      state.pose = pose;
      state.poseSource = video.source_id;
    }
  } catch (error) {
    showBanner(error.message);
  } finally {
    if (state.poseLoading === video.source_id) {
      state.poseLoading = null;
    }
  }
}

function nearestFrame(timestampMs) {
  const frames = state.pose?.frames || [];
  if (!frames.length) return null;
  let best = frames[0];
  let bestDelta = Math.abs(best.timestamp_ms - timestampMs);
  for (const frame of frames) {
    const delta = Math.abs(frame.timestamp_ms - timestampMs);
    if (delta < bestDelta) {
      best = frame;
      bestDelta = delta;
    }
  }
  return best;
}

function displayPoint(point) {
  const frameSize = state.pose?.frame_size || {};
  const frameWidth = Number(frameSize.width) || 0;
  const frameHeight = Number(frameSize.height) || 0;
  const videoWidth = els.player.videoWidth || 0;
  const videoHeight = els.player.videoHeight || 0;
  let x = point.x;
  let y = point.y;
  const poseIsLandscape = frameWidth > frameHeight;
  const videoIsPortrait = videoHeight > videoWidth;
  if (!state.pose?.rotation_applied && poseIsLandscape && videoIsPortrait) {
    x = 1 - point.y;
    y = point.x;
  }
  return { x, y };
}

function videoContentRect(video) {
  const boxWidth = video.clientWidth;
  const boxHeight = video.clientHeight;
  const mediaWidth = video.videoWidth || boxWidth;
  const mediaHeight = video.videoHeight || boxHeight;
  if (!boxWidth || !boxHeight || !mediaWidth || !mediaHeight) {
    return { x: 0, y: 0, width: boxWidth, height: boxHeight };
  }
  const scale = Math.min(boxWidth / mediaWidth, boxHeight / mediaHeight);
  const width = mediaWidth * scale;
  const height = mediaHeight * scale;
  return {
    x: (boxWidth - width) / 2,
    y: (boxHeight - height) / 2,
    width,
    height,
  };
}

function drawOverlay() {
  const canvas = els.overlay;
  const video = els.player;
  const boxWidth = video.clientWidth;
  const boxHeight = video.clientHeight;
  if (!boxWidth || !boxHeight) {
    requestAnimationFrame(drawOverlay);
    return;
  }
  canvas.style.left = `${video.offsetLeft}px`;
  canvas.style.top = `${video.offsetTop}px`;
  canvas.style.width = `${boxWidth}px`;
  canvas.style.height = `${boxHeight}px`;
  if (canvas.width !== boxWidth || canvas.height !== boxHeight) {
    canvas.width = boxWidth;
    canvas.height = boxHeight;
  }
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, boxWidth, boxHeight);
  const content = videoContentRect(video);
  const frame = nearestFrame(video.currentTime * 1000);
  if (frame?.landmarks && content.width && content.height) {
    ctx.strokeStyle = "#2dd4bf";
    ctx.fillStyle = "#fbbf24";
    ctx.lineWidth = 2;
    const xy = (point) => {
      const mapped = displayPoint(point);
      return {
        x: content.x + mapped.x * content.width,
        y: content.y + mapped.y * content.height,
      };
    };
    for (const [a, b] of CONNECTIONS) {
      const pa = frame.landmarks[a];
      const pb = frame.landmarks[b];
      if (!pa || !pb) continue;
      const start = xy(pa);
      const end = xy(pb);
      ctx.beginPath();
      ctx.moveTo(start.x, start.y);
      ctx.lineTo(end.x, end.y);
      ctx.stroke();
    }
    for (const point of Object.values(frame.landmarks)) {
      const mapped = xy(point);
      ctx.beginPath();
      ctx.arc(mapped.x, mapped.y, 3, 0, Math.PI * 2);
      ctx.fill();
    }
  }
  renderTimeline();
  requestAnimationFrame(drawOverlay);
}

async function refresh() {
  if (state.labeling) return;
  try {
    state.data = await api("/api/state");
    showBanner("");
    render();
  } catch (error) {
    showBanner(error.message);
  }
}

async function labelCurrent(label) {
  if (state.labeling || state.reviewComplete) return;
  const candidates = visibleCandidates();
  if (!candidates.some((item) => item.candidate_id === state.candidateId)) return;
  const sourceId = state.sourceId;
  const currentId = state.candidateId;
  const filter = state.candidateFilter;
  state.labeling = true;
  try {
    const result = await api("/api/labels", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ candidate_id: currentId, label }),
    });
    if (state.sourceId !== sourceId || state.candidateFilter !== filter) return;
    state.data = result;
    const labels = result.labels || {};
    const ordered = visibleCandidates();
    const startIndex = ordered.findIndex((item) => item.candidate_id === currentId);
    const next = ordered.slice(startIndex + 1).concat(ordered.slice(0, startIndex + 1))
      .find((item) => !labels[item.candidate_id]);
    state.reviewComplete = !next;
    if (next) {
      state.candidateId = next.candidate_id;
    } else {
      state.candidateId = currentId;
      state.stopAtMs = null;
      els.player.pause();
    }
    render();
    if (next) playCandidate(next);
  } catch (error) {
    showBanner(`标注保存失败：${error.message}`);
  } finally {
    state.labeling = false;
  }
}

async function saveRange(startMs, endMs) {
  if (!state.sourceId) return;
  state.data = await api("/api/ranges", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source_id: state.sourceId, start_ms: startMs, end_ms: endMs }),
  });
  state.markStartMs = null;
  const count = currentRanges().length;
  els.markHint.textContent = `已保存第 ${count} 次 swing。可以继续标下一次。`;
  render();
}

document.getElementById("refreshBtn").onclick = async () => {
  state.data = await api("/api/refresh", { method: "POST" });
  render();
};
document.getElementById("importBtn").onclick = async () => {
  state.data = await api("/api/import", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
  render();
};
document.getElementById("trainBtn").onclick = async () => {
  try {
    const payload = await api("/api/train/start", { method: "POST" });
    state.data = payload.state;
    render();
  } catch (error) {
    showBanner(error.message);
  }
};
document.getElementById("audioScanBtn").onclick = async () => {
  if (!state.sourceId) return;
  const sourceId = state.sourceId;
  const button = document.getElementById("audioScanBtn");
  button.disabled = true;
  button.textContent = "正在扫描音频…";
  try {
    const result = await api("/api/audio", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ source_id: sourceId }) });
    if (state.sourceId !== sourceId) return;
    state.data = result;
    const audioCandidates = currentCandidates().filter((item) => Number.isFinite(item.audio_peak_ms));
    state.audioScanStatus = audioCandidates.length ? `音频扫描完成：找到 ${audioCandidates.length} 个音频候选。` : "没有检测到音频峰值；请确认原视频有音轨且声音不太轻。";
    if (audioCandidates.length) {
      state.candidateFilter = "audio";
      state.candidateId = audioCandidates[0].candidate_id;
      document.querySelectorAll(".candidate-filters [data-filter]").forEach((item) => item.classList.toggle("active", item.dataset.filter === "audio"));
    } else {
      state.candidateFilter = "all";
      document.querySelectorAll(".candidate-filters [data-filter]").forEach((item) => item.classList.toggle("active", item.dataset.filter === "all"));
    }
    render();
  } catch (error) { if (state.sourceId === sourceId) { state.audioScanStatus = `音频扫描失败：${error.message}`; renderCandidates(); } }
  finally { button.disabled = false; button.textContent = "扫描此视频音频候选"; }
};
document.getElementById("markStartBtn").onclick = () => {
  state.markStartMs = els.player.currentTime * 1000;
  els.markHint.textContent = `已标记开始 ${Math.round(state.markStartMs)} ms，请再标记结束。`;
};
document.getElementById("markEndBtn").onclick = async () => {
  if (state.markStartMs == null) {
    showBanner("请先标记 swing 开始。");
    return;
  }
  await saveRange(state.markStartMs, els.player.currentTime * 1000);
};
document.getElementById("deleteRangeBtn").onclick = async () => {
  if (!state.sourceId || !state.rangeId) return;
  state.data = await api("/api/ranges", {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source_id: state.sourceId, range_id: state.rangeId }),
  });
  state.rangeId = null;
  render();
};
els.timelineComplete.onchange = async () => {
  if (!state.sourceId) return;
  state.data = await api("/api/timeline-complete", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source_id: state.sourceId, complete: els.timelineComplete.checked }),
  });
  render();
};
els.videoList.onclick = async (event) => {
  const item = event.target.closest("[data-source]");
  if (!item) return;
  state.sourceId = item.dataset.source;
  state.reviewComplete = false;
  state.audioScanStatus = "";
  state.candidateId = null;
  state.rangeId = null;
  const video = currentVideo();
  if (video?.status === "failed") {
    state.data = await api(`/api/retry/${video.source_id}`, { method: "POST" });
  }
  render();
};
function playCandidate(candidate) {
  const player = els.player;
  const start = candidate.window_start_ms / 1000;
  state.stopAtMs = candidate.window_end_ms;
  const startPlayback = () => {
    if (!Number.isFinite(player.duration) || start >= player.duration) {
      state.stopAtMs = null;
      return;
    }
    const playPromise = player.play();
    if (playPromise && typeof playPromise.catch === "function") {
      playPromise.catch((error) => {
        showBanner(`无法自动播放：${error.message}`);
      });
    }
  };
  if (state.pendingSeekHandler) player.removeEventListener("seeked", state.pendingSeekHandler);
  state.pendingSeekHandler = null;
  if (Math.abs(player.currentTime - start) < 0.05) {
    startPlayback();
    return;
  }
  state.pendingSeekHandler = () => {
    state.pendingSeekHandler = null;
    startPlayback();
  };
  player.addEventListener("seeked", state.pendingSeekHandler, { once: true });
  player.currentTime = start;
}

els.player.addEventListener("timeupdate", () => {
  if (state.stopAtMs == null) return;
  if (els.player.currentTime * 1000 >= state.stopAtMs) {
    state.stopAtMs = null;
    els.player.pause();
  }
});
els.candidateList.onclick = (event) => {
  const item = event.target.closest("[data-candidate]");
  if (!item) return;
  state.candidateId = item.dataset.candidate;
  state.reviewComplete = false;
  const candidate = currentCandidates().find((entry) => entry.candidate_id === state.candidateId);
  if (candidate) playCandidate(candidate);
  render();
};
els.rangeList.onclick = (event) => {
  const item = event.target.closest("[data-range]");
  if (!item) return;
  state.rangeId = item.dataset.range;
  const range = currentRanges().find((entry) => entry.range_id === state.rangeId);
  if (range) els.player.currentTime = range.start_ms / 1000;
  render();
};
document.querySelector(".review-bar").onclick = (event) => {
  const button = event.target.closest("[data-label]");
  if (button) labelCurrent(button.dataset.label);
};
document.querySelector(".candidate-filters").onclick = (event) => {
  const button = event.target.closest("[data-filter]");
  if (!button) return;
  state.candidateFilter = button.dataset.filter;
  state.reviewComplete = false;
  document.querySelectorAll(".candidate-filters [data-filter]").forEach((item) => item.classList.toggle("active", item === button));
  const candidates = visibleCandidates();
  const next = candidates.find((item) => !state.data.labels?.[item.candidate_id]);
  state.candidateId = next?.candidate_id || candidates[0]?.candidate_id || null;
  state.reviewComplete = Boolean(candidates.length && !next);
  state.initialCandidateSeekPending = Boolean(next);
  renderCandidates();
  renderTimeline();
  if (next && els.player.dataset.source === state.sourceId) els.player.currentTime = next.window_start_ms / 1000;
};
els.backupBox.onclick = async (event) => {
  const button = event.target.closest("[data-backup]");
  if (!button) return;
  state.data = await api("/api/backup/restore", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ backup_id: button.dataset.backup }),
  });
  render();
};
els.timeline.onmousedown = (event) => {
  state.dragStartX = event.offsetX;
};
els.timeline.onmouseup = async (event) => {
  if (state.dragStartX == null || !els.player.duration) return;
  const durationMs = els.player.duration * 1000;
  const startMs = (Math.min(state.dragStartX, event.offsetX) / els.timeline.clientWidth) * durationMs;
  const endMs = (Math.max(state.dragStartX, event.offsetX) / els.timeline.clientWidth) * durationMs;
  state.dragStartX = null;
  if (endMs - startMs < 80) {
    els.player.currentTime = startMs / 1000;
    return;
  }
  await saveRange(startMs, endMs);
};

window.addEventListener("keydown", (event) => {
  if (["INPUT", "TEXTAREA"].includes(document.activeElement.tagName) || event.ctrlKey || event.metaKey || event.altKey) return;
  const videos = state.data?.library?.videos || [];
  const candidates = visibleCandidates();
  const videoIndex = videos.findIndex((item) => item.source_id === state.sourceId);
  const candidateIndex = candidates.findIndex((item) => item.candidate_id === state.candidateId);
  if (event.repeat) return;
  if (event.code === "Space") {
    event.preventDefault();
    const selected = visibleCandidates().find((item) => item.candidate_id === state.candidateId);
    if (selected) playCandidate(selected);
    return;
  }
  if (event.key === "d" || event.key === "D") labelCurrent("baseball_swing");
  if (state.candidateFilter === "model" && (event.key === "y" || event.key === "Y")) labelCurrent("baseball_swing");
  if (event.key === "a" || event.key === "A") labelCurrent("other");
  if (event.key === "s" || event.key === "S") labelCurrent("skip");
  if (event.key === "n" || event.key === "N") labelCurrent("not_complete");
  if (event.key === "ArrowRight" && candidateIndex < candidates.length - 1) {
    state.candidateId = candidates[candidateIndex + 1].candidate_id;
    render();
  }
  if (event.key === "ArrowLeft" && candidateIndex > 0) {
    state.candidateId = candidates[candidateIndex - 1].candidate_id;
    render();
  }
  if (event.key === "]" && videoIndex < videos.length - 1) {
    state.sourceId = videos[videoIndex + 1].source_id;
    state.reviewComplete = false;
    state.candidateId = null;
    render();
  }
  if (event.key === "[" && videoIndex > 0) {
    state.sourceId = videos[videoIndex - 1].source_id;
    state.reviewComplete = false;
    state.candidateId = null;
    render();
  }
  if (event.key === "i" || event.key === "I") document.getElementById("markStartBtn").click();
  if (event.key === "o" || event.key === "O") document.getElementById("markEndBtn").click();
});

refresh();
setInterval(refresh, 1500);
requestAnimationFrame(drawOverlay);
