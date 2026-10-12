(function () {
    const script = document.currentScript;
    const TRANSCRIBE_URL = script.dataset.transcribeUrl;
    const SUMMARIZE_URL = script.dataset.summarizeUrl;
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

    const $ = (id) => document.getElementById(id);
    const fileInput = $('vt-file');
    const drop = $('vt-drop');
    const runBtn = $('vt-run');
    const forceBtn = $('vt-force');
    const headingInput = $('vt-heading');

    let selectedFile = null;
    let previewUrl = null;
    let lastTranscript = null;
    let totalSeconds = 0;
    let tickTimer = null;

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
        if (s < 60) return s.toFixed(1) + ' s';
        const m = Math.floor(s / 60);
        return m + ' m ' + Math.round(s - m * 60) + ' s';
    }

    // ---- Pipeline step display ----
    function step(name) {
        return document.querySelector('.vt-steps li[data-step="' + name + '"]');
    }

    function setStep(name, state, info) {
        const li = step(name);
        li.classList.remove('is-active', 'is-done', 'is-warn', 'is-error', 'is-skipped');
        if (state) li.classList.add('is-' + state);
        li.querySelector('.vt-step-info').textContent = info || '';
    }

    function startTicker(name, prefix) {
        stopTicker();
        const started = performance.now();
        tickTimer = setInterval(() => {
            const s = (performance.now() - started) / 1000;
            step(name).querySelector('.vt-step-info').textContent = (prefix || '') + formatSeconds(s);
        }, 250);
    }

    function stopTicker() {
        if (tickTimer) clearInterval(tickTimer);
        tickTimer = null;
    }

    function resetPipeline() {
        stopTicker();
        ['upload', 'transcribe', 'speech', 'summarize'].forEach((n) => setStep(n, null, ''));
        $('vt-error').hidden = true;
        $('vt-speech-warning').hidden = true;
        $('vt-retry-box').hidden = true;
        $('vt-results').hidden = true;
        $('vt-summary-card').hidden = true;
        totalSeconds = 0;
        lastTranscript = null;
    }

    function showError(stepName, message) {
        stopTicker();
        setStep(stepName, 'error', 'failed');
        $('vt-error').textContent = message;
        $('vt-error').hidden = false;
        setBusy(false);
    }

    function setBusy(busy) {
        runBtn.disabled = busy || !selectedFile;
        runBtn.textContent = busy ? 'Working…' : 'Analyse clip';
        forceBtn.disabled = busy;
        fileInput.disabled = busy;
    }

    // ---- File selection ----
    function selectFile(file) {
        if (!file) return;
        if (file.size > MAX_BYTES) {
            resetPipeline();
            $('vt-error').textContent = 'That file is ' + formatBytes(file.size) + ', over the ' + formatBytes(MAX_BYTES) + ' limit.';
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
        if (!headingInput.value) {
            headingInput.value = file.name.replace(/\.[^.]+$/, '');
        }
        resetPipeline();
        setBusy(false);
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
        selectedFile = null;
        fileInput.value = '';
        $('vt-preview').removeAttribute('src');
        $('vt-file-info').hidden = true;
        drop.hidden = false;
        resetPipeline();
        setBusy(false);
    });

    // ---- Requests ----
    function parseJsonResponse(status, text) {
        try {
            return JSON.parse(text);
        } catch (e) {
            // Usually the login page after the session expired.
            return { error: 'Unexpected response from the server (HTTP ' + status + '). Are you still logged in?' };
        }
    }

    function transcribe(file) {
        return new Promise((resolve, reject) => {
            const xhr = new XMLHttpRequest();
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
                startTicker('transcribe', 'running · ');
            };
            xhr.onload = () => {
                const data = parseJsonResponse(xhr.status, xhr.responseText);
                if (xhr.status >= 200 && xhr.status < 300 && !data.error) resolve(data);
                else reject(new Error(data.error || 'HTTP ' + xhr.status));
            };
            xhr.onerror = () => reject(new Error('Network error while uploading.'));

            const form = new FormData();
            form.append('video', file);
            xhr.send(form);
        });
    }

    async function summarize(heading, transcript) {
        const res = await fetch(SUMMARIZE_URL, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
            body: JSON.stringify({ heading: heading, transcript: transcript }),
        });
        const data = parseJsonResponse(res.status, await res.text());
        if (!res.ok || data.error) throw new Error(data.error || 'HTTP ' + res.status);
        return data;
    }

    // ---- Rendering ----
    function renderTranscript(data) {
        $('vt-results').hidden = false;
        $('vt-stat-duration').textContent = formatSeconds(data.duration_s);
        $('vt-stat-chars').textContent = data.chars.toLocaleString() + ' chars';

        const cps = $('vt-stat-cps');
        cps.textContent = data.chars_per_second == null ? '–' : data.chars_per_second + ' /s';
        cps.classList.toggle('is-ok', data.enough_speech);
        cps.classList.toggle('is-warn', !data.enough_speech);

        const box = $('vt-transcript');
        box.textContent = data.transcript || 'Whisper produced no usable text for this clip.';
        box.classList.toggle('is-empty', !data.transcript);
        $('vt-stat-time').textContent = formatSeconds(totalSeconds);
    }

    function renderSummary(data) {
        const names = CATEGORY_NAMES[data.category] || [data.category, ''];
        const cat = $('vt-category');
        cat.innerHTML = '';
        cat.appendChild(document.createTextNode(names[0]));
        const small = document.createElement('small');
        small.className = 'vt-sinhala';
        small.textContent = names[1];
        cat.appendChild(small);

        const QUALITY = {
            good: ['Transcript: good', ''],
            partial: ['Transcript: partial', ''],
            poor: ['Transcript: poor', 'The transcript was mostly unreadable; the summary leans on the headline. Treat it with caution.'],
        };
        const q = QUALITY[data.transcript_quality] || [data.transcript_quality, ''];
        const qBadge = $('vt-quality');
        qBadge.className = 'vt-quality is-' + data.transcript_quality;
        qBadge.textContent = q[0];
        $('vt-quality-note').textContent = q[1];
        $('vt-quality-note').hidden = !q[1];

        $('vt-summary').textContent = data.summary;
        $('vt-summary-card').hidden = false;
        $('vt-stat-time').textContent = formatSeconds(totalSeconds);
    }

    async function runSummary() {
        setBusy(true);
        $('vt-speech-warning').hidden = true;
        $('vt-error').hidden = true;
        $('vt-retry-box').hidden = true;
        setStep('summarize', 'active', '');
        startTicker('summarize', 'running · ');
        try {
            const data = await summarize(headingInput.value.trim(), lastTranscript || '');
            stopTicker();
            totalSeconds += data.seconds;
            setStep('summarize', 'done', formatSeconds(data.seconds));
            renderSummary(data);
        } catch (err) {
            showError('summarize', err.message);
            $('vt-retry-box').hidden = false;
            return;
        }
        setBusy(false);
    }

    runBtn.addEventListener('click', async () => {
        if (!selectedFile) return;
        resetPipeline();
        setBusy(true);
        setStep('upload', 'active', '0%');

        let data;
        try {
            data = await transcribe(selectedFile);
        } catch (err) {
            const failedStep = step('upload').classList.contains('is-done') ? 'transcribe' : 'upload';
            showError(failedStep, err.message);
            return;
        }
        stopTicker();
        totalSeconds += data.seconds;
        lastTranscript = data.transcript;
        setStep('transcribe', 'done', formatSeconds(data.seconds));
        renderTranscript(data);

        if (data.enough_speech) {
            setStep('speech', 'done', data.chars_per_second + ' chars/s');
            await runSummary();
        } else {
            setStep('speech', 'warn', data.chars_per_second + ' chars/s');
            setStep('summarize', 'skipped', 'skipped');
            $('vt-speech-warning-text').textContent =
                'Only ' + data.chars + ' characters in ' + formatSeconds(data.duration_s) +
                ' (' + data.chars_per_second + '/s, minimum ' + data.min_chars_per_second + '/s).';
            $('vt-speech-warning').hidden = false;
            setBusy(false);
        }
    });

    forceBtn.addEventListener('click', runSummary);
    $('vt-retry').addEventListener('click', runSummary);

    $('vt-copy').addEventListener('click', async () => {
        const btn = $('vt-copy');
        try {
            await navigator.clipboard.writeText(lastTranscript || '');
            btn.textContent = 'Copied';
        } catch (e) {
            btn.textContent = 'Copy failed';
        }
        setTimeout(() => { btn.textContent = 'Copy'; }, 1500);
    });
})();
