const CHANNEL_NAMES = {
  news_world: "世界新闻",
  news_cn: "国内资讯",
  academic: "学术前沿",
  video: "科普与视频",
  social: "热议广场",
};

const SEARCH_ENGINES = {
  bing: (q) => `https://www.bing.com/search?q=${encodeURIComponent(q)}`,
  google: (q) => `https://www.google.com/search?q=${encodeURIComponent(q)}`,
  bili: (q) => `https://search.bilibili.com/all?keyword=${encodeURIComponent(q)}`,
  zhihu: (q) => `https://www.zhihu.com/search?type=content&q=${encodeURIComponent(q)}`,
  arxiv: (q) => `https://arxiv.org/search/?query=${encodeURIComponent(q)}&searchtype=all`,
};

const VOICE_SPEEDS = [1.0, 1.25, 1.5];

const state = {
  digest: null,
  bookmarks: [],
  quickLinks: [],
  channel: "all",
  track: "all",
  keyword: "",
  engine: localStorage.getItem("dw_engine") || "bing",
  pollTimer: null,
  heroCandidates: [],
  heroIdx: 0,
  drawerMode: "item", // 'item' | 'poetry'
  drawerItem: null,
  chatHistory: [],
  chatBusy: false,
  musicList: [],
  currentTrackIdx: 0,
  isPlaying: false,
  voiceSpeedIdx: 0,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(str = "") {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function proxyMediaUrl(url = "") {
  if (!url) return "";
  return `/api/media/proxy?url=${encodeURIComponent(url)}`;
}

function formatSec(sec) {
  if (!Number.isFinite(sec) || sec < 0) return "0:00";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

// ==================== CLOCK & THEME ====================
function updateClock() {
  const now = new Date();
  const hh = String(now.getHours()).padStart(2, "0");
  const mm = String(now.getMinutes()).padStart(2, "0");
  $("liveClock").textContent = `${hh}:${mm}`;
  const weekdays = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
  $("dateLabel").textContent = `${now.getFullYear()}年${now.getMonth() + 1}月${now.getDate()}日 ${weekdays[now.getDay()]}`;
}

function applyThemeUI(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  const isDark = theme === "dark";
  $("themeIcon").textContent = isDark ? "☀" : "☾";
  $("themeLabel").textContent = isDark ? "浅色" : "深色";
  const metaTheme = document.querySelector('meta[name="theme-color"]');
  if (metaTheme) metaTheme.setAttribute("content", isDark ? "#0d0f13" : "#f3efe7");
}

function initTheme() {
  const saved = localStorage.getItem("dw_theme");
  const hour = new Date().getHours();
  const autoDark =
    (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) ||
    hour >= 19 ||
    hour < 7;
  applyThemeUI(saved || (autoDark ? "dark" : "light"));
}

function toggleTheme() {
  const cur = document.documentElement.getAttribute("data-theme") || "light";
  const next = cur === "dark" ? "light" : "dark";
  localStorage.setItem("dw_theme", next);
  applyThemeUI(next);
}

// ==================== SEARCH ====================
function initSearch() {
  const buttons = $("engineTabs").querySelectorAll(".engine-btn");
  buttons.forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.engine === state.engine);
    btn.addEventListener("click", () => {
      state.engine = btn.dataset.engine;
      localStorage.setItem("dw_engine", state.engine);
      buttons.forEach((b) => b.classList.toggle("active", b === btn));
      $("searchInput").focus();
    });
  });

  $("searchForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const q = $("searchInput").value.trim();
    if (!q) return;
    const fn = SEARCH_ENGINES[state.engine] || SEARCH_ENGINES.bing;
    window.open(fn(q), "_blank", "noopener");
  });

  document.addEventListener("keydown", (e) => {
    if (
      e.key === "/" &&
      document.activeElement.tagName !== "INPUT" &&
      document.activeElement.tagName !== "TEXTAREA"
    ) {
      e.preventDefault();
      $("searchInput").focus();
    }
    if (e.key === "Escape") {
      closeModal();
      closeDrawer();
      closeShotModal();
      closeMobileModal();
    }
  });
}

// ==================== API HELPERS (WITH PIN SUPPORT) ====================
async function apiGet(url) {
  const resp = await fetch(url);
  if (resp.status === 401) {
    $("pinOverlay").classList.remove("hidden");
    throw new Error("需要访问口令");
  }
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return resp.json();
}

