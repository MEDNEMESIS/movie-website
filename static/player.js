/* Fena Tulabe player.
   Plays Bunny Stream's HLS playlist in a custom <video> so phones can enter a
   true fullscreen: iPhones get the native video fullscreen, other phones use
   the Fullscreen API, and in-app browsers that block both fall back to a
   fixed-position view. Bunny's iframe stays as the fallback when no pull zone
   is configured on the server. */
(function () {
  let hlsPromise = null;
  let fauxShell = null;

  const esc = (value) =>
    String(value == null ? "" : value).replace(
      /[&<>"']/g,
      (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch])
    );

  const isAppleTouch = () =>
    /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

  const csrfCookie = () => {
    const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]*)/);
    return match ? decodeURIComponent(match[1]) : "";
  };

  const formatTime = (seconds) => {
    if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
    const two = (n) => String(n).padStart(2, "0");
    const s = Math.floor(seconds % 60);
    const m = Math.floor((seconds / 60) % 60);
    const h = Math.floor(seconds / 3600);
    return h ? `${h}:${two(m)}:${two(s)}` : `${m}:${two(s)}`;
  };

  function loadHls() {
    if (window.Hls) return Promise.resolve(window.Hls);
    if (hlsPromise) return hlsPromise;
    hlsPromise = new Promise((resolve, reject) => {
      const src = window.FENA_HLS_URL;
      if (!src) {
        reject(new Error("hls.js is not configured"));
        return;
      }
      const script = document.createElement("script");
      script.src = src;
      script.async = true;
      script.onload = () => (window.Hls ? resolve(window.Hls) : reject(new Error("hls.js failed")));
      script.onerror = () => reject(new Error("hls.js failed"));
      document.head.appendChild(script);
    });
    return hlsPromise;
  }

  function setFsIcon(shell, active) {
    shell.querySelectorAll('[data-act="fs"]').forEach((btn) => {
      const icon = btn.querySelector("i");
      if (icon) icon.className = active ? "fas fa-compress" : "fas fa-expand";
      btn.setAttribute("aria-label", active ? "Exit full screen" : "Full screen");
      btn.title = active ? "Exit full screen" : "Full screen";
    });
  }

  function lockLandscape() {
    if (screen.orientation && typeof screen.orientation.lock === "function") {
      screen.orientation.lock("landscape").catch(() => {});
    }
  }

  function enterFaux(shell) {
    fauxShell = shell;
    shell.classList.add("is-faux-fullscreen");
    document.body.classList.add("player-fs-open");
    setFsIcon(shell, true);
    document.addEventListener("keydown", fauxKey);
  }

  function exitFaux() {
    if (!fauxShell) return;
    setFsIcon(fauxShell, false);
    fauxShell.classList.remove("is-faux-fullscreen");
    fauxShell = null;
    document.body.classList.remove("player-fs-open");
    document.removeEventListener("keydown", fauxKey);
  }

  function fauxKey(event) {
    if (event.key === "Escape") exitFaux();
  }

  function onFullscreenChange(shell) {
    const active = Boolean(document.fullscreenElement || document.webkitFullscreenElement);
    shell.classList.toggle("is-fullscreen", active);
    setFsIcon(shell, active);
    if (!active && screen.orientation && typeof screen.orientation.unlock === "function") {
      screen.orientation.unlock();
    }
  }

  function toggleFullscreen(shell) {
    if (fauxShell) {
      exitFaux();
      return;
    }
    if (document.fullscreenElement || document.webkitFullscreenElement) {
      const exit = document.exitFullscreen || document.webkitExitFullscreen;
      if (exit) exit.call(document);
      return;
    }
    const video = shell.querySelector("video");
    if (video && isAppleTouch() && typeof video.webkitEnterFullscreen === "function") {
      video.webkitEnterFullscreen();
      return;
    }
    const request = shell.requestFullscreen || shell.webkitRequestFullscreen || shell.mozRequestFullScreen;
    if (!request) {
      enterFaux(shell);
      return;
    }
    let pending;
    try {
      pending = request.call(shell);
    } catch (error) {
      enterFaux(shell);
      return;
    }
    if (pending && typeof pending.then === "function") {
      pending
        .then(() => {
          shell.classList.add("is-fullscreen");
          lockLandscape();
        })
        .catch(() => enterFaux(shell));
    } else {
      shell.classList.add("is-fullscreen");
      lockLandscape();
    }
  }

  function markup(movie) {
    if (movie.hls_url && movie.stream_ready) return customMarkup(movie);
    if (movie.stream_ready && movie.embed_url) return embedMarkup(movie);
    return posterMarkup(movie);
  }

  function posterMarkup(movie) {
    const status =
      movie.stream_status && movie.stream_status !== "Not uploaded"
        ? `${movie.stream_status}${movie.encode_progress ? ` · ${movie.encode_progress}% encoded` : ""}`
        : "This title is waiting for a Bunny Stream upload from Django Admin.";
    return `
      <div class="player-shell">
        <img src="${esc(movie.backdrop)}" alt="">
        <div class="player-overlay">
          <i class="fas fa-play-circle"></i>
          <h2>${esc(movie.title)}</h2>
          <p class="muted">${esc(status)}</p>
        </div>
      </div>`;
  }

  function embedMarkup(movie) {
    return `
      <div class="player-shell fena-embed" data-player>
        <iframe src="${esc(movie.embed_url)}?autoplay=true" loading="lazy" title="${esc(movie.title)}"
          allow="accelerometer;gyroscope;autoplay;encrypted-media;picture-in-picture;fullscreen"
          allowfullscreen webkitallowfullscreen mozallowfullscreen></iframe>
        <button type="button" class="fena-embed-fs" data-act="fs" aria-label="Full screen" title="Full screen"><i class="fas fa-expand"></i></button>
      </div>`;
  }

  function customMarkup(movie) {
    const poster = esc(movie.backdrop || movie.poster || "");
    return `
      <div class="player-shell fena-player" data-player data-hls="${esc(movie.hls_url)}" data-embed="${esc(movie.embed_url || "")}" tabindex="0">
        <video class="fena-video" playsinline webkit-playsinline x5-playsinline preload="metadata" poster="${poster}" title="${esc(movie.title)}"></video>
        <button type="button" class="fena-big-play" data-act="toggle" aria-label="Play"><i class="fas fa-play"></i></button>
        <div class="fena-spinner" hidden aria-hidden="true"><span></span></div>
        <div class="fena-error" hidden>
          <i class="fas fa-film"></i>
          <p>The stream did not start.</p>
          <a class="btn btn-sm" data-embed-link href="${esc(movie.embed_url || "#")}" target="_blank" rel="noopener">Open in Bunny player</a>
        </div>
        <div class="fena-session" hidden>
          <i class="fas fa-clock"></i>
          <p>Your session ended after a period without activity.</p>
          <a class="btn btn-sm" data-session-login href="login.html">Sign in to continue</a>
        </div>
        <div class="fena-controls">
          <div class="fena-seek-wrap">
            <div class="fena-seek"><span class="fena-buffer"></span><span class="fena-played"></span></div>
            <input class="fena-seek-input" type="range" min="0" max="0" step="0.1" value="0" aria-label="Seek">
          </div>
          <div class="fena-row">
            <button type="button" class="fena-btn" data-act="toggle" aria-label="Play"><i class="fas fa-play"></i></button>
            <span class="fena-time">0:00 / 0:00</span>
            <span class="fena-grow"></span>
            <div class="fena-settings-wrap">
              <button type="button" class="fena-btn fena-settings-btn" data-act="settings" aria-label="Settings" aria-haspopup="true" aria-expanded="false" title="Settings"><i class="fas fa-sliders-h"></i></button>
              <div class="fena-menu" role="menu" hidden>
                <div class="fena-menu-section">
                  <span class="fena-menu-title">Playback speed</span>
                  <div class="fena-menu-options">
                    <button type="button" data-speed="0.5">0.5×</button>
                    <button type="button" data-speed="0.75">0.75×</button>
                    <button type="button" data-speed="1" class="is-active">1×</button>
                    <button type="button" data-speed="1.25">1.25×</button>
                    <button type="button" data-speed="1.5">1.5×</button>
                    <button type="button" data-speed="2">2×</button>
                  </div>
                </div>
                <div class="fena-menu-section" data-quality-section hidden>
                  <span class="fena-menu-title">Quality</span>
                  <div class="fena-menu-options fena-quality-options"></div>
                </div>
              </div>
            </div>
            <button type="button" class="fena-btn fena-mute" data-act="mute" aria-label="Mute" title="Mute"><i class="fas fa-volume-up"></i></button>
            <input class="fena-volume" type="range" min="0" max="1" step="0.05" value="1" aria-label="Volume">
            <button type="button" class="fena-btn fena-pip" data-act="pip" aria-label="Picture-in-picture" title="Picture-in-picture" hidden><i class="fas fa-clone"></i></button>
            <button type="button" class="fena-btn" data-act="fs" aria-label="Full screen" title="Full screen"><i class="fas fa-expand"></i></button>
          </div>
        </div>
      </div>`;
  }

  function mount(root) {
    const shell = root.querySelector("[data-player]");
    if (!shell) return;
    document.addEventListener("fullscreenchange", () => onFullscreenChange(shell));
    document.addEventListener("webkitfullscreenchange", () => onFullscreenChange(shell));
    shell.querySelectorAll('[data-act="fs"]').forEach((btn) =>
      btn.addEventListener("click", () => toggleFullscreen(shell))
    );
    if (!shell.classList.contains("fena-player")) return;

    const video = shell.querySelector(".fena-video");
    if (!video) return;
    const hlsSrc = shell.dataset.hls;
    const embed = shell.dataset.embed;
    const playButtons = shell.querySelectorAll('[data-act="toggle"]');
    const seek = shell.querySelector(".fena-seek-input");
    const played = shell.querySelector(".fena-played");
    const buffer = shell.querySelector(".fena-buffer");
    const timeLabel = shell.querySelector(".fena-time");
    const settingsBtn = shell.querySelector(".fena-settings-btn");
    const settingsMenu = shell.querySelector(".fena-menu");
    const speedButtons = shell.querySelectorAll("[data-speed]");
    const qualitySection = shell.querySelector("[data-quality-section]");
    const qualityOptions = shell.querySelector(".fena-quality-options");
    const muteBtn = shell.querySelector(".fena-mute");
    const volume = shell.querySelector(".fena-volume");
    const pipBtn = shell.querySelector(".fena-pip");
    const spinner = shell.querySelector(".fena-spinner");
    const errorBox = shell.querySelector(".fena-error");
    const sessionBox = shell.querySelector(".fena-session");
    const sessionLogin = shell.querySelector("[data-session-login]");
    const embedLink = shell.querySelector("[data-embed-link]");
    let attached = false;
    let hideTimer = null;
    let heartbeat = null;
    let lastTouch = 0;
    let menuOpen = false;

    if (!embed) embedLink.hidden = true;
    shell.classList.add("show-controls");

    const setPlayIcon = (paused) =>
      playButtons.forEach((btn) => {
        const icon = btn.querySelector("i");
        if (icon) icon.className = paused ? "fas fa-play" : "fas fa-pause";
        btn.setAttribute("aria-label", paused ? "Play" : "Pause");
      });

    const showControls = () => {
      if (sessionBox && !sessionBox.hidden) return;
      shell.classList.add("show-controls");
      clearTimeout(hideTimer);
      if (!video.paused && !menuOpen) {
        hideTimer = setTimeout(() => shell.classList.remove("show-controls"), 2600);
      }
    };

    const setMenuOpen = (open) => {
      menuOpen = open;
      settingsMenu.hidden = !open;
      settingsBtn.setAttribute("aria-expanded", String(open));
      shell.classList.toggle("menu-open", open);
      if (open) {
        clearTimeout(hideTimer);
        shell.classList.add("show-controls");
      } else {
        showControls();
      }
    };

    const stopHeartbeat = () => {
      clearInterval(heartbeat);
      heartbeat = null;
    };

    // Tell the server playback stopped so the idle clock starts again right away.
    const stopWatching = () => {
      stopHeartbeat();
      if (!lastTouch) return;
      lastTouch = 0;
      fetch("/api/auth/session/touch/", {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        keepalive: true,
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrfCookie() },
        body: JSON.stringify({ watching: false }),
      }).catch(() => {});
    };

    const expirePlayback = () => {
      stopHeartbeat();
      video.pause();
      const next = location.pathname.split("/").pop() + location.search;
      if (sessionLogin) sessionLogin.href = `login.html?expired=1&next=${encodeURIComponent(next)}`;
      if (sessionBox) sessionBox.hidden = false;
      shell.classList.add("has-session-ended");
      shell.classList.remove("show-controls");
    };

    const touchSession = async () => {
      // Playback can continue while the tab is hidden (audio, picture-in-picture),
      // so only the video's own state decides whether the viewer is watching.
      if (video.paused || video.ended) return;
      if (Date.now() - lastTouch < 60 * 1000) return;
      lastTouch = Date.now();
      try {
        const res = await fetch("/api/auth/session/touch/", {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          headers: { "Content-Type": "application/json", "X-CSRFToken": csrfCookie() },
          body: JSON.stringify({ watching: true }),
        });
        if (res.redirected) {
          expirePlayback();
          return;
        }
        if (res.status === 401) {
          const data = await res.json().catch(() => null);
          if (data && data.expired) expirePlayback();
        }
      } catch (error) {
        // A dropped connection should not stop the video.
      }
    };

    const startHeartbeat = () => {
      stopHeartbeat();
      touchSession();
      heartbeat = setInterval(touchSession, 60 * 1000);
    };

    const showSpinner = (show) => {
      spinner.hidden = !show;
    };

    const showError = () => {
      showSpinner(false);
      shell.classList.add("has-error");
      errorBox.hidden = false;
      if (embed) embedLink.href = embed;
    };

    const attach = () => {
      if (attached) return;
      attached = true;
      if (!hlsSrc) {
        showError();
        return;
      }
      // iPhones and iPads use the native HLS player (hls.js needs Media Source
      // Extensions). Everywhere else hls.js gives us the quality menu.
      if (isAppleTouch() && video.canPlayType("application/vnd.apple.mpegurl")) {
        video.src = hlsSrc;
        return;
      }
      showSpinner(true);
      loadHls()
        .then((Hls) => {
          if (!Hls || !Hls.isSupported()) {
            video.src = hlsSrc;
            return;
          }
          const hls = new Hls({ maxBufferLength: 30, maxMaxBufferLength: 60 });
          video.fenaHls = hls;
          hls.on(Hls.Events.MANIFEST_PARSED, () => {
            showSpinner(false);
            renderQuality(hls);
          });
          hls.on(Hls.Events.LEVELS_UPDATED, () => renderQuality(hls));
          hls.on(Hls.Events.ERROR, (_, data) => {
            if (!data.fatal) return;
            if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
              hls.recoverMediaError();
              return;
            }
            showError();
          });
          hls.loadSource(hlsSrc);
          hls.attachMedia(video);
        })
        .catch(() => {
          video.src = hlsSrc;
        });
    };

    const play = () => {
      attach();
      const result = video.play();
      if (result && typeof result.catch === "function") {
        result.catch(() => {});
      }
    };
    const togglePlay = () => {
      if (video.paused || video.ended) play();
      else video.pause();
    };

    playButtons.forEach((btn) => btn.addEventListener("click", togglePlay));
    // On a phone the first tap on a hidden control bar only reveals it; a tap
    // on the visible bar then pauses or resumes. Mouse clicks keep toggling.
    const touchFirst = window.matchMedia("(hover: none)").matches;
    let controlsWereHidden = false;
    video.addEventListener("pointerdown", () => {
      controlsWereHidden = !shell.classList.contains("show-controls");
    });
    // A double-tap on phones is also a double click, so it lands here as well.
    video.addEventListener("click", () => {
      if (menuOpen) {
        setMenuOpen(false);
        showControls();
        return;
      }
      if (touchFirst && controlsWereHidden && !video.paused) {
        showControls();
        return;
      }
      togglePlay();
      showControls();
    });
    video.addEventListener("dblclick", () => toggleFullscreen(shell));

    video.addEventListener("play", () => {
      shell.classList.add("is-playing");
      setPlayIcon(false);
      showControls();
      startHeartbeat();
    });
    video.addEventListener("pause", () => {
      shell.classList.remove("is-playing");
      setPlayIcon(true);
      clearTimeout(hideTimer);
      showControls();
      stopWatching();
    });
    video.addEventListener("ended", () => {
      stopWatching();
      shell.classList.remove("is-playing");
      setPlayIcon(true);
      showControls();
    });

    document.addEventListener("visibilitychange", () => {
      if (video.paused || video.ended) stopHeartbeat();
      else startHeartbeat();
    });
    video.addEventListener("waiting", () => showSpinner(true));
    video.addEventListener("playing", () => showSpinner(false));
    video.addEventListener("canplay", () => showSpinner(false));
    video.addEventListener("error", showError);

    // iPhone/iPad fullscreen is the native video player, not the DOM.
    video.addEventListener("webkitbeginfullscreen", () => {
      shell.classList.add("is-fullscreen");
      setFsIcon(shell, true);
    });
    video.addEventListener("webkitendfullscreen", () => {
      shell.classList.remove("is-fullscreen");
      setFsIcon(shell, false);
    });

    video.addEventListener("timeupdate", () => {
      const duration = video.duration || 0;
      seek.max = String(duration || 0);
      if (document.activeElement !== seek) seek.value = String(video.currentTime || 0);
      played.style.width = `${duration ? (video.currentTime / duration) * 100 : 0}%`;
      timeLabel.textContent = `${formatTime(video.currentTime)} / ${formatTime(duration)}`;
    });

    video.addEventListener("progress", () => {
      const duration = video.duration || 0;
      if (!duration || !video.buffered.length) return;
      const end = video.buffered.end(video.buffered.length - 1);
      buffer.style.width = `${Math.min(100, (end / duration) * 100)}%`;
    });

    seek.addEventListener("input", () => {
      if (video.duration) video.currentTime = Number(seek.value);
    });

    const updateVolumeIcon = () => {
      const icon = muteBtn.querySelector("i");
      const muted = video.muted || video.volume === 0;
      if (icon) icon.className = `fas ${muted ? "fa-volume-mute" : "fa-volume-up"}`;
      muteBtn.setAttribute("aria-label", muted ? "Unmute" : "Mute");
      if (!muted) volume.value = String(video.volume);
    };
    muteBtn.addEventListener("click", () => {
      video.muted = !video.muted;
      updateVolumeIcon();
    });
    volume.addEventListener("input", () => {
      video.volume = Number(volume.value);
      video.muted = video.volume === 0;
      updateVolumeIcon();
    });
    video.addEventListener("volumechange", updateVolumeIcon);

    const setSpeed = (rate) => {
      video.playbackRate = rate;
      speedButtons.forEach((btn) => {
        btn.classList.toggle("is-active", Number(btn.dataset.speed) === rate);
      });
    };
    speedButtons.forEach((btn) => {
      btn.addEventListener("click", (event) => {
        event.stopPropagation();
        setSpeed(Number(btn.dataset.speed));
        setMenuOpen(false);
      });
    });

    let qualityChoice = -1;
    const qualityLabel = (level) =>
      level.height ? `${level.height}p` : `${Math.round((level.bitrate || 0) / 1000)}k`;
    const renderQuality = (hls) => {
      if (!qualitySection || !qualityOptions) return;
      if (!hls || !Array.isArray(hls.levels) || hls.levels.length < 2) {
        qualitySection.hidden = true;
        return;
      }
      qualitySection.hidden = false;
      qualityOptions.innerHTML =
        `<button type="button" data-level="-1"${qualityChoice === -1 ? ' class="is-active"' : ""}>Auto</button>` +
        hls.levels
          .map(
            (level, index) =>
              `<button type="button" data-level="${index}"${qualityChoice === index ? ' class="is-active"' : ""}>${esc(qualityLabel(level))}</button>`
          )
          .join("");
      qualityOptions.querySelectorAll("[data-level]").forEach((btn) => {
        btn.addEventListener("click", (event) => {
          event.stopPropagation();
          qualityChoice = Number(btn.dataset.level);
          hls.currentLevel = qualityChoice;
          qualityOptions.querySelectorAll("[data-level]").forEach((option) => {
            option.classList.toggle("is-active", option === btn);
          });
          setMenuOpen(false);
        });
      });
    };

    settingsBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      setMenuOpen(!menuOpen);
    });
    settingsMenu.addEventListener("click", (event) => event.stopPropagation());
    document.addEventListener("click", (event) => {
      if (menuOpen && !shell.contains(event.target)) setMenuOpen(false);
    });

    if (document.pictureInPictureEnabled && typeof video.requestPictureInPicture === "function") {
      pipBtn.hidden = false;
      pipBtn.addEventListener("click", () => {
        if (document.pictureInPictureElement) {
          document.exitPictureInPicture().catch(() => {});
        } else {
          video.requestPictureInPicture().catch(() => {});
        }
      });
    }

    shell.addEventListener("keydown", (event) => {
      const key = event.key;
      if (key === "Escape" && menuOpen) {
        event.preventDefault();
        setMenuOpen(false);
        settingsBtn.focus();
        return;
      }
      if (event.target !== shell) return;
      if (key === " " || key === "k") {
        event.preventDefault();
        togglePlay();
      } else if (key === "ArrowRight") {
        event.preventDefault();
        video.currentTime = Math.min(video.duration || 0, video.currentTime + 5);
      } else if (key === "ArrowLeft") {
        event.preventDefault();
        video.currentTime = Math.max(0, video.currentTime - 5);
      } else if (key === "m") {
        video.muted = !video.muted;
        updateVolumeIcon();
      } else if (key === "f") {
        toggleFullscreen(shell);
      } else {
        return;
      }
      showControls();
    });

    ["pointermove", "pointerdown", "touchstart"].forEach((name) =>
      shell.addEventListener(name, showControls, { passive: true })
    );
    // With a mouse, leaving the video while it plays puts the controls away.
    shell.addEventListener("pointerleave", () => {
      if (!menuOpen && !video.paused && !video.ended) shell.classList.remove("show-controls");
    });
    // Drop focus after a pointer click so the control bar cannot stay pinned open.
    shell.addEventListener("pointerup", (event) => {
      const control = event.target.closest("button, input");
      if (control) control.blur();
    });
  }

  window.FenaPlayer = { markup, mount };
})();
