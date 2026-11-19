/* Direct browser-to-Bunny TUS uploads for the Movie admin.
 * Django only creates the video record and signs the upload; the file goes
 * from this browser straight to Bunny, resumable and with live progress.
 */
(function () {
    "use strict";

    var TUS_ENDPOINT = "https://video.bunnycdn.com/tusupload";
    var CHUNK_SIZE = 64 * 1024 * 1024;
    var POLL_INTERVAL = 10000;
    var READY = 4, ERROR = 5, UPLOAD_FAILED = 6;
    var ACTIVE_STATUSES = [0, 1, 2, 3];

    function formatBytes(bytes) {
        if (bytes >= 1024 * 1024 * 1024) return (bytes / 1073741824).toFixed(2) + " GB";
        if (bytes >= 1024 * 1024) return (bytes / 1048576).toFixed(1) + " MB";
        if (bytes >= 1024) return (bytes / 1024).toFixed(0) + " KB";
        return bytes + " B";
    }

    function formatDuration(seconds) {
        seconds = Math.max(0, Math.round(seconds));
        if (seconds >= 3600) return Math.floor(seconds / 3600) + "h " + Math.floor((seconds % 3600) / 60) + "m";
        if (seconds >= 60) return Math.floor(seconds / 60) + "m " + (seconds % 60) + "s";
        return seconds + "s";
    }

    function csrfToken() {
        var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
        return match ? decodeURIComponent(match[1]) : "";
    }

    function request(method, url, data) {
        var options = {
            method: method,
            headers: {"X-Requested-With": "XMLHttpRequest"},
            credentials: "same-origin"
        };
        if (method === "POST") {
            options.headers["X-CSRFToken"] = csrfToken();
            options.body = new URLSearchParams(data);
        }
        return fetch(url, options).then(function (response) {
            return response.json().catch(function () { return {}; }).then(function (json) {
                if (!response.ok) throw new Error(json.error || response.status + " " + response.statusText);
                return json;
            });
        });
    }

    function startTusUpload(file, creds, displayTitle, hooks) {
        var upload = new window.tus.Upload(file, {
            endpoint: TUS_ENDPOINT,
            retryDelays: [0, 3000, 5000, 10000, 20000, 60000, 60000],
            chunkSize: CHUNK_SIZE,
            storeFingerprintForResuming: false,
            headers: {
                AuthorizationSignature: creds.signature,
                AuthorizationExpire: String(creds.expirationTime),
                LibraryId: String(creds.libraryId),
                VideoId: creds.videoId
            },
            metadata: {
                filetype: file.type || "video/mp4",
                title: displayTitle || file.name
            },
            onError: hooks.onError,
            onProgress: hooks.onProgress,
            onSuccess: function () { hooks.onSuccess(creds.videoId); }
        });
        upload.start();
        return upload;
    }

    function makeTracker(onStats) {
        var lastBytes = 0;
        var lastTime = Date.now();
        var speed = 0;
        return function (uploaded, total) {
            var now = Date.now();
            var elapsed = (now - lastTime) / 1000;
            if (elapsed >= 1) {
                var instant = (uploaded - lastBytes) / elapsed;
                speed = speed ? speed * 0.6 + instant * 0.4 : instant;
                lastBytes = uploaded;
                lastTime = now;
            }
            var percent = total ? (uploaded / total) * 100 : 0;
            var eta = speed > 0 ? (total - uploaded) / speed : null;
            onStats(percent, uploaded, total, speed, eta);
        };
    }

    function init(config) {
        var pollTimers = {};

        function stopPolling(key) {
            clearTimeout(pollTimers[key]);
            delete pollTimers[key];
        }

        function pollStatus(type, pk, onUpdate) {
            var key = type + ":" + pk;
            if (pollTimers[key]) return;
            var tick = function () {
                request("GET", config.statusUrl + "?type=" + encodeURIComponent(type) + "&pk=" + encodeURIComponent(pk)).then(function (data) {
                    onUpdate(data);
                    if (ACTIVE_STATUSES.indexOf(data.stream_status) === -1) {
                        stopPolling(key);
                        return;
                    }
                    pollTimers[key] = setTimeout(tick, POLL_INTERVAL);
                }).catch(function () {
                    pollTimers[key] = setTimeout(tick, POLL_INTERVAL * 2);
                });
            };
            pollTimers[key] = setTimeout(tick, 3000);
        }

        function setMsg(el, text, kind) {
            el.textContent = text;
            el.className = "bunny-msg" + (kind ? " bunny-" + kind : "");
        }

        function movieWidget() {
            var idInput = document.getElementById("id_bunny_video_id");
            if (!idInput) return;
            var row = idInput.closest(".form-row") || idInput.parentElement;
            if (!row || row.querySelector(".bunny-widget")) return;

            var widget = document.createElement("div");
            widget.className = "bunny-widget";
            widget.innerHTML =
                '<div class="bunny-controls">' +
                '<input type="file" class="bunny-file" accept="video/*,.mkv,.avi,.mov,.m4v,.webm,.wmv,.flv,.ts">' +
                '<button type="button" class="bunny-btn bunny-btn-primary">Upload to Bunny Stream</button>' +
                '<button type="button" class="bunny-btn bunny-stop" hidden>Stop upload</button>' +
                "</div>" +
                '<div class="bunny-progress" hidden>' +
                '<div class="bunny-progress-track"><div class="bunny-progress-fill"></div></div>' +
                '<div class="bunny-progress-label"></div>' +
                "</div>" +
                '<div class="bunny-msg" role="status"></div>';
            row.appendChild(widget);

            var fileInput = widget.querySelector(".bunny-file");
            var uploadBtn = widget.querySelector(".bunny-btn-primary");
            var stopBtn = widget.querySelector(".bunny-stop");
            var progressBox = widget.querySelector(".bunny-progress");
            var progressBar = widget.querySelector(".bunny-progress-fill");
            var progressLabel = widget.querySelector(".bunny-progress-label");
            var msg = widget.querySelector(".bunny-msg");
            var currentUpload = null;

            fileInput.addEventListener("change", function () {
                var file = fileInput.files[0];
                if (file) setMsg(msg, "Selected " + file.name + " (" + formatBytes(file.size) + ").");
            });

            uploadBtn.addEventListener("click", function () {
                var file = fileInput.files[0];
                if (!file) {
                    fileInput.click();
                    return;
                }
                if (currentUpload) return;

                var title = (document.getElementById("id_title") || {}).value || "";
                title = title.trim() || file.name;
                uploadBtn.disabled = true;
                setMsg(msg, "Creating video on Bunny Stream…");

                request("POST", config.createUrl, {title: title}).then(function (creds) {
                    progressBox.hidden = false;
                    progressBar.style.width = "0%";
                    progressLabel.textContent = "Starting upload…";
                    var tracker = makeTracker(function (percent, uploaded, total, speed, eta) {
                        progressBar.style.width = percent.toFixed(1) + "%";
                        progressLabel.textContent =
                            "Uploading " + percent.toFixed(1) + "% — " +
                            formatBytes(uploaded) + " of " + formatBytes(total) +
                            (speed > 0 ? " — " + formatBytes(speed) + "/s" : "") +
                            (eta !== null ? " — " + formatDuration(eta) + " left" : "");
                    });
                    currentUpload = startTusUpload(file, creds, title, {
                        onProgress: tracker,
                        onError: function (err) {
                            currentUpload = null;
                            uploadBtn.disabled = false;
                            stopBtn.hidden = true;
                            progressBox.hidden = true;
                            setMsg(msg, "Upload failed: " + err.message + " Select the same file and click upload to retry.", "error");
                        },
                        onSuccess: function (videoId) {
                            currentUpload = null;
                            stopBtn.hidden = true;
                            progressBox.hidden = true;
                            uploadBtn.disabled = false;
                            fileInput.value = "";
                            idInput.value = videoId;
                            if (config.moviePk) {
                                setMsg(msg, "Upload complete — telling Django…");
                                request("POST", config.attachUrl, {
                                    type: "movie",
                                    pk: String(config.moviePk),
                                    video_id: videoId
                                }).then(function (data) {
                                    setMsg(msg, "Upload complete. Bunny is processing: " + data.status_label +
                                        " (" + data.encode_progress + "% encoded). This page refreshes when the video is ready.");
                                    pollStatus("movie", config.moviePk, function (status) {
                                        if (status.stream_status === READY) {
                                            setMsg(msg, "Video ready — reloading…");
                                            setTimeout(function () { window.location.reload(); }, 1200);
                                        } else {
                                            setMsg(msg, "Bunny: " + status.status_label + " — " + status.encode_progress + "% encoded.");
                                        }
                                    });
                                }).catch(function (err) {
                                    setMsg(msg, "Uploaded to Bunny, but saving failed: " + err.message, "error");
                                });
                            } else {
                                setMsg(msg, "Upload complete. Click Save to link this video to the movie.", "ok");
                            }
                        }
                    });
                    stopBtn.hidden = false;
                    setMsg(msg, "Uploading directly from your browser to Bunny Stream. You can keep this tab open.");
                }).catch(function (err) {
                    uploadBtn.disabled = false;
                    setMsg(msg, err.message, "error");
                });
            });

            stopBtn.addEventListener("click", function () {
                if (currentUpload) {
                    currentUpload.abort();
                    currentUpload = null;
                    uploadBtn.disabled = false;
                    stopBtn.hidden = true;
                    progressBox.hidden = true;
                    setMsg(msg, "Upload stopped. Select the same file and click upload to start it again.", "error");
                }
            });

            if (config.hasVideo && ACTIVE_STATUSES.indexOf(config.initialStatus) !== -1 && config.initialStatus !== 0) {
                pollStatus("movie", config.moviePk, function (status) {
                    if (status.stream_status === READY) {
                        setMsg(msg, "Video ready — reloading…");
                        setTimeout(function () { window.location.reload(); }, 1200);
                    } else {
                        setMsg(msg, "Bunny: " + status.status_label + " — " + status.encode_progress + "% encoded.");
                    }
                });
            }
        }

        function episodeRows() {
            var group = document.getElementById("episode_set-group");
            if (!group) return;

            function initRow(row) {
                if (!row || row.tagName !== "TR" || row.id.indexOf("-empty") !== -1) return;
                if (row.dataset.bunnyInit) return;
                var idInput = row.querySelector('input[name$="-bunny_video_id"]');
                if (!idInput) return;
                row.dataset.bunnyInit = "1";

                var cell = idInput.closest("td") || idInput.parentElement;
                var btn = document.createElement("button");
                btn.type = "button";
                btn.className = "bunny-btn bunny-episode-btn";
                btn.textContent = "Upload video";
                var fileInput = document.createElement("input");
                fileInput.type = "file";
                fileInput.className = "bunny-file";
                fileInput.accept = "video/*,.mkv,.avi,.mov,.m4v,.webm,.wmv,.flv,.ts";
                fileInput.style.display = "none";
                var status = document.createElement("div");
                status.className = "bunny-msg";
                status.style.display = "none";
                cell.appendChild(btn);
                cell.appendChild(fileInput);
                cell.appendChild(status);

                var currentUpload = null;

                function episodeTitle() {
                    var series = (document.getElementById("id_title") || {}).value || "";
                    var season = (row.querySelector('input[name$="-season"]') || {}).value || "1";
                    var number = (row.querySelector('input[name$="-number"]') || {}).value || "1";
                    var episode = (row.querySelector('input[name$="-title"]') || {}).value || "";
                    var label = series.trim() + " S" + String(season).padStart(2, "0") + "E" + String(number).padStart(2, "0");
                    return episode.trim() ? label + " — " + episode.trim() : label;
                }

                function attach(pk, videoId) {
                    return request("POST", config.attachUrl, {type: "episode", pk: pk, video_id: videoId}).then(function (data) {
                        btn.textContent = "Uploaded";
                        btn.disabled = false;
                        status.style.display = "";
                        setMsg(status, data.status_label + " " + data.encode_progress + "%");
                        pollStatus("episode", pk, function (data2) {
                            if (data2.stream_status === READY) {
                                btn.textContent = "Ready";
                                setMsg(status, "Ready — reload to see the player.", "ok");
                            } else {
                                setMsg(status, data2.status_label + " " + data2.encode_progress + "%");
                            }
                        });
                    });
                }

                btn.addEventListener("click", function () {
                    if (currentUpload) {
                        currentUpload.abort();
                        currentUpload = null;
                        btn.textContent = "Upload video";
                        status.style.display = "none";
                        return;
                    }
                    fileInput.click();
                });

                fileInput.addEventListener("change", function () {
                    var file = fileInput.files[0];
                    if (!file) return;
                    var title = episodeTitle();
                    btn.textContent = "Creating…";
                    btn.disabled = true;
                    status.style.display = "";
                    setMsg(status, "Creating video on Bunny Stream…");

                    request("POST", config.createUrl, {title: title}).then(function (creds) {
                        btn.textContent = "0%";
                        var tracker = makeTracker(function (percent) {
                            btn.textContent = percent < 100 ? percent.toFixed(0) + "%" : "Finishing…";
                        });
                        currentUpload = startTusUpload(file, creds, title, {
                            onProgress: tracker,
                            onError: function (err) {
                                currentUpload = null;
                                btn.disabled = false;
                                btn.textContent = "Upload video";
                                setMsg(status, "Upload failed: " + err.message, "error");
                            },
                            onSuccess: function (videoId) {
                                currentUpload = null;
                                btn.disabled = false;
                                idInput.value = videoId;
                                fileInput.value = "";
                                var pkInput = row.querySelector('input[name$="-id"]');
                                var pk = pkInput && pkInput.value;
                                if (pk) {
                                    attach(pk, videoId).catch(function (err) {
                                        btn.textContent = "Upload video";
                                        setMsg(status, "Uploaded to Bunny, but saving failed: " + err.message, "error");
                                    });
                                } else {
                                    btn.textContent = "Uploaded — save form";
                                    setMsg(status, "Uploaded to Bunny. Click Save to link this episode.", "ok");
                                }
                            }
                        });
                    }).catch(function (err) {
                        btn.disabled = false;
                        btn.textContent = "Upload video";
                        setMsg(status, err.message, "error");
                    });
                });
            }

            var rows = group.querySelectorAll("tr.form-row");
            Array.prototype.forEach.call(rows, initRow);

            new MutationObserver(function () {
                var fresh = group.querySelectorAll("tr.form-row");
                Array.prototype.forEach.call(fresh, initRow);
            }).observe(group, {childList: true, subtree: true});
        }

        movieWidget();
        episodeRows();
    }

    document.addEventListener("DOMContentLoaded", function () {
        var configEl = document.getElementById("bunny-upload-config");
        if (!configEl || !window.tus) return;
        var config;
        try {
            config = JSON.parse(configEl.textContent);
        } catch (err) {
            return;
        }
        if (config.createUrl) init(config);
    });
})();