async function apiSend(url, method, body) {
  const resp = await fetch(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (resp.status === 401) {
    $("pinOverlay").classList.remove("hidden");
    throw new Error("需要访问口令");
  }
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return resp.json();
}

// ==================== QUICK-LAUNCH BOOKMARKS BAR ====================
async function loadQuickLinks() {
  try {
    const res = await apiGet("/api/quick-links");
    state.quickLinks = res.quick_links || [];
    renderQuickLinks();
  } catch (err) {
    console.debug(err);
  }
}

function renderQuickLinks() {
  const bar = $("quickLinksBar");
  const linksHtml = state.quickLinks
    .map(
      (lk) =>
        `<a class="quick-link-pill" href="${escapeHtml(lk.url)}" target="_blank" rel="noopener"><span>${escapeHtml(lk.icon || "🔗")}</span><span>${escapeHtml(lk.name)}</span></a>`
    )
    .join("");
  bar.innerHTML = `${linksHtml}<button type="button" class="quick-link-pill edit-pill" id="btnEditQuickLinks">+ 自定义书签</button>`;
  $("btnEditQuickLinks").addEventListener("click", async () => {
    await openModal("links");
  });
}

// ==================== 3-MIN NEURAL TTS VOICE BRIEFING PLAYER ====================
function updateMediaSession(title, artist, artworkUrl = "/icon.svg", isVoice = false) {
  if (!("mediaSession" in navigator)) return;
  try {
    navigator.mediaSession.metadata = new MediaMetadata({
      title,
      artist,
      album: "晨阅 · DailyWeb",
      artwork: [{ src: artworkUrl || "/icon.svg", sizes: "512x512" }],
    });
    if (isVoice) {
      const va = $("voiceAudioEngine");
      navigator.mediaSession.setActionHandler("play", () => va.play());
      navigator.mediaSession.setActionHandler("pause", () => va.pause());
      navigator.mediaSession.setActionHandler("previoustrack", null);
      navigator.mediaSession.setActionHandler("nexttrack", null);
    } else {
      const ma = $("audioEngine");
      navigator.mediaSession.setActionHandler("play", () => ma.play());
      navigator.mediaSession.setActionHandler("pause", () => ma.pause());
      navigator.mediaSession.setActionHandler("previoustrack", () => {
        const idx = (state.currentTrackIdx - 1 + state.musicList.length) % state.musicList.length;
        playTrack(idx, true);
      });
      navigator.mediaSession.setActionHandler("nexttrack", () => {
        const idx = (state.currentTrackIdx + 1) % state.musicList.length;
        playTrack(idx, true);
      });
    }
  } catch (e) {}
}

function initVoiceBriefingPlayer() {
  const va = $("voiceAudioEngine");

  $("btnVoicePlay").addEventListener("click", () => {
    if (!va.src) return;
    if (va.paused) {
      // Pause music player to avoid overlapping audio
      $("audioEngine").pause();
      va.play().catch(() => {});
    } else {
      va.pause();
    }
  });

  $("voiceSeek").addEventListener("input", (e) => {
    if (va.duration && Number.isFinite(va.duration)) {
      va.currentTime = (Number(e.target.value) / 100) * va.duration;
    }
  });

  $("btnVoiceSpeed").addEventListener("click", () => {
    state.voiceSpeedIdx = (state.voiceSpeedIdx + 1) % VOICE_SPEEDS.length;
    const rate = VOICE_SPEEDS[state.voiceSpeedIdx];
    va.playbackRate = rate;
    $("btnVoiceSpeed").textContent = `${rate}x`;
  });

  va.addEventListener("play", () => {
    $("btnVoicePlay").textContent = "⏸";
    updateMediaSession(
      `${state.digest?.digest_date || "今日"} 晨间语音早报`,
      "晨阅 · Qwen3.5-4B 总编",
      "/icon.svg",
      true
    );
  });

  va.addEventListener("pause", () => {
    $("btnVoicePlay").textContent = "▶";
  });

  va.addEventListener("loadedmetadata", () => {
    if (va.duration && Number.isFinite(va.duration)) {
      $("voiceDurTime").textContent = formatSec(va.duration);
    }
  });

  va.addEventListener("timeupdate", () => {
    $("voiceCurTime").textContent = formatSec(va.currentTime);
    if (va.duration && Number.isFinite(va.duration)) {
      $("voiceDurTime").textContent = formatSec(va.duration);
      $("voiceSeek").value = String(Math.round((va.currentTime / va.duration) * 100));
    }
  });
}

function loadVoiceBriefing(audioUrl) {
  const bar = $("voiceBriefingBar");
  const va = $("voiceAudioEngine");
  if (document.body.classList.contains("print-mode")) {
    bar.classList.add("hidden");
    return;
  }
  if (audioUrl) {
    bar.classList.remove("hidden");
    if (va.dataset.rawUrl !== audioUrl) {
      va.src = audioUrl;
      va.dataset.rawUrl = audioUrl;
      va.playbackRate = VOICE_SPEEDS[state.voiceSpeedIdx];
      $("voiceCurTime").textContent = "0:00";
      $("voiceDurTime").textContent = "--:--";
      $("voiceSeek").value = "0";
      $("btnVoicePlay").textContent = "▶";
    }
  } else {
    bar.classList.add("hidden");
    va.removeAttribute("src");
    va.dataset.rawUrl = "";
  }
}

// ==================== BUILT-IN MUSIC PLAYER ====================
function initAudioPlayer() {
  const audio = $("audioEngine");

  $("btnPlayPause").addEventListener("click", () => {
    if (!state.musicList.length) return;
    if (audio.paused) {
      playTrack(state.currentTrackIdx, true);
    } else {
      audio.pause();
    }
  });

  $("btnPrevTrack").addEventListener("click", () => {
    if (!state.musicList.length) return;
    const nextIdx = (state.currentTrackIdx - 1 + state.musicList.length) % state.musicList.length;
    playTrack(nextIdx, true);
  });

  $("btnNextTrack").addEventListener("click", () => {
    if (!state.musicList.length) return;
    const nextIdx = (state.currentTrackIdx + 1) % state.musicList.length;
    playTrack(nextIdx, true);
  });

  $("playerSeek").addEventListener("input", (e) => {
    if (audio.duration && Number.isFinite(audio.duration)) {
      audio.currentTime = (Number(e.target.value) / 100) * audio.duration;
    }
  });

  audio.addEventListener("play", () => {
    state.isPlaying = true;
    $("btnPlayPause").textContent = "⏸";
    renderPlaylistRows();
    const m = state.musicList[state.currentTrackIdx];
    if (m) {
      updateMediaSession(m.title, m.artist, m.cover_url ? proxyMediaUrl(m.cover_url) : "/icon.svg", false);
    }
  });

  audio.addEventListener("pause", () => {
    state.isPlaying = false;
    $("btnPlayPause").textContent = "▶";
    renderPlaylistRows();
  });

  audio.addEventListener("timeupdate", () => {
    $("playerCurTime").textContent = formatSec(audio.currentTime);
    if (audio.duration && Number.isFinite(audio.duration)) {
      $("playerDurTime").textContent = formatSec(audio.duration);
      $("playerSeek").value = String(Math.round((audio.currentTime / audio.duration) * 100));
    }
  });

  audio.addEventListener("ended", () => {
    const nextIdx = (state.currentTrackIdx + 1) % state.musicList.length;
    playTrack(nextIdx, true);
  });

  audio.addEventListener("error", () => {
    $("playerHint").textContent = "当前曲目暂未获取到试听流，可点击右侧「QQ音乐 ↗」播放完整版。";
    $("playerHint").classList.remove("hidden");
    state.isPlaying = false;
    $("btnPlayPause").textContent = "▶";
  });
}

function loadMusicQueue(list) {
  state.musicList = list || [];
  state.currentTrackIdx = 0;
  if (!state.musicList.length) {
    $("playerTitle").textContent = "今日曲目待更新";
    $("playerArtist").textContent = "点击「更新」获取试听音源";
    $("musicPlaylist").innerHTML = "";
    return;
  }
  selectTrackUI(0);
  renderPlaylistRows();
}

function selectTrackUI(idx) {
  const m = state.musicList[idx];
  if (!m) return;
  state.currentTrackIdx = idx;
  const isPersonal = m.track === "personal";

  $("playerTitle").textContent = m.title;
  $("playerArtist").textContent = `${m.artist}${m.genre ? ` · ${m.genre}` : ""}${m.mood ? ` · ${m.mood}` : ""}`;
  $("playerNote").textContent = m.ai_note || "";
  $("playerTrackBadge").textContent = isPersonal ? "为你定制" : "公共破圈";
  $("playerTrackBadge").className = `badge ${isPersonal ? "personal" : "public"}`;
  $("playerQqLink").href = m.url || "#";

  const cover = $("playerCover");
  const fb = $("playerCoverFallback");
  if (m.cover_url) {
    cover.src = proxyMediaUrl(m.cover_url);
    cover.classList.remove("hidden");
    fb.classList.add("hidden");
    cover.onerror = () => {
      cover.classList.add("hidden");
      fb.classList.remove("hidden");
    };
  } else {
    cover.classList.add("hidden");
    fb.classList.remove("hidden");
  }

  const audio = $("audioEngine");
  if (document.body.classList.contains("print-mode")) {
    renderPlaylistRows();
    return;
  }
  const desiredSrc = m.preview_url ? proxyMediaUrl(m.preview_url) : "";
  if (desiredSrc) {
    $("playerHint").classList.add("hidden");
    if (audio.dataset.rawUrl !== m.preview_url) {
      audio.src = desiredSrc;
      audio.dataset.rawUrl = m.preview_url;
      $("playerCurTime").textContent = "0:00";
      $("playerDurTime").textContent = "0:30";
      $("playerSeek").value = "0";
    }
  } else {
    audio.removeAttribute("src");
    audio.dataset.rawUrl = "";
    $("playerHint").textContent = "该曲目暂未匹配试听流，可点右侧跳转 QQ音乐听完整版。";
    $("playerHint").classList.remove("hidden");
  }
  renderPlaylistRows();
}

function playTrack(idx, autoStart = true) {
  selectTrackUI(idx);
  const m = state.musicList[idx];
  const audio = $("audioEngine");
  if (autoStart && m && m.preview_url) {
    $("voiceAudioEngine").pause();
    audio.play().catch(() => {
      $("playerHint").textContent = "浏览器拦截了自动播放，请再点一次 ▶ 即可播放。";
      $("playerHint").classList.remove("hidden");
    });
  }
}

function renderPlaylistRows() {
  const container = $("musicPlaylist");
  container.innerHTML = state.musicList
    .map((m, idx) => {
      const active = idx === state.currentTrackIdx;
      const isPersonal = m.track === "personal";
      const icon = active && state.isPlaying ? "▮▮" : String(idx + 1).padStart(2, "0");
      return `
        <div class="playlist-row ${active ? "active" : ""}" data-idx="${idx}">
          <div class="playlist-left">
            <span class="playlist-index">${icon}</span>
            <div style="min-width:0">
              <div class="playlist-name">${escapeHtml(m.title)}</div>
              <div class="playlist-sub">${escapeHtml(m.artist)}${m.preview_url ? "" : " · 仅外链"}</div>
            </div>
          </div>
          <span class="badge ${isPersonal ? "personal" : "public"}">
            ${isPersonal ? "定制" : "公共"}
          </span>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".playlist-row").forEach((row) => {
    row.addEventListener("click", () => {
      const idx = Number(row.dataset.idx);
      const audio = $("audioEngine");
      if (idx === state.currentTrackIdx && !audio.paused) {
        audio.pause();
      } else {
        playTrack(idx, true);
      }
    });
  });
}

// ==================== HERO SPOTLIGHT (HD LANDSCAPE PREFERRED + 3-STORY SWITCHER) ====================
function pickHeroCandidates(items) {
  if (!items || !items.length) return [];
  const scored = items.map((it) => {
    const img = (it.extra?.image_url || "").toLowerCase();
    let visualBonus = 0;
    if (img) {
      visualBonus += 2.0;
      // Prefer reliable widescreen high-res photography / video covers over tiny thumbs
      if (img.includes("hdslb.com") || img.includes("ytimg.com") || img.includes("bbci.co.uk") || img.includes("quantamagazine") || img.includes("aljazeera") || img.includes("npr.org") || img.includes("huggingface.co")) {
        visualBonus += 1.5;
      }
      if (img.includes("doubanio.com") || img.includes("/tmb/")) {
        visualBonus -= 1.0;
      }
    }
    return { it, rank: (it.score || 3.0) + visualBonus };
  });
  scored.sort((a, b) => b.rank - a.rank);
  return scored.slice(0, 3).map((x) => x.it);
}

function renderActiveHero() {
  const hero = state.heroCandidates[state.heroIdx] || null;
  const imgEl = $("heroCoverImg");
  const sw = $("heroSwitcher");

  if (state.heroCandidates.length > 1) {
    sw.classList.remove("hidden");
    $("heroSwitchIdx").textContent = `${state.heroIdx + 1} / ${state.heroCandidates.length}`;
  } else {
    sw.classList.add("hidden");
  }

  if (hero) {
    $("heroHeadline").textContent = hero.title;
    $("heroSub").textContent = hero.summary_zh || hero.raw_snippet || "";
    $("heroSource").textContent = `${hero.source_name} · ${CHANNEL_NAMES[hero.channel] || hero.channel}`;
    $("heroTrackBadge").textContent = hero.track === "personal" ? "个性定制 25%" : "公共无痕 75%";
    $("heroOpenLink").href = hero.url;
    $("heroPreviewBtn").textContent = hero.extra?.video_embed_url ? "▶ 页内播放视频" : "📖 页内展开阅读";

    if (hero.extra?.image_url) {
      imgEl.src = proxyMediaUrl(hero.extra.image_url);
      imgEl.classList.remove("hidden");
      imgEl.onerror = () => imgEl.classList.add("hidden");
    } else {
      imgEl.classList.add("hidden");
    }
  } else {
    $("heroHeadline").textContent = "开启你的每日晨阅";
    $("heroSub").textContent = "点击右上角「更新」，本地 Qwen3.5-4B 将在 2 分钟内为你整理今日全球要闻、学术前沿、B站精选与慢享图文。";
    imgEl.classList.add("hidden");
  }
}

function renderHeroSpotlight(data) {
  state.heroCandidates = pickHeroCandidates(data.items || []);
  state.heroIdx = 0;
  renderActiveHero();

  if (data.briefing) {
    $("briefingText").textContent = data.briefing.briefing_md || "";
    const hl = data.briefing.highlights || [];
    $("briefingHighlights").innerHTML = hl.map((line) => `<li>${escapeHtml(line)}</li>`).join("");

    loadVoiceBriefing(data.briefing.audio_url || "");

    const stats = data.briefing.stats || {};
    const pubPct = stats.public_pct ?? 75;
    const perPct = stats.personal_pct ?? 25;
    $("quotaPill").textContent = `公共 ${pubPct}% · 个性 ${perPct}%`;
    $("quotaSegPublic").style.width = `${pubPct}%`;
    $("quotaSegPersonal").style.width = `${perPct}%`;
    $("quotaLegend").textContent =
      `今日精选 ${stats.total || 0} 条（无痕公共 ${stats.public_count || 0} 条 / 个人定制 ${stats.personal_count || 0} 条）· 模型 ${data.briefing.model_name || "qwen3.5:4b"}`;
  } else {
    loadVoiceBriefing("");
  }
}

function renderDigest(data) {
  state.digest = data;

  const sel = $("dateSelect");
  const dates = data.available_dates?.length ? data.available_dates : [data.digest_date];
  sel.innerHTML = dates
    .map((d) => `<option value="${escapeHtml(d)}" ${d === data.digest_date ? "selected" : ""}>${escapeHtml(d)}</option>`)
    .join("");

  renderHeroSpotlight(data);
  loadMusicQueue(data.music || []);

  if (data.poetry) {
    const p = data.poetry;
    $("poetryTitle").textContent = p.title;
    $("poetryAuthor").textContent = `${p.dynasty} · ${p.author}`;
    $("poetryKind").textContent = `${p.kind}${p.track === "personal" ? " · 主题呼应" : ""}`;
    $("poetryContent").textContent = p.content;
    $("poetryNote").textContent = p.ai_note || p.annotation || "";
    $("poetryAnnotation").textContent = p.annotation || "";
  }

  renderMagazine();
}

// ==================== DISTINCT VISUAL CARD ARCHETYPES ====================
function filterItems(list) {
  let out = list || [];
  if (state.track !== "all") {
    out = out.filter((it) => it.track === state.track);
  }
  const kw = state.keyword.trim().toLowerCase();
  if (kw) {
    out = out.filter((it) => {
      const hay = `${it.title} ${it.summary_zh} ${it.source_name} ${(it.tags || []).join(" ")}`.toLowerCase();
      return hay.includes(kw);
    });
  }
  return out;
}

function cardFooterHtml(it, isVideo = false) {
  const extra = it.extra || {};
  const bits = [];
  if (extra.views) bits.push(`▶ ${extra.views}`);
  if (extra.points) bits.push(`▲ ${extra.points}`);
  if (extra.upvotes) bits.push(`★ ${extra.upvotes}`);
  if (it.author) bits.push(it.author);

  return `
    <div class="card-footer">
      <span>${escapeHtml(bits.slice(0, 2).join(" · ") || it.published_at || "今日")}</span>
      <div class="card-actions">
        <button class="mini-btn expand-btn" data-act="preview">${isVideo ? "▶ 播放 / 伴读" : "📖 阅读 / 伴读"}</button>
        <button class="mini-btn ${it.feedback === 1 ? "active" : ""}" data-act="like" title="喜欢">👍</button>
        <button class="mini-btn ${it.feedback === -1 ? "active" : ""}" data-act="dislike" title="减少">👎</button>
        <button class="mini-btn ${it.bookmarked ? "active" : ""}" data-act="bookmark" title="收藏">
          ${it.bookmarked ? "🔖" : "☆"}
        </button>
      </div>
    </div>
  `;
}

function renderVideoSection(items, title = "🎬 科普与精选视频画廊", sub = "点击封面可页内播放视频，并结合高赞热评与本地 Qwen 伴读") {
  if (!items.length) return "";
  const cards = items
    .map((it, idx) => {
      const isPersonal = it.track === "personal";
      const img = it.extra?.image_url ? proxyMediaUrl(it.extra.image_url) : "";
      const dur = it.extra?.duration || "";
      const featured = idx === 0 && items.length >= 3 ? "featured" : "";
      const tags = (it.tags || []).map((t) => `<span class="tag-chip">#${escapeHtml(t)}</span>`).join("");
      return `
        <article class="video-card ${featured}" data-id="${it.id}">
          <div class="video-thumb-box" data-act="preview">
            ${img ? `<img class="video-thumb-img" src="${img}" alt="" loading="lazy" referrerpolicy="no-referrer" />` : ""}
            <div class="video-play-overlay">
              <div class="play-circle">▶</div>
            </div>
            <span class="video-track-pin badge ${isPersonal ? "personal" : "public"}">
              ${isPersonal ? "个性 25%" : "公共无痕"}
            </span>
            ${dur ? `<span class="video-duration-pill">${escapeHtml(dur)}</span>` : ""}
          </div>
          <div class="video-body">
            <div class="card-meta">
              <span class="source-label">${escapeHtml(it.source_name)}</span>
              <span>${escapeHtml(it.author || "")}</span>
            </div>
            <div class="card-title" data-act="preview">${escapeHtml(it.title)}</div>
            <p class="card-summary">${escapeHtml(it.summary_zh || it.raw_snippet || "")}</p>
            ${isPersonal && it.reason_zh ? `<div class="card-reason">✦ ${escapeHtml(it.reason_zh)}</div>` : ""}
            ${tags ? `<div class="card-tags">${tags}</div>` : ""}
            ${cardFooterHtml(it, true)}
          </div>
        </article>
      `;
    })
    .join("");

  return `
    <div class="section-block">
      <div class="section-block-head">
        <h2 class="section-title">${title}</h2>
        <span class="section-sub">${sub}</span>
      </div>
      <div class="video-grid">${cards}</div>
    </div>
  `;
}

function renderNewsSection(items, title = "📰 世界与国内图文要闻", sub = "不对称报刊排版 · 首条焦点头条 + 图文卡片") {
  if (!items.length) return "";
  const sorted = items.slice().sort((a, b) => {
    const ai = a.extra?.image_url ? 1 : 0;
    const bi = b.extra?.image_url ? 1 : 0;
    if (ai !== bi) return bi - ai;
    return (b.score || 0) - (a.score || 0);
  });

  const cards = sorted
    .map((it, idx) => {
      const isPersonal = it.track === "personal";
      const img = it.extra?.image_url ? proxyMediaUrl(it.extra.image_url) : "";
      const isLead = idx === 0 && sorted.length >= 3;
      const tags = (it.tags || []).map((t) => `<span class="tag-chip">#${escapeHtml(t)}</span>`).join("");

      return `
        <article class="news-card ${isPersonal ? "personal" : "public"} ${isLead ? "lead" : ""} ${img ? "" : "no-img"}" data-id="${it.id}">
          ${
            img
              ? `<div class="news-thumb-wrap" data-act="preview">
                  <img src="${img}" alt="" loading="lazy" referrerpolicy="no-referrer" />
                 </div>`
              : ""
          }
          <div class="news-content">
            <div class="card-meta">
              <div class="meta-left">
                <span class="source-label">${escapeHtml(it.source_name)}</span>
                <span>· ${escapeHtml(CHANNEL_NAMES[it.channel] || "")}</span>
              </div>
              <span class="badge ${isPersonal ? "personal" : "public"}">
                ${isPersonal ? "个性 25%" : "公共无痕"}
              </span>
            </div>
            <div class="card-title" data-act="preview">${escapeHtml(it.title)}</div>
            <p class="card-summary">${escapeHtml(it.summary_zh || it.raw_snippet || "")}</p>
            ${isPersonal && it.reason_zh ? `<div class="card-reason">✦ ${escapeHtml(it.reason_zh)}</div>` : ""}
            ${tags ? `<div class="card-tags">${tags}</div>` : ""}
            ${cardFooterHtml(it, false)}
          </div>
        </article>
      `;
    })
    .join("");

  return `
    <div class="section-block">
      <div class="section-block-head">
        <h2 class="section-title">${title}</h2>
        <span class="section-sub">${sub}</span>
      </div>
      <div class="news-mosaic">${cards}</div>
    </div>
  `;
}

function renderAcademicSection(items, title = "🔬 学术前沿与双语期刊", sub = "英文前沿研究 + 本地 Qwen3.5-4B 中文核心拆解") {
  if (!items.length) return "";
  const cards = items
    .map((it) => {
      const isPersonal = it.track === "personal";
      const tags = (it.tags || []).map((t) => `<span class="tag-chip">#${escapeHtml(t)}</span>`).join("");
      return `
        <article class="academic-card ${isPersonal ? "personal" : "public"}" data-id="${it.id}">
          <div class="card-meta">
            <span class="source-label">${escapeHtml(it.source_name)}</span>
            <span class="badge ${isPersonal ? "personal" : "public"}">
              ${isPersonal ? "个性追踪 25%" : "公共前沿"}
            </span>
          </div>
          <div class="card-title" data-act="preview">${escapeHtml(it.title)}</div>
          <div class="academic-zh-box">${escapeHtml(it.summary_zh || it.raw_snippet || "")}</div>
          ${isPersonal && it.reason_zh ? `<div class="card-reason">✦ ${escapeHtml(it.reason_zh)}</div>` : ""}
          ${tags ? `<div class="card-tags">${tags}</div>` : ""}
          ${cardFooterHtml(it, false)}
        </article>
      `;
    })
    .join("");

  return `
    <div class="section-block">
      <div class="section-block-head">
        <h2 class="section-title">${title}</h2>
        <span class="section-sub">${sub}</span>
      </div>
      <div class="academic-grid">${cards}</div>
    </div>
  `;
}

function renderSocialSection(items, title = "🔥 热议广场与公共榜单", sub = "微博热搜 · 知乎热榜 · Hacker News · V2EX · RSSHub") {
  if (!items.length) return "";
  const rows = items
    .map((it, idx) => {
      const isPersonal = it.track === "personal";
      const img = it.extra?.image_url ? proxyMediaUrl(it.extra.image_url) : "";
      const rankStr = String(idx + 1).padStart(2, "0");
      return `
        <article class="social-row-card ${idx < 3 ? "top3" : ""}" data-id="${it.id}">
          <div class="rank-num">${rankStr}</div>
          <div class="social-row-main">
            <div class="card-meta">
              <span class="source-label">${escapeHtml(it.source_name)}</span>
              <span class="badge ${isPersonal ? "personal" : "public"}">
                ${isPersonal ? "个性 25%" : "公共热议"}
              </span>
            </div>
            <div class="card-title" data-act="preview">${escapeHtml(it.title)}</div>
            <p class="card-summary">${escapeHtml(it.summary_zh || it.raw_snippet || "")}</p>
            ${isPersonal && it.reason_zh ? `<div class="card-reason">✦ ${escapeHtml(it.reason_zh)}</div>` : ""}
            ${cardFooterHtml(it, false)}
          </div>
          ${img ? `<img class="social-thumb" src="${img}" alt="" loading="lazy" referrerpolicy="no-referrer" data-act="preview" />` : ""}
        </article>
      `;
    })
    .join("");

  return `
    <div class="section-block">
      <div class="section-block-head">
        <h2 class="section-title">${title}</h2>
        <span class="section-sub">${sub}</span>
      </div>
      <div class="social-board">${rows}</div>
    </div>
  `;
}

function renderMagazine() {
  const container = $("magazineContainer");
  const empty = $("emptyState");
  const sourceList = state.channel === "bookmarks" ? state.bookmarks : state.digest?.items || [];
  const filtered = filterItems(sourceList);

  if (!filtered.length) {
    container.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  let html = "";
  if (state.channel === "all") {
    const videos = filtered.filter((x) => x.channel === "video");
    const news = filtered.filter((x) => x.channel === "news_world" || x.channel === "news_cn");
    const academic = filtered.filter((x) => x.channel === "academic");
    const social = filtered.filter((x) => x.channel === "social");

    html += renderVideoSection(videos);
    html += renderNewsSection(news);
    html += renderAcademicSection(academic);
    html += renderSocialSection(social);
  } else if (state.channel === "video") {
    html = renderVideoSection(filtered);
  } else if (state.channel === "news_world") {
    html = renderNewsSection(filtered, "🌍 世界新闻", "国际主流权威媒体 · 75% 无痕公共 + 25% 专题追踪");
  } else if (state.channel === "news_cn") {
    html = renderNewsSection(filtered, "🇨🇳 国内资讯", "国内要闻与深度科技文化资讯");
  } else if (state.channel === "academic") {
    html = renderAcademicSection(filtered);
  } else if (state.channel === "social") {
    html = renderSocialSection(filtered);
  } else if (state.channel === "bookmarks") {
    html = renderNewsSection(filtered, "🔖 我的收藏夹", "稍后细看与长期沉淀的内容");
  }

  container.innerHTML = html;
  bindCardEvents(container);
}

function findItemById(id) {
  const list = state.channel === "bookmarks" ? state.bookmarks : state.digest?.items || [];
  return list.find((x) => x.id === id) || (state.digest?.items || []).find((x) => x.id === id);
}

function bindCardEvents(root) {
  root.querySelectorAll("[data-act]").forEach((el) => {
    el.addEventListener("click", async (e) => {
      e.stopPropagation();
      const card = el.closest("[data-id]");
      if (!card) return;
      const id = Number(card.dataset.id);
      const item = findItemById(id);
      if (!item) return;

      const act = el.dataset.act;
      if (act === "preview") {
        openDrawer(item);
        return;
      }

      await handleItemAction(item, act);
    });
  });
}

async function handleItemAction(item, act) {
  let payload = {};
  if (act === "bookmark") payload = { bookmarked: item.bookmarked ? 0 : 1 };
  if (act === "like") payload = { feedback: item.feedback === 1 ? 0 : 1 };
  if (act === "dislike") payload = { feedback: item.feedback === -1 ? 0 : -1 };

  const res = await apiSend(`/api/items/${item.id}/state`, "POST", payload);
  Object.assign(item, res.item);

  if (state.drawerItem && state.drawerItem.id === item.id) {
    syncDrawerButtons(item);
  }
  if (state.channel === "bookmarks") {
    await loadBookmarks();
  } else {
    renderMagazine();
  }
}

// ==================== SLIDE-OVER READER, VIDEO & COMPANION AI CHAT ====================
function syncDrawerButtons(item) {
  $("drawerLikeBtn").classList.toggle("primary", item.feedback === 1);
  $("drawerDislikeBtn").classList.toggle("primary", item.feedback === -1);
  $("drawerBookmarkBtn").textContent = item.bookmarked ? "🔖 已收藏" : "🔖 收藏";
  $("drawerBookmarkBtn").classList.toggle("primary", Boolean(item.bookmarked));
}

function resetCompanionChat() {
  state.chatHistory = [];
  state.chatBusy = false;
  $("chatMessages").innerHTML = "";
  $("chatInput").value = "";
  $("btnChatSend").disabled = false;
}

async function openDrawer(item) {
  state.drawerMode = "item";
  state.drawerItem = item;
  resetCompanionChat();

  const isPersonal = item.track === "personal";
  $("drawerActionGroup").classList.remove("hidden");
  $("drawerOriginalLink").classList.remove("hidden");
  $("drawerTrackBadge").textContent = isPersonal ? "个性定制 25%" : "公共无痕 75%";
  $("drawerTrackBadge").className = `badge ${isPersonal ? "personal" : "public"}`;
  $("drawerSource").textContent = `${item.source_name} · ${CHANNEL_NAMES[item.channel] || item.channel}`;
  $("drawerDate").textContent = item.published_at || "";
  $("drawerTitle").textContent = item.title;
  $("drawerAuthorLine").textContent = [
    item.author ? `作者 / UP 主：${item.author}` : "",
    item.extra?.duration ? `时长：${item.extra.duration}` : "",
    item.extra?.views ? `播放：${item.extra.views}` : "",
  ]
    .filter(Boolean)
    .join("  ·  ");

  $("drawerSummary").textContent = item.summary_zh || item.raw_snippet || "";
  if (isPersonal && item.reason_zh) {
    $("drawerReason").textContent = `✦ 推荐理由：${item.reason_zh}`;
    $("drawerReason").classList.remove("hidden");
  } else {
    $("drawerReason").classList.add("hidden");
  }

  $("drawerOriginalLink").href = item.url;
  $("drawerTags").innerHTML = (item.tags || [])
    .map((t) => `<span class="tag-chip">#${escapeHtml(t)}</span>`)
    .join("");
  syncDrawerButtons(item);

  const videoWrap = $("drawerVideoWrap");
  const videoFrame = $("drawerVideoFrame");
  const imgWrap = $("drawerImageWrap");
  const imgEl = $("drawerImage");

  const embedUrl = item.extra?.video_embed_url || "";
  if (embedUrl) {
    videoFrame.src = embedUrl;
    videoWrap.classList.remove("hidden");
    imgWrap.classList.add("hidden");
  } else {
    videoFrame.src = "";
    videoWrap.classList.add("hidden");
    if (item.extra?.image_url) {
      imgEl.src = proxyMediaUrl(item.extra.image_url);
      imgWrap.classList.remove("hidden");
    } else {
      imgWrap.classList.add("hidden");
    }
  }

  const bodyEl = $("drawerArticleBody");
  bodyEl.innerHTML = `<div class="drawer-loading">正在抓取原文正文与详细内容…</div>`;
  $("readerDrawer").classList.remove("hidden");
  $("drawerScroll").scrollTop = 0;

  try {
    const preview = await apiGet(`/api/items/${item.id}/preview`);
    if (state.drawerMode !== "item" || state.drawerItem?.id !== item.id) return;

    if (!embedUrl && preview.image_url && imgWrap.classList.contains("hidden")) {
      imgEl.src = proxyMediaUrl(preview.image_url);
      imgWrap.classList.remove("hidden");
    }

    const paras = preview.paragraphs || [];
    if (paras.length) {
      bodyEl.innerHTML = paras.map((p) => `<p>${escapeHtml(p)}</p>`).join("");
    } else {
      bodyEl.innerHTML = `<p style="color:var(--text-muted)">该源站限制了正文直读，上方已提供本地 Qwen3.5-4B 核心提炼，可在下方直接伴读提问或前往原站查看。</p>`;
    }
  } catch (err) {
    bodyEl.innerHTML = `<p>${escapeHtml(item.extra?.full_excerpt || item.raw_snippet || "请点击右下角前往原站阅读完整内容。")}</p>`;
  }
}

function openPoetryDrawer() {
  const p = state.digest?.poetry;
  if (!p) return;
  state.drawerMode = "poetry";
  state.drawerItem = null;
  resetCompanionChat();

  $("drawerActionGroup").classList.add("hidden");
  $("drawerOriginalLink").classList.add("hidden");
  $("drawerVideoWrap").classList.add("hidden");
  $("drawerVideoFrame").src = "";
  $("drawerImageWrap").classList.add("hidden");

  $("drawerTrackBadge").textContent = p.kind || "诗词";
  $("drawerTrackBadge").className = "badge neutral";
  $("drawerSource").textContent = "每日一诗 · 古文伴读";
  $("drawerDate").textContent = state.digest?.digest_date || "";
  $("drawerTitle").textContent = `《${p.title}》`;
  $("drawerAuthorLine").textContent = `${p.dynasty} · ${p.author}`;
  $("drawerSummary").textContent = p.ai_note || "";
  $("drawerReason").classList.add("hidden");
  $("drawerTags").innerHTML = "";
  $("drawerArticleBody").innerHTML = `
    <div class="poetry-content" style="margin:0">${escapeHtml(p.content)}</div>
    ${p.annotation ? `<p><strong>背景与注释：</strong>${escapeHtml(p.annotation)}</p>` : ""}
  `;
  $("readerDrawer").classList.remove("hidden");
  $("drawerScroll").scrollTop = 0;
}

function closeDrawer() {
  $("readerDrawer").classList.add("hidden");
  $("drawerVideoFrame").src = "";
  state.drawerItem = null;
}

async function sendCompanionQuestion(question) {
  if (state.chatBusy || !question.trim()) return;
  state.chatBusy = true;
  $("btnChatSend").disabled = true;

  const box = $("chatMessages");
  const userEl = document.createElement("div");
  userEl.className = "chat-bubble user";
  userEl.textContent = question;
  box.appendChild(userEl);

  const aiEl = document.createElement("div");
  aiEl.className = "chat-bubble assistant";
  aiEl.textContent = "正在思考…";
  box.appendChild(aiEl);
  $("drawerScroll").scrollTop = $("drawerScroll").scrollHeight;

  const endpoint =
    state.drawerMode === "poetry"
      ? `/api/poetry/chat?date=${encodeURIComponent(state.digest?.digest_date || "")}`
      : `/api/items/${state.drawerItem.id}/chat`;

  let fullReply = "";
  try {
    const resp = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, history: state.chatHistory }),
    });
    if (!resp.ok || !resp.body) {
      throw new Error(`HTTP ${resp.status}`);
    }
    aiEl.textContent = "";
    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      fullReply += decoder.decode(value, { stream: true });
      aiEl.textContent = fullReply;
      $("drawerScroll").scrollTop = $("drawerScroll").scrollHeight;
    }
    state.chatHistory.push({ role: "user", content: question });
    state.chatHistory.push({ role: "assistant", content: fullReply });
  } catch (err) {
    aiEl.textContent = `问答失败：${err.message}`;
  } finally {
    state.chatBusy = false;
    $("btnChatSend").disabled = false;
  }
}

