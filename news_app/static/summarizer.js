(function () {
    const script = document.currentScript;
    const TRANSCRIBE_URL = script.dataset.transcribeUrl;
    const SUMMARIZE_URL = script.dataset.summarizeUrl;
    const CANCEL_URL = script.dataset.cancelUrl;
    const MAX_BYTES = Number(script.dataset.maxBytes) * 1024 * 1024;

    const CATEGORY_NAMES = {
        governmental_activities: ['Government', 'රජයේ කටයුතු'],
        business: ['Business', 'ව්‍යාපාර'],
        technology: ['Technology', 'තාක්ෂණය'],
        sport: ['Sport', 'ක්‍රීඩා'],
        entertainment: ['Entertainment', 'විනෝදාස්වාදය'],
        international: ['International', 'ජාත්‍යන්තර'],
        public_safety_incidents: ['Public safety', 'අනතුරු හා ආපදා'],
        local: ['Local', 'දේශීය'],
        health: ['Health', 'සෞඛ්‍යය'],
        religion: ['Religion', 'ආගම'],
        weather: ['Weather', 'කාලගුණය'],
        education: ['Education', 'අධ්‍යාපනය'],
        security: ['Security & courts', 'ආරක්ෂාව හා අධිකරණ'],
        transport: ['Transport', 'ප්‍රවාහනය'],
    };

    const QUALITY = {
        good: ['Clear audio', ''],
        partial: ['Partly clear audio', 'Some of the audio was hard to make out, so a few details may be missing.'],
        poor: ['Unclear audio', 'Most of the audio could not be made out. The summary leans on the headline, so check the original video.'],
    };

    const $ = (id) => document.getElementById(id);
    const fileInput = $('vt-file');
    const drop = $('vt-drop');
    const runBtn = $('vt-run');
    const runLabel = $('vt-run-label');
    const forceBtn = $('vt-force');
    const retryBtn = $('vt-retry');
    const headingInput = $('vt-heading');
    const urlInput = $('vt-url');
    const tabs = { link: $('tab-link'), file: $('tab-file') };
    const panels = { link: $('panel-link'), file: $('panel-file') };

    let mode = 'link';
    let busy = false;
    let selectedFile = null;
    let autoHeading = null;  // last headline filled in for the user, safe to overwrite
    let previewUrl = null;
    let lastTranscript = null;
    let lastSummary = '';
    let lastLanguage = 'si';  // language of lastTranscript, reused by "try again"
    let totalSeconds = 0;
    let tickTimer = null;

    // Stop button state. runSeq changes whenever a run is stopped or a new
    // one starts; results from an older run are dropped instead of rendered.
    let runSeq = 0;
    let jobId = null;            // server-side id of the running transcription
    let transcribing = false;    // true while the server is downloading/transcribing
    let activeXhr = null;
    let activeAbort = null;

    class StoppedError extends Error {}

    function newJobId() {
        if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
        return 'j' + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
    }

    // (Dateline and theme button live in site.js, shared by every page.)

    // ---- Helpers ----
    function csrfToken() {
        const input = document.querySelector('input[name=csrfmiddlewaretoken]');
        return input ? input.value : '';
    }

    function formatBytes(n) {
        if (n < 1024 * 1024) return (n / 1024).toFixed(0) + ' KB';
        return (n / (1024 * 1024)).toFixed(1) + ' MB';
    }

    function formatSeconds(s) {
        if (s == null) return '–';
        if (s < 60) return s.toFixed(s < 10 ? 1 : 0) + ' s';
        const m = Math.floor(s / 60);
        return m + ' min ' + Math.round(s - m * 60) + ' s';
    }

    function linkUrl() {
        return urlInput.value.trim();
    }

    function hasInput() {
        return mode === 'file' ? !!selectedFile : !!linkUrl();
    }

    function selectedLanguage() {
        const checked = document.querySelector('input[name=vt-language]:checked');
        return checked ? checked.value : 'si';
    }

    function setAutoHeading(text) {
        if (!text) return;
        if (!headingInput.value || headingInput.value === autoHeading) {
            headingInput.value = text;
            autoHeading = text;
        }
    }

    // ---- Tabs ----
    function setMode(next, focus) {
        if (busy || next === mode) return;
        mode = next;
        Object.keys(tabs).forEach((key) => {
            const on = key === mode;
            tabs[key].setAttribute('aria-selected', on ? 'true' : 'false');
            tabs[key].tabIndex = on ? 0 : -1;
            panels[key].hidden = !on;
        });
        if (focus) tabs[mode].focus();
        resetPipeline();
        updateRunButton();
    }

    tabs.link.addEventListener('click', () => setMode('link'));
    tabs.file.addEventListener('click', () => setMode('file'));
    document.querySelector('.tabs').addEventListener('keydown', (e) => {
        if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
            e.preventDefault();
            setMode(mode === 'link' ? 'file' : 'link', true);
        }
    });

    // ---- Pipeline step display ----
    function step(name) {
        return document.querySelector('.steps li[data-step="' + name + '"]');
    }

    function setStep(name, state, info) {
        const li = step(name);
        li.classList.remove('is-active', 'is-done', 'is-warn', 'is-error', 'is-skipped', 'is-stopped');
        if (state) li.classList.add('is-' + state);
        li.querySelector('.step-info').textContent = info || '';
    }

    function startTicker(name) {
        stopTicker();
        const started = performance.now();
        tickTimer = setInterval(() => {
            const s = (performance.now() - started) / 1000;
            step(name).querySelector('.step-info').textContent = formatSeconds(s);
        }, 500);
    }

    function stopTicker() {
        if (tickTimer) clearInterval(tickTimer);
        tickTimer = null;
    }

    function resetPipeline() {
        stopTicker();
        ['upload', 'transcribe', 'speech', 'summarize'].forEach((n) => setStep(n, null, ''));
        $('vt-progress').hidden = true;
        $('vt-stopped').hidden = true;
        $('vt-error').hidden = true;
        $('vt-speech-warning').hidden = true;
        $('vt-retry-box').hidden = true;
        $('vt-results').hidden = true;
        $('vt-summary-card').hidden = true;
        totalSeconds = 0;
        lastTranscript = null;
        lastSummary = '';
    }

    function showError(stepName, message) {
        stopTicker();
        setStep(stepName, 'error', 'failed');
        $('vt-error').textContent = message;
        $('vt-error').hidden = false;
        setBusy(false);
        progressLabel('Could not finish');
    }

    function progressLabel(text) {
        $('vt-progress-label').textContent = text;
    }

    function updateRunButton() {
        runBtn.disabled = busy || !hasInput();
    }

    function setBusy(next) {
        busy = next;
        updateRunButton();
        runBtn.classList.toggle('is-busy', busy);
        runLabel.textContent = busy ? 'Working on it…' : 'Summarise video';
        $('vt-stop').hidden = !busy;
        if (busy) progressLabel('Working on your video');
        $('vt-stop').disabled = false;
        forceBtn.disabled = busy;
        retryBtn.disabled = busy;
        fileInput.disabled = busy;
        urlInput.disabled = busy;
        headingInput.disabled = busy;
        tabs.link.disabled = busy;
        tabs.file.disabled = busy;
        $('vt-clear').disabled = busy;
        document.querySelectorAll('input[name=vt-language]').forEach((input) => {
            if (busy) {
                input.dataset.wasDisabled = input.disabled ? '1' : '';
                input.disabled = true;
            } else if (input.dataset.wasDisabled !== undefined) {
                input.disabled = input.dataset.wasDisabled === '1';
            }
        });
    }

    // Lets the browser pick the right font and shaping for the output text.
    function setOutputLanguage(language) {
        ['vt-transcript', 'vt-summary', 'vt-heading', 'vt-result-heading']
            .forEach((id) => $(id).setAttribute('lang', language));
    }

    // ---- File selection ----
    function selectFile(file) {
        if (!file || busy) return;
        resetPipeline();
        if (file.size > MAX_BYTES) {
            $('vt-error').textContent = 'That file is ' + formatBytes(file.size) +
                '. The limit is ' + formatBytes(MAX_BYTES) + '. Try trimming the clip.';
            $('vt-error').hidden = false;
            return;
        }
        selectedFile = file;
        if (previewUrl) URL.revokeObjectURL(previewUrl);
        previewUrl = URL.createObjectURL(file);
        $('vt-preview').src = previewUrl;
        $('vt-file-name').textContent = file.name;
        $('vt-file-size').textContent = formatBytes(file.size);
        drop.hidden = true;
        $('vt-file-info').hidden = false;
        setAutoHeading(file.name.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' '));
        updateRunButton();
    }

    function clearFile() {
        selectedFile = null;
        fileInput.value = '';
        $('vt-preview').removeAttribute('src');
        $('vt-file-info').hidden = true;
        drop.hidden = false;
    }

    fileInput.addEventListener('change', () => selectFile(fileInput.files[0]));

    ['dragenter', 'dragover'].forEach((ev) => drop.addEventListener(ev, (e) => {
        e.preventDefault();
        drop.classList.add('is-dragover');
    }));
    ['dragleave', 'drop'].forEach((ev) => drop.addEventListener(ev, (e) => {
        e.preventDefault();
        drop.classList.remove('is-dragover');
    }));
    drop.addEventListener('drop', (e) => selectFile(e.dataTransfer.files[0]));

    $('vt-clear').addEventListener('click', () => {
        clearFile();
        resetPipeline();
        updateRunButton();
    });

    urlInput.addEventListener('input', updateRunButton);
    urlInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !runBtn.disabled) runBtn.click();
    });

    // ---- Requests ----
    function parseJsonResponse(status, text) {
        try {
            return JSON.parse(text);
        } catch (e) {
            if (status === 413) return { error: 'That file is too large for the server.' };
            return { error: 'Something went wrong on our side (HTTP ' + status + '). Please try again.' };
        }
    }

    function transcribeFile(file, language) {
        return new Promise((resolve, reject) => {
            const xhr = new XMLHttpRequest();
            activeXhr = xhr;
            xhr.open('POST', TRANSCRIBE_URL);
            xhr.setRequestHeader('X-CSRFToken', csrfToken());

            xhr.upload.onprogress = (e) => {
                if (e.lengthComputable) {
                    setStep('upload', 'active', Math.round((e.loaded / e.total) * 100) + '%');
                }
            };
            xhr.upload.onload = () => {
                setStep('upload', 'done', formatBytes(file.size));
                setStep('transcribe', 'active', '');
                startTicker('transcribe');
            };
            xhr.onload = () => {
                activeXhr = null;
                const data = parseJsonResponse(xhr.status, xhr.responseText);
                if (data.cancelled) reject(new StoppedError());
                else if (xhr.status >= 200 && xhr.status < 300 && !data.error) resolve(data);
                else reject(new Error(data.error || 'HTTP ' + xhr.status));
            };
            xhr.onerror = () => {
                activeXhr = null;
                reject(new Error('The upload was interrupted. Check your connection and try again.'));
            };
            xhr.onabort = () => {
                activeXhr = null;
                reject(new StoppedError());
            };

            const form = new FormData();
            form.append('video', file);
            form.append('language', language);
            form.append('job_id', jobId);
            xhr.send(form);
        });
    }

    async function postForm(url, body, json) {
        const headers = { 'X-CSRFToken': csrfToken() };
        if (json) headers['Content-Type'] = 'application/json';
        const controller = new AbortController();
        activeAbort = controller;
        let res, text;
        try {
            res = await fetch(url, {
                method: 'POST', headers: headers, body: body,
                credentials: 'same-origin', signal: controller.signal,
            });
            text = await res.text();
        } catch (e) {
            if (e.name === 'AbortError') throw new StoppedError();
            throw new Error('Could not reach the server. Check your connection and try again.');
        } finally {
            if (activeAbort === controller) activeAbort = null;
        }
        const data = parseJsonResponse(res.status, text);
        if (data.cancelled) throw new StoppedError();
        if (!res.ok || data.error) throw new Error(data.error || 'HTTP ' + res.status);
        return data;
    }

    function transcribeLink(url, language) {
        const form = new FormData();
        form.append('url', url);
        form.append('language', language);
        form.append('job_id', jobId);
        return postForm(TRANSCRIBE_URL, form, false);
    }

    function summarize(heading, transcript, language) {
        return postForm(SUMMARIZE_URL,
            JSON.stringify({ heading: heading, transcript: transcript, language: language }), true);
    }

    // ---- Rendering ----
    function showResults() {
        const section = $('vt-results');
        const wasHidden = section.hidden;
        section.hidden = false;
        if (wasHidden) section.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    function renderTranscript(data) {
        $('vt-stat-duration').textContent = formatSeconds(data.duration_s);
        $('vt-stat-chars').textContent = data.chars.toLocaleString() + ' characters';

        const cps = $('vt-stat-cps');
        cps.textContent = data.chars_per_second == null ? '–' : data.chars_per_second + ' chars/s';
        cps.classList.toggle('is-ok', data.enough_speech);
        cps.classList.toggle('is-warn', !data.enough_speech);

        const box = $('vt-transcript');
        box.textContent = data.transcript || 'No clear speech was found in this video.';
        box.classList.toggle('is-empty', !data.transcript);
        $('vt-stat-time').textContent = formatSeconds(totalSeconds);

        const source = $('vt-source');
        if (data.source_url) {
            source.href = data.source_url;
            source.hidden = false;
        } else {
            source.hidden = true;
        }
    }

    function renderSummary(data) {
        const names = CATEGORY_NAMES[data.category] || [data.category, ''];
        const cat = $('vt-category');
        cat.textContent = names[0];
        if (names[1]) {
            const si = document.createElement('span');
            si.className = 'si';
            si.lang = 'si';
            si.textContent = names[1];
            cat.appendChild(si);
        }

        const q = QUALITY[data.transcript_quality] || [data.transcript_quality, ''];
        const qBadge = $('vt-quality');
        qBadge.className = 'quality is-' + data.transcript_quality;
        qBadge.textContent = q[0];
        $('vt-quality-note').textContent = q[1];
        $('vt-quality-note').hidden = !q[1];

        $('vt-result-heading').textContent = headingInput.value.trim();
        lastSummary = data.summary || '';
        $('vt-summary').textContent = lastSummary;
        $('vt-summary-card').hidden = false;
        $('vt-stat-time').textContent = formatSeconds(totalSeconds);
    }

    async function runSummary() {
        const seq = ++runSeq;
        setBusy(true);
        $('vt-stopped').hidden = true;
        $('vt-speech-warning').hidden = true;
        $('vt-error').hidden = true;
        $('vt-retry-box').hidden = true;
        setStep('summarize', 'active', '');
        startTicker('summarize');
        try {
            const data = await summarize(headingInput.value.trim(), lastTranscript || '', lastLanguage);
            if (seq !== runSeq) return;
            stopTicker();
            totalSeconds += data.seconds;
            setStep('summarize', 'done', formatSeconds(data.seconds));
            renderSummary(data);
            progressLabel('Done');
            showResults();
        } catch (err) {
            if (err instanceof StoppedError || seq !== runSeq) return;
            showError('summarize', err.message);
            $('vt-retry-box').hidden = false;
            return;
        }
        setBusy(false);
    }

    runBtn.addEventListener('click', async () => {
        if (busy || !hasInput()) return;
        const url = mode === 'link' ? linkUrl() : '';
        const language = selectedLanguage();
        resetPipeline();
        const seq = ++runSeq;
        jobId = newJobId();
        transcribing = true;
        setBusy(true);
        setOutputLanguage(language);
        $('vt-progress').hidden = false;
        $('vt-step-upload-name').textContent = url ? 'Fetching the video' : 'Uploading';

        let data;
        if (url) {
            // One request downloads and transcribes, so the two steps can only
            // be told apart once it returns.
            setStep('upload', 'active', '');
            setStep('transcribe', 'active', '');
            startTicker('upload');
            try {
                data = await transcribeLink(url, language);
            } catch (err) {
                if (err instanceof StoppedError || seq !== runSeq) return;
                transcribing = false;
                setStep('transcribe', null, '');
                showError('upload', err.message);
                return;
            }
            if (seq !== runSeq) return;
            stopTicker();
            setStep('upload', 'done', formatSeconds(data.download_seconds));
            setStep('transcribe', 'done', formatSeconds(data.seconds - data.download_seconds));
            setAutoHeading(data.title);
        } else {
            setStep('upload', 'active', '0%');
            try {
                data = await transcribeFile(selectedFile, language);
            } catch (err) {
                if (err instanceof StoppedError || seq !== runSeq) return;
                transcribing = false;
                const failedStep = step('upload').classList.contains('is-done') ? 'transcribe' : 'upload';
                showError(failedStep, err.message);
                return;
            }
            if (seq !== runSeq) return;
            stopTicker();
            setStep('transcribe', 'done', formatSeconds(data.seconds));
        }
        transcribing = false;
        totalSeconds += data.seconds;
        lastTranscript = data.transcript;
        lastLanguage = language;
        renderTranscript(data);

        if (data.enough_speech) {
            setStep('speech', 'done', 'OK');
            await runSummary();
        } else {
            setStep('speech', 'warn', 'little speech');
            setStep('summarize', 'skipped', 'paused');
            $('vt-speech-warning-text').textContent =
                'Only ' + data.chars + ' characters of speech in ' + formatSeconds(data.duration_s) + '.';
            $('vt-speech-warning').hidden = false;
            showResults();
            setBusy(false);
            progressLabel('Paused');
        }
    });

    // ---- Stop ----
    function cancelOnServer(beacon) {
        if (!transcribing || !jobId) return;
        const form = new FormData();
        form.append('job_id', jobId);
        form.append('csrfmiddlewaretoken', csrfToken());
        if (beacon && navigator.sendBeacon) {
            navigator.sendBeacon(CANCEL_URL, form);
            return;
        }
        fetch(CANCEL_URL, {
            method: 'POST', body: form, credentials: 'same-origin', keepalive: true,
            headers: { 'X-CSRFToken': csrfToken() },
        }).catch(() => { /* the server-side job still ends on its own */ });
    }

    function stop() {
        if (!busy) return;
        runSeq++;  // drop whatever the aborted requests still return
        cancelOnServer(false);
        transcribing = false;
        if (activeXhr) activeXhr.abort();
        if (activeAbort) activeAbort.abort();
        stopTicker();
        document.querySelectorAll('.steps li.is-active').forEach((li) => {
            li.classList.remove('is-active');
            li.classList.add('is-stopped');
            li.querySelector('.step-info').textContent = 'stopped';
        });
        $('vt-error').hidden = true;
        $('vt-stopped').hidden = false;
        progressLabel('Stopped');
        // Stopped during the summary: the transcript is kept, so it can resume.
        $('vt-retry-box').hidden = !lastTranscript;
        setBusy(false);
        runBtn.focus({ preventScroll: true });
    }

    $('vt-stop').addEventListener('click', stop);
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && busy) stop();
    });
    // Closing or leaving the page mid-run frees the server for the next person.
    window.addEventListener('pagehide', () => {
        if (busy) cancelOnServer(true);
    });

    forceBtn.addEventListener('click', runSummary);
    retryBtn.addEventListener('click', runSummary);

    $('vt-again').addEventListener('click', () => {
        resetPipeline();
        clearFile();
        urlInput.value = '';
        headingInput.value = '';
        autoHeading = null;
        updateRunButton();
        $('tool').scrollIntoView({ behavior: 'smooth', block: 'start' });
        (mode === 'link' ? urlInput : tabs.file).focus({ preventScroll: true });
    });

    async function copyText(btn, text, label) {
        try {
            await navigator.clipboard.writeText(text || '');
            btn.textContent = 'Copied';
        } catch (e) {
            btn.textContent = 'Could not copy';
        }
        setTimeout(() => { btn.textContent = label; }, 1500);
    }

    $('vt-copy').addEventListener('click', (e) => copyText(e.currentTarget, lastTranscript, 'Copy transcript'));
    $('vt-copy-summary').addEventListener('click', (e) => copyText(e.currentTarget, lastSummary, 'Copy summary'));

    // A shared link like /?url=https://youtu.be/... prefills the box.
    try {
        const shared = new URLSearchParams(window.location.search).get('url');
        if (shared && /^https?:\/\//i.test(shared)) {
            urlInput.value = shared;
            updateRunButton();
        }
    } catch (e) { /* ignore */ }
})();