// ==================== MOBILE QR MODAL ====================
async function openMobileModal() {
  $("mobileModal").classList.remove("hidden");
  const grid = $("mobileEndpointsGrid");
  grid.innerHTML = `<div class="drawer-loading">正在检测本机局域网与 Tailscale 地址…</div>`;
  try {
    const info = await apiGet("/api/network/mobile-info");
    if (!info.endpoints || !info.endpoints.length) {
      grid.innerHTML = `<div class="drawer-loading">未检测到非本机网卡地址，请检查电脑网络连接。</div>`;
      return;
    }
    grid.innerHTML = info.endpoints
      .map(
        (ep) => `
          <div class="qr-card">
            <span class="badge public">${escapeHtml(ep.kind)}</span>
            <div class="qr-svg-wrap">${ep.qr_svg}</div>
            <div class="qr-url">${escapeHtml(ep.url)}</div>
          </div>
        `
      )
      .join("");
  } catch (err) {
    grid.innerHTML = `<div class="drawer-loading">获取地址失败：${escapeHtml(err.message)}</div>`;
  }
}

function closeMobileModal() {
  $("mobileModal").classList.add("hidden");
}

// ==================== SCREENSHOT MODAL ====================
function openShotModal() {
  $("screenshotModal").classList.remove("hidden");
  $("shotStatus").textContent = "";
}

function closeShotModal() {
  $("screenshotModal").classList.add("hidden");
}

async function generateNewspaperScreenshot() {
  const btn = $("btnGenerateShot");
  const status = $("shotStatus");
  const resultBox = $("shotResultBox");

  const scope = $("shotScope").value;
  const themeChoice = $("shotTheme").value;
  const theme =
    themeChoice === "current"
      ? document.documentElement.getAttribute("data-theme") || "light"
      : themeChoice;
  const scale = Number($("shotScale").value) || 1.5;

  btn.disabled = true;
  status.textContent = "正在调用本机 Edge 渲染整版报纸长图并等待所有封面加载（约 3~6 秒）…";

  try {
    const res = await apiSend("/api/export/screenshot", "POST", {
      date: state.digest?.digest_date || null,
      theme,
      channel: state.channel === "bookmarks" ? "all" : state.channel,
      track: state.track,
      scope,
      width: 1480,
      scale,
    });
    if (!res.ok) {
      status.textContent = res.error || "生成失败";
      return;
    }
    status.textContent = "生成成功！已同步保存到本地 data/exports 目录。";
    $("shotMetaInfo").textContent = `${res.filename} · ${res.width}×${res.height}px · ${res.size_kb} KB`;
    $("btnDownloadShot").href = res.download_url;
    $("btnDownloadShot").setAttribute("download", res.filename);
    $("btnOpenShotTab").href = res.preview_url;
    $("shotPreviewImg").src = res.preview_url;
    resultBox.classList.remove("hidden");
  } catch (err) {
    status.textContent = `生成失败：${err.message}`;
  } finally {
    btn.disabled = false;
  }
}

// ==================== DATA & STATUS ====================
async function loadDigest(date = null) {
  const url = date ? `/api/digest?date=${encodeURIComponent(date)}` : "/api/digest";
  const data = await apiGet(url);
  renderDigest(data);
}

async function loadBookmarks() {
  const data = await apiGet("/api/bookmarks");
  state.bookmarks = data.items || [];
  renderMagazine();
}

async function checkStatus() {
  try {
    const st = await apiGet("/api/status");
    const dot = $("statusDot");
    const txt = $("statusText");
    const pipe = st.pipeline || {};
    const oll = st.ollama || {};
    const last = st.last_run;

    if (pipe.running) {
      dot.className = "status-dot busy";
      txt.textContent = pipe.message || "正在更新…";
      $("progressBanner").classList.remove("hidden");
      $("progressMessage").textContent = pipe.message || "处理中…";
      $("progressPct").textContent = `${pipe.progress || 0}%`;
      $("progressFill").style.width = `${pipe.progress || 0}%`;
      $("btnRefresh").disabled = true;
      scheduleStatusPoll();
    } else {
      $("progressBanner").classList.add("hidden");
      $("btnRefresh").disabled = false;
      if (state.pollTimer) {
        clearTimeout(state.pollTimer);
        state.pollTimer = null;
        await loadDigest();
      }
      if (!oll.ok) {
        dot.className = "status-dot ok";
        txt.textContent = `离线缓存已就绪 · 更新/伴读时自动唤醒本地 ${oll.model || "qwen3.5:4b"}`;
      } else if (last && last.status === "success") {
        dot.className = "status-dot ok";
        const fin = (last.finished_at || "").replace("T", " ").slice(5, 16);
        txt.textContent = `本地 ${oll.model} 就绪 · 上次更新 ${fin}（耗时 ${last.duration_seconds}s）`;
      } else {
        dot.className = "status-dot ok";
        txt.textContent = `本地 ${oll.model} 已连接 · 每日 07:00 自动更新`;
      }
    }
  } catch (err) {
    $("statusDot").className = "status-dot err";
    $("statusText").textContent = "无法连接本地后端服务";
  }
}

function scheduleStatusPoll() {
  if (state.pollTimer) clearTimeout(state.pollTimer);
  state.pollTimer = setTimeout(checkStatus, 1800);
}

// ==================== MODAL: PROFILE, IMPORT, LINKS, SYSTEM ====================
function switchModalTab(target) {
  $("modalTabs").querySelectorAll(".modal-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === target));
  $("tabImport").classList.toggle("hidden", target !== "import");
  $("tabProfile").classList.toggle("hidden", target !== "profile");
  $("tabLinks").classList.toggle("hidden", target !== "links");
  $("tabSystem").classList.toggle("hidden", target !== "system");
}

async function openModal(initialTab = "import") {
  $("profileModal").classList.remove("hidden");
  switchModalTab(initialTab);
  await Promise.all([loadProfileIntoModal(), loadConfigIntoModal()]);
  $("quickLinksEditor").value = state.quickLinks
    .map((lk) => `${lk.icon || "🔗"} | ${lk.name} | ${lk.url}`)
    .join("\n");
}

function closeModal() {
  $("profileModal").classList.add("hidden");
}

function showInlineMsg(elId, text, isError = false) {
  const el = $(elId);
  el.textContent = text;
  el.classList.remove("hidden", "error");
  if (isError) el.classList.add("error");
}

async function loadProfileIntoModal() {
  const p = await apiGet("/api/profile");
  $("profSummary").value = p.summary || "";
  $("profTopics").value = (p.topics || []).join(", ");
  $("profAcademic").value = (p.academic_keywords || []).join(", ");
  $("profVideoKw").value = (p.video_keywords || []).join(", ");
  $("profBiliUps").value = (p.bilibili_fav_ups || []).join(", ");
  $("profMusicGenres").value = (p.music_genres || []).join(", ");
  $("profMusicArtists").value = (p.music_artists || []).join(", ");
  $("profBlocked").value = (p.blocked_keywords || []).join(", ");

  const bs = p.bilibili_source_stats || {};
  $("biliStat").textContent = bs.imported
    ? `已导入 ${bs.folder_count || (bs.folders || []).length || 0} 个收藏夹 · ${bs.video_count || 0} 条视频 (${bs.updated_at || ""})`
    : "尚未导入 B站数据";

  const ms = p.music_source_stats || {};
  $("qqStat").textContent = ms.imported
    ? `已导入「${ms.playlist_name || "歌单"}」共 ${ms.song_count || 0} 首 (${ms.updated_at || ""})`
    : "尚未导入 QQ音乐数据";
}

async function loadConfigIntoModal() {
  const c = await apiGet("/api/config");
  $("cfgModel").value = c.ollama?.model || "qwen3.5:4b";
  $("cfgProxy").value = c.network?.proxy_url || "";
  $("cfgPublicRatio").value = c.quotas?.public_ratio ?? 0.75;
  $("cfgRsshub").value = c.network?.rsshub_url || "http://127.0.0.1:1200";
  $("cfgTtsVoice").value = c.tts?.voice || "zh-CN-XiaoxiaoNeural";
  $("cfgAccessPin").value = c.server?.access_pin || "";
}

function splitCsv(val) {
  return String(val || "")
    .split(/[,，\n]/)
    .map((x) => x.trim())
    .filter(Boolean);
}

function initEvents() {
  $("btnTheme").addEventListener("click", toggleTheme);
  $("btnScreenshot").addEventListener("click", openShotModal);
  $("btnCloseShotModal").addEventListener("click", closeShotModal);
  $("screenshotModal").addEventListener("click", (e) => {
    if (e.target === $("screenshotModal")) closeShotModal();
  });
  $("btnGenerateShot").addEventListener("click", generateNewspaperScreenshot);

  $("btnMobile").addEventListener("click", openMobileModal);
  $("btnCloseMobileModal").addEventListener("click", closeMobileModal);
  $("mobileModal").addEventListener("click", (e) => {
    if (e.target === $("mobileModal")) closeMobileModal();
  });

  $("dateSelect").addEventListener("change", (e) => loadDigest(e.target.value));

  $("btnHeroPrev").addEventListener("click", () => {
    if (!state.heroCandidates.length) return;
    state.heroIdx = (state.heroIdx - 1 + state.heroCandidates.length) % state.heroCandidates.length;
    renderActiveHero();
  });

  $("btnHeroNext").addEventListener("click", () => {
    if (!state.heroCandidates.length) return;
    state.heroIdx = (state.heroIdx + 1) % state.heroCandidates.length;
    renderActiveHero();
  });

  $("heroPreviewBtn").addEventListener("click", () => {
    const hero = state.heroCandidates[state.heroIdx];
    if (hero) openDrawer(hero);
  });

  $("btnPoetryChat").addEventListener("click", openPoetryDrawer);

  $("btnRefresh").addEventListener("click", async () => {
    $("btnRefresh").disabled = true;
    $("progressBanner").classList.remove("hidden");
    $("progressMessage").textContent = "已启动更新任务，正在双轨采集图文/视频/音源并唤醒 Qwen3.5-4B…";
    $("progressPct").textContent = "2%";
    $("progressFill").style.width = "2%";
    await apiSend("/api/refresh", "POST", {});
    scheduleStatusPoll();
  });

  $("channelTabs").querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.channel = btn.dataset.channel;
      $("channelTabs").querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      if (state.channel === "bookmarks") {
        await loadBookmarks();
      } else {
        renderMagazine();
      }
    });
  });

  $("trackFilter").querySelectorAll(".pill-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.track = btn.dataset.track;
      $("trackFilter").querySelectorAll(".pill-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderMagazine();
    });
  });

  $("feedKeyword").addEventListener("input", (e) => {
    state.keyword = e.target.value;
    renderMagazine();
  });

  // Drawer & Companion Chat
  $("btnCloseDrawer").addEventListener("click", closeDrawer);
  $("readerDrawer").addEventListener("click", (e) => {
    if (e.target === $("readerDrawer")) closeDrawer();
  });
  $("drawerLikeBtn").addEventListener("click", () => state.drawerItem && handleItemAction(state.drawerItem, "like"));
  $("drawerDislikeBtn").addEventListener("click", () => state.drawerItem && handleItemAction(state.drawerItem, "dislike"));
  $("drawerBookmarkBtn").addEventListener("click", () => state.drawerItem && handleItemAction(state.drawerItem, "bookmark"));

  $("quickPrompts").querySelectorAll(".qp-btn").forEach((btn) => {
    btn.addEventListener("click", () => sendCompanionQuestion(btn.dataset.q));
  });

  $("chatForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const q = $("chatInput").value.trim();
    if (!q) return;
    $("chatInput").value = "";
    sendCompanionQuestion(q);
  });

  // Modal controls
  $("btnProfile").addEventListener("click", () => openModal("import"));
  $("btnCloseModal").addEventListener("click", closeModal);
  $("profileModal").addEventListener("click", (e) => {
    if (e.target === $("profileModal")) closeModal();
  });

  $("modalTabs").querySelectorAll(".modal-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchModalTab(btn.dataset.tab));
  });

  $("btnImportBili").addEventListener("click", async () => {
    const btn = $("btnImportBili");
    btn.disabled = true;
    showInlineMsg("importFeedback", "正在全量拉取所有 B站公开收藏夹并唤醒 Qwen3.5-4B 归纳画像（约需 20-40 秒）…");
    try {
      const res = await apiSend("/api/profile/import/bilibili", "POST", {
        uid_or_url: $("biliUidInput").value.trim(),
        raw_text: $("biliTextInput").value.trim(),
      });
      if (res.ok) {
        showInlineMsg(
          "importFeedback",
          `全量导入成功！共读取 ${res.folder_count || 0} 个公开收藏夹、${res.imported_count} 条视频，并已由 Qwen3.5-4B 更新画像。`
        );
        await loadProfileIntoModal();
      } else {
        showInlineMsg("importFeedback", res.error || "导入失败", true);
      }
    } catch (err) {
      showInlineMsg("importFeedback", `请求失败：${err.message}`, true);
    } finally {
      btn.disabled = false;
    }
  });

  $("btnImportQQ").addEventListener("click", async () => {
    const btn = $("btnImportQQ");
    btn.disabled = true;
    showInlineMsg("importFeedback", "正在全量解析 QQ音乐歌单并唤醒 Qwen3.5-4B 提取乐风画像…");
    try {
      const res = await apiSend("/api/profile/import/qqmusic", "POST", {
        playlist_url_or_id: $("qqUrlInput").value.trim(),
        raw_text: $("qqTextInput").value.trim(),
      });
      if (res.ok) {
        showInlineMsg(
          "importFeedback",
          `全量导入成功！已解析「${res.playlist_name}」共 ${res.imported_count} 首曲目并更新音乐偏好。`
        );
        await loadProfileIntoModal();
      } else {
        showInlineMsg("importFeedback", res.error || "导入失败", true);
      }
    } catch (err) {
      showInlineMsg("importFeedback", `请求失败：${err.message}`, true);
    } finally {
      btn.disabled = false;
    }
  });

  $("btnSaveProfile").addEventListener("click", async () => {
    const cur = await apiGet("/api/profile");
    const updated = {
      ...cur,
      summary: $("profSummary").value.trim(),
      topics: splitCsv($("profTopics").value),
      academic_keywords: splitCsv($("profAcademic").value),
      video_keywords: splitCsv($("profVideoKw").value),
      bilibili_fav_ups: splitCsv($("profBiliUps").value),
      music_genres: splitCsv($("profMusicGenres").value),
      music_artists: splitCsv($("profMusicArtists").value),
      blocked_keywords: splitCsv($("profBlocked").value),
    };
    await apiSend("/api/profile", "PUT", updated);
    showInlineMsg("profileFeedback", "兴趣画像已保存！将在下次每日更新生效。");
  });

  $("btnSaveLinks").addEventListener("click", async () => {
    const lines = $("quickLinksEditor").value.split("\n");
    const parsed = [];
    for (const raw of lines) {
      const parts = raw.split("|").map((s) => s.trim());
      if (parts.length >= 3 && parts[2].startsWith("http")) {
        parsed.push({ icon: parts[0] || "🔗", name: parts[1], url: parts[2] });
      } else if (parts.length === 2 && parts[1].startsWith("http")) {
        parsed.push({ icon: "🔗", name: parts[0], url: parts[1] });
      }
    }
    const res = await apiSend("/api/quick-links", "PUT", { quick_links: parsed });
    state.quickLinks = res.quick_links || [];
    renderQuickLinks();
    showInlineMsg("linksFeedback", `已保存 ${state.quickLinks.length} 条快捷书签！`);
  });

  $("btnSaveConfig").addEventListener("click", async () => {
    const cur = await apiGet("/api/config");
    const ratio = Math.max(0.5, Math.min(0.95, Number($("cfgPublicRatio").value) || 0.75));
    cur.ollama.model = $("cfgModel").value.trim() || "qwen3.5:4b";
    cur.network.proxy_url = $("cfgProxy").value.trim();
    cur.network.rsshub_url = $("cfgRsshub").value.trim();
    cur.tts = cur.tts || { enabled: true, rate: "+4%" };
    cur.tts.voice = $("cfgTtsVoice").value;
    cur.server.access_pin = $("cfgAccessPin").value.trim();
    cur.quotas.public_ratio = ratio;
    cur.quotas.personal_ratio = Number((1 - ratio).toFixed(2));
    await apiSend("/api/config", "PUT", cur);
    showInlineMsg("configFeedback", "系统配置已保存！");
  });

  // PIN unlock form (for remote phones when PIN is enabled)
  $("pinForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const pin = $("pinInput").value.trim();
    const resp = await fetch("/api/auth/verify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pin }),
    });
    if (resp.ok) {
      $("pinOverlay").classList.add("hidden");
      window.location.reload();
    } else {
      showInlineMsg("pinError", "口令不正确，请重试。", true);
    }
  });
}

async function bootstrap() {
  const params = new URLSearchParams(window.location.search);
  const printMode = params.get("print_mode") === "1";

  if (!printMode && "serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  if (printMode) {
    document.body.classList.add("print-mode");
    if (params.get("scope") === "hero") {
      document.body.classList.add("print-hero-only");
    }
    const forcedTheme = params.get("theme");
    if (forcedTheme) applyThemeUI(forcedTheme);
    else initTheme();
    state.channel = params.get("channel") || "all";
    state.track = params.get("track") || "all";
    const targetDate = params.get("date") || null;

    await loadDigest(targetDate);

    const d = state.digest;
    if (d) {
      $("npDateStr").textContent = `${d.digest_date} 刊`;
      const stats = d.briefing?.stats || {};
      $("npQuotaStr").textContent = `无痕公共视野 ${stats.public_pct ?? 75}% · 个性探索 ${stats.personal_pct ?? 25}%`;
      const chLabel =
        params.get("scope") === "hero"
          ? "首屏精粹特刊"
          : state.channel === "all"
          ? "全版杂志总览"
          : CHANNEL_NAMES[state.channel] || state.channel;
      $("npEditionLabel").textContent = `版面：${chLabel}`;
      $("npFooterMeta").textContent = `本地 ${d.briefing?.model_name || "qwen3.5:4b"} 编排 · 共 ${stats.total || (d.items || []).length} 条精选`;
    }
    window.__DAILYWEB_READY__ = true;
    return;
  }

  initTheme();
  updateClock();
  setInterval(updateClock, 15000);
  initSearch();
  initVoiceBriefingPlayer();
  initAudioPlayer();
  initEvents();
  await Promise.all([loadQuickLinks(), loadDigest(), checkStatus()]);
}

bootstrap();
