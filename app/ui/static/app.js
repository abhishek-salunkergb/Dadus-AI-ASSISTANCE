/**
 * ============================================================================
 * DADUS — Holographic AI Master Controller (app.js)
 * ----------------------------------------------------------------------------
 * Connects Three.js WebGL Hologram, Web Speech Recognition, Audio FFT,
 * and Backend REST & WebSocket APIs (/api/chat, /ws/voice-state, /api/confirm, etc.)
 * ============================================================================
 */

document.addEventListener('DOMContentLoaded', () => {

  // ==========================================================================
  // 1. DOM References
  // ==========================================================================
  const navItems = document.querySelectorAll('.nav-btn, .nav-item');
  const panelViews = document.querySelectorAll('.panel-view');
  const navHome = document.getElementById('navHome');
  const currentViewTitle = document.getElementById('currentViewTitle');
  const currentViewSubtitle = document.getElementById('currentViewSubtitle');

  const heroMicBtn = document.getElementById('heroMicBtn');
  const commandForm = document.getElementById('commandForm');
  const commandInput = document.getElementById('commandInput');
  const ttsAudioPlayer = document.getElementById('ttsAudioPlayer');

  const handsFreeBtn = document.getElementById('handsFreeBtn');
  const handsFreeLabel = document.getElementById('handsFreeLabel');
  const ttsToggleBtn = document.getElementById('ttsToggleBtn');
  const ttsToggleLabel = document.getElementById('ttsToggleLabel');
  const ttsIcon = document.getElementById('ttsIcon');
  const interruptBtn = document.getElementById('interruptBtn');

  const stateDot = document.getElementById('stateDot');
  const stateLabel = document.getElementById('stateLabel');
  const statePing = document.getElementById('statePing');
  const greetingText = document.getElementById('greetingText');
  const dynamicTranscript = document.getElementById('dynamicTranscript');
  const audioWaveVisualizer = document.getElementById('audioWaveVisualizer');
  const optionsContainer = document.getElementById('optionsContainer');
  const hologramStage = document.getElementById('hologramStage');

  const dialogueStream = document.getElementById('dialogueStream');
  const clearChatBtn = document.getElementById('clearChatBtn');

  const scheduleItemsList = document.getElementById('scheduleItemsList');
  const pendingTasksList = document.getElementById('pendingTasksList');
  const activeRemindersList = document.getElementById('activeRemindersList');
  const createTaskForm = document.getElementById('createTaskForm');
  const newTaskTitle = document.getElementById('newTaskTitle');
  const refreshTasksBtn = document.getElementById('refreshTasksBtn');

  const memoryStoreForm = document.getElementById('memoryStoreForm');
  const memoryKeyInput = document.getElementById('memoryKey');
  const memoryValueInput = document.getElementById('memoryValue');
  const memoryCategorySelect = document.getElementById('memoryCategory');
  const memoryCardsList = document.getElementById('memoryCardsList');
  const searchMemoryInput = document.getElementById('searchMemoryInput');
  const refreshMemoryBtn = document.getElementById('refreshMemoryBtn');

  const auditLogsBody = document.getElementById('auditLogsBody');
  const refreshLogsBtn = document.getElementById('refreshLogsBtn');

  const toolsGrid = document.getElementById('toolsGrid');
  const toolStatsBadge = document.getElementById('toolStatsBadge');

  const confirmModal = document.getElementById('confirmModal');
  const confirmPrompt = document.getElementById('confirmPrompt');
  const modalApproveBtn = document.getElementById('modalApproveBtn');
  const modalRejectBtn = document.getElementById('modalRejectBtn');

  // ==========================================================================
  // 2. Application State
  // ==========================================================================
  let audioEnabled = true;
  let handsFreeEnabled = true;
  let activeConfirmationId = null;
  const sessionId = 'session_' + Math.random().toString(36).substring(2, 9);
  let memoryCache = [];

  // Authenticated Device & Owner Session Management
  let dadusDeviceId = localStorage.getItem('dadus_device_id') || null;
  let dadusDeviceToken = localStorage.getItem('dadus_device_token') || null;
  let dadusDeviceRole = localStorage.getItem('dadus_device_role') || null;
  let wsInstance = null;

  function setAuthCredentials(deviceId, token, role) {
    dadusDeviceId = deviceId || null;
    dadusDeviceToken = token || null;
    dadusDeviceRole = role || 'companion';
    if (dadusDeviceId) localStorage.setItem('dadus_device_id', dadusDeviceId);
    else localStorage.removeItem('dadus_device_id');
    if (dadusDeviceToken) localStorage.setItem('dadus_device_token', dadusDeviceToken);
    else localStorage.removeItem('dadus_device_token');
    if (dadusDeviceRole) localStorage.setItem('dadus_device_role', dadusDeviceRole);
    else localStorage.removeItem('dadus_device_role');
    updateAuthBadgeUI();
  }

  function clearAuthCredentials() {
    setAuthCredentials(null, null, null);
    if (wsInstance) {
      try { wsInstance.close(); } catch (e) {}
      wsInstance = null;
    }
  }

  function updateAuthBadgeUI() {
    const badge = document.getElementById('currentDeviceBadge');
    const signOutBtn = document.getElementById('btnSignOutDevice');
    const meta = document.getElementById('currentDeviceMeta');
    const genBtn = document.getElementById('btnGeneratePairingCode');
    if (dadusDeviceToken) {
      if (badge) {
        badge.textContent = (dadusDeviceRole === 'owner') ? 'OWNER AUTHENTICATED' : 'DEVICE PAIRED';
        badge.style.background = 'rgba(16, 185, 129, 0.2)';
        badge.style.color = '#10b981';
      }
      if (signOutBtn) signOutBtn.style.display = 'inline-block';
      if (genBtn) genBtn.style.display = (dadusDeviceRole === 'owner') ? 'inline-block' : 'none';
      if (meta) {
        meta.textContent = `ID: ${dadusDeviceId || 'host_owner'} • Role: ${dadusDeviceRole || 'companion'} • Token Active`;
      }
    } else {
      if (badge) {
        badge.textContent = 'AUTH REQUIRED';
        badge.style.background = 'rgba(245, 158, 11, 0.2)';
        badge.style.color = '#fbbf24';
      }
      if (signOutBtn) signOutBtn.style.display = 'none';
      if (genBtn) genBtn.style.display = 'none';
      if (meta) meta.textContent = 'Not paired yet. Enter a Pairing Code or Owner Hub Secret to connect.';
    }
  }

  function showAuthModal(reasonText = '') {
    const modal = document.getElementById('authModal');
    const errEl = document.getElementById('authModalError');
    if (errEl) {
      if (reasonText) {
        errEl.textContent = reasonText;
        errEl.style.display = 'block';
      } else {
        errEl.style.display = 'none';
      }
    }
    if (modal) modal.classList.add('active');
  }

  function hideAuthModal() {
    const modal = document.getElementById('authModal');
    if (modal) modal.classList.remove('active');
  }

  async function apiFetch(url, options = {}) {
    const opts = { ...options };
    const headers = { ...(opts.headers || {}) };
    if (dadusDeviceToken) headers['Authorization'] = `Bearer ${dadusDeviceToken}`;
    if (dadusDeviceId) headers['X-Device-ID'] = dadusDeviceId;
    opts.headers = headers;

    const res = await fetch(url, opts);
    if (res.status === 401 && url !== '/api/devices/auto-enroll' && url !== '/api/devices/pair') {
      clearAuthCredentials();
      showAuthModal('Session credentials expired, revoked, or missing. Please authenticate.');
    }
    return res;
  }

  async function submitPairingSecret(secretValue) {
    const clean = (secretValue || '').trim();
    if (!clean) throw new Error('Please enter a Pairing Code or Owner Hub Secret.');

    const isMobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
    const isAndroid = /Android/i.test(navigator.userAgent);
    const platformName = isAndroid ? 'Android Companion' : (isMobile ? 'Mobile Companion' : 'Web Workstation');
    const devType = isAndroid ? 'android_mobile' : 'web_client';
    const looksLikePairingCode = clean.length <= 16 && /^[A-Za-z0-9_-]+$/.test(clean);

    // Always exchange a pairing code or Owner Hub Secret for a rotatable, revocable device token
    // so permanent owner hub secrets are never persisted in browser localStorage.
    const res = await fetch('/api/devices/auto-enroll', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        device_name: `${platformName} (${navigator.platform || 'Device'})`,
        device_type: devType,
        pairing_code: looksLikePairingCode ? clean.toUpperCase() : null,
        owner_token: looksLikePairingCode ? null : clean,
        role: looksLikePairingCode ? 'companion' : 'owner',
        capabilities: isMobile
          ? ['audio_playback', 'microphone', 'local_app_execution', 'hardware_media_keys', 'system_notifications']
          : (looksLikePairingCode
            ? ['audio_playback', 'system_notifications']
            : ['audio_playback', 'microphone', 'screen_capture', 'local_app_execution', 'hardware_media_keys', 'system_notifications'])
      })
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `Authentication failed (HTTP ${res.status})`);
    }
    setAuthCredentials(data.device_id, data.auth_token, data.role || 'companion');
    hideAuthModal();
    initWebSocket();
    initializeAuthenticatedViews();
    return data;
  }

  async function verifyOrReconnectStoredDevice() {
    updateAuthBadgeUI();
    if (!dadusDeviceToken) return false;

    try {
      const isMobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
      const isAndroid = /Android/i.test(navigator.userAgent);
      const platformName = isAndroid ? 'Android Companion' : (isMobile ? 'Mobile Companion' : 'Web Workstation');
      const devType = isAndroid ? 'android_mobile' : 'web_client';

      // Verify Owner Hub Secret or stored device token
      if (!dadusDeviceId || dadusDeviceId === 'host_owner') {
        const vRes = await fetch('/api/devices/verify', {
          headers: { 'Authorization': `Bearer ${dadusDeviceToken}` }
        });
        if (vRes.ok) {
          const vData = await vRes.json();
          setAuthCredentials(vData.device?.device_id || 'host_owner', dadusDeviceToken, vData.role || 'owner');
          return true;
        }
        clearAuthCredentials();
        return false;
      }

      const res = await fetch('/api/devices/auto-enroll', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          device_name: `${platformName} (${navigator.platform || 'Device'})`,
          device_type: devType,
          existing_device_id: dadusDeviceId,
          existing_token: dadusDeviceToken,
          capabilities: isMobile
            ? ['audio_playback', 'microphone', 'local_app_execution', 'hardware_media_keys', 'system_notifications']
            : ['audio_playback', 'system_notifications']
        })
      });

      if (res.ok) {
        const enrollment = await res.json();
        setAuthCredentials(enrollment.device_id, enrollment.auth_token, enrollment.role || 'companion');
        return true;
      } else if (res.status === 401 || res.status === 403) {
        clearAuthCredentials();
        return false;
      }
    } catch (e) {
      console.debug('[DADUS] Device verification notice:', e);
    }
    return false;
  }

  // Set Dynamic Contextual Greeting
  function updateGreeting() {
    if (!greetingText) return;
    const hour = new Date().getHours();
    let timeGreeting = "Good evening";
    if (hour >= 5 && hour < 12) timeGreeting = "Good morning";
    else if (hour >= 12 && hour < 17) timeGreeting = "Good afternoon";
    greetingText.textContent = `${timeGreeting}, Boss.`;
  }
  updateGreeting();

  // ==========================================================================
  // 3. Initialize 3D Voxel Hologram Engine
  // ==========================================================================
  let dadusOrb = null;
  if (window.DadusHolographicOrb && document.getElementById('dadusOrbCanvas')) {
    dadusOrb = new DadusHolographicOrb('dadusOrbCanvas');
  }

  function setSystemState(state, customText = null) {
    if (dadusOrb) {
      dadusOrb.setState(state);
    }

    if (stateLabel && stateDot) {
      stateLabel.textContent = state.toUpperCase();

      if (state === 'listening') {
        stateDot.style.background = '#00f0ff';
        stateDot.style.boxShadow = '0 0 10px #00f0ff';
        heroMicBtn.className = 'console-mic-btn listening';
        if (audioWaveVisualizer) audioWaveVisualizer.classList.add('active');
        if (interruptBtn) interruptBtn.style.display = 'none';
      } else if (state === 'thinking') {
        stateDot.style.background = '#a855f7';
        stateDot.style.boxShadow = '0 0 10px #a855f7';
        heroMicBtn.className = 'console-mic-btn thinking';
        if (audioWaveVisualizer) audioWaveVisualizer.classList.add('active');
        if (interruptBtn) interruptBtn.style.display = 'none';
      } else if (state === 'executing') {
        stateDot.style.background = '#0077ff';
        stateDot.style.boxShadow = '0 0 10px #0077ff';
        heroMicBtn.className = 'console-mic-btn thinking';
        if (audioWaveVisualizer) audioWaveVisualizer.classList.add('active');
        if (interruptBtn) interruptBtn.style.display = 'none';
      } else if (state === 'speaking') {
        stateDot.style.background = '#ec4899';
        stateDot.style.boxShadow = '0 0 10px #ec4899';
        heroMicBtn.className = 'console-mic-btn speaking';
        if (audioWaveVisualizer) audioWaveVisualizer.classList.add('active');
        if (interruptBtn) interruptBtn.style.display = 'inline-flex';
      } else if (state === 'error') {
        stateDot.style.background = '#f43f5e';
        stateDot.style.boxShadow = '0 0 10px #f43f5e';
        heroMicBtn.className = 'console-mic-btn';
        if (audioWaveVisualizer) audioWaveVisualizer.classList.remove('active');
        if (interruptBtn) interruptBtn.style.display = 'none';
      } else if (state === 'success') {
        stateDot.style.background = '#10b981';
        stateDot.style.boxShadow = '0 0 10px #10b981';
        heroMicBtn.className = 'console-mic-btn';
        if (audioWaveVisualizer) audioWaveVisualizer.classList.remove('active');
        if (interruptBtn) interruptBtn.style.display = 'none';
      } else {
        // Idle
        stateDot.style.background = '#00f0ff';
        stateDot.style.boxShadow = '0 0 8px #00f0ff';
        heroMicBtn.className = 'console-mic-btn';
        if (audioWaveVisualizer) audioWaveVisualizer.classList.remove('active');
        if (interruptBtn) interruptBtn.style.display = 'none';
      }
    }

    if (customText && dynamicTranscript) {
      dynamicTranscript.innerHTML = customText;
    }
  }

  // ==========================================================================
  // 4. WebSocket Live Voice-State Synchronization
  // ==========================================================================
  async function initWebSocket() {
    if (!dadusDeviceToken) {
      if (statePing) statePing.textContent = 'AUTH REQUIRED';
      return;
    }
    if (wsInstance && (wsInstance.readyState === WebSocket.OPEN || wsInstance.readyState === WebSocket.CONNECTING)) {
      return;
    }

    try {
      // Acquire short-lived single-use WS ticket over authenticated HTTP POST
      const ticketRes = await apiFetch('/api/ws-ticket', { method: 'POST' });
      if (!ticketRes.ok) {
        if (statePing) statePing.textContent = 'UNAUTHORIZED';
        return;
      }
      const ticketData = await ticketRes.json();
      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const params = new URLSearchParams({ ticket: ticketData.ticket });
      if (ticketData.device_id || dadusDeviceId) params.set('device_id', ticketData.device_id || dadusDeviceId);
      const wsUrl = `${protocol}//${window.location.host}/ws/voice-state?${params.toString()}`;

      const ws = new WebSocket(wsUrl);
      wsInstance = ws;

      ws.onopen = () => {
        if (statePing) statePing.textContent = 'NEURAL LINK ACTIVE';
      };

      ws.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data);
          if (data.type === 'state') {
            setSystemState(data.state, data.text || null);
          }
        } catch (e) {}
      };

      ws.onclose = (ev) => {
        if (wsInstance === ws) wsInstance = null;
        if (ev && ev.code === 1008) {
          if (statePing) statePing.textContent = 'UNAUTHORIZED';
          clearAuthCredentials();
          return;
        }
        if (statePing) statePing.textContent = 'STANDBY';
        if (dadusDeviceToken) setTimeout(initWebSocket, 3000);
      };

      ws.onerror = () => {
        if (ws) ws.close();
      };
    } catch (err) {
      console.warn('[DADUS] WebSocket not available, relying on REST polling.');
    }
  }

  // ==========================================================================
  // 5. Dual Siri Chime Synthesis
  // ==========================================================================
  function playSiriChime(type = 'wake') {
    try {
      const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      const now = audioCtx.currentTime;

      if (type === 'wake') {
        // Rising dual bell chime (880Hz -> 1320Hz)
        const osc1 = audioCtx.createOscillator();
        const osc2 = audioCtx.createOscillator();
        const gain = audioCtx.createGain();

        osc1.type = 'sine';
        osc1.frequency.setValueAtTime(880, now);
        osc1.frequency.exponentialRampToValueAtTime(1320, now + 0.14);

        osc2.type = 'triangle';
        osc2.frequency.setValueAtTime(1760, now);

        gain.gain.setValueAtTime(0.08, now);
        gain.gain.exponentialRampToValueAtTime(0.001, now + 0.28);

        osc1.connect(gain);
        osc2.connect(gain);
        gain.connect(audioCtx.destination);

        osc1.start(now);
        osc2.start(now);
        osc1.stop(now + 0.3);
        osc2.stop(now + 0.3);
      } else {
        // Soft fallback chime (660Hz -> 440Hz)
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = 'sine';
        osc.frequency.setValueAtTime(660, now);
        osc.frequency.exponentialRampToValueAtTime(440, now + 0.16);

        gain.gain.setValueAtTime(0.06, now);
        gain.gain.exponentialRampToValueAtTime(0.001, now + 0.22);

        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start(now);
        osc.stop(now + 0.24);
      }
    } catch (e) {}
  }

  // ==========================================================================
  // 6. Web Speech Recognition Architecture (Hands-Free "Hey Dadus")
  // ==========================================================================
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  let recognition = null;
  let isListening = false;
  let isRecognitionRunning = false;
  let restartTimeout = null;

  if (SpeechRecognition) {
    recognition = new SpeechRecognition();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = 'en-US';

    recognition.onstart = () => {
      isRecognitionRunning = true;
    };

    recognition.onresult = (event) => {
      let interim = '';
      let finalTranscript = '';

      for (let i = event.resultIndex; i < event.results.length; i++) {
        const text = event.results[i][0].transcript;
        if (event.results[i].isFinal) {
          finalTranscript += text;
        } else {
          interim += text;
        }
      }

      const activeText = (finalTranscript || interim).trim();
      const lower = activeText.toLowerCase();

      // Wake-words
      const wakeWords = ['hey dadus', 'ok dadus', 'hi dadus', 'dadus'];
      const matched = wakeWords.find(w => lower.includes(w));

      if (matched && !isListening) {
        isListening = true;
        playSiriChime('wake');
        setSystemState('listening', `I am listening, Boss... <em>"${activeText}"</em>`);
      } else if (isListening) {
        setSystemState('listening', `Listening: <em>"${activeText}"</em>`);
      }

      if (finalTranscript && isListening) {
        let command = finalTranscript.trim();
        for (const wp of wakeWords) {
          if (command.toLowerCase().startsWith(wp)) {
            command = command.substring(wp.length).replace(/^[,\s]+/, '');
            break;
          }
        }

        if (command) {
          dispatchUserCommand(command);
        }
        isListening = false;
      }
    };

    recognition.onerror = (e) => {
      if (e.error !== 'no-speech') {
        console.warn('[Speech Recognition] Notice:', e.error);
      }
    };

    recognition.onend = () => {
      isRecognitionRunning = false;
      if (handsFreeEnabled) {
        clearTimeout(restartTimeout);
        restartTimeout = setTimeout(() => {
          try {
            if (!isRecognitionRunning && handsFreeEnabled) {
              recognition.start();
            }
          } catch (e) {}
        }, 300);
      }
    };

    try {
      recognition.start();
    } catch (e) {}
  }

  function startManualSpeech() {
    isListening = true;
    playSiriChime('wake');
    setSystemState('listening', 'Listening for your command...');

    if (recognition && !isRecognitionRunning) {
      try {
        recognition.start();
      } catch (e) {}
    } else if (!SpeechRecognition) {
      // Backend Push-to-Talk fallback
      triggerBackendListen();
    }
  }

  async function triggerBackendListen() {
    setSystemState('listening', 'Microphone active. Speak now...');
    try {
      const res = await apiFetch('/api/voice/listen', { method: 'POST' });
      if (!res.ok) {
        setSystemState('error', `Authentication required (HTTP ${res.status}).`);
        return;
      }
      const data = await res.json();
      if (data.success && data.transcription) {
        dispatchUserCommand(data.transcription);
      } else {
        setSystemState('idle', 'Boss, I could not detect any speech.');
      }
    } catch (e) {
      setSystemState('idle', 'Voice input standby.');
    }
  }

  // Hero Mic Button Click
  if (heroMicBtn) {
    heroMicBtn.addEventListener('click', () => {
      startManualSpeech();
    });
  }

  // Tap 3D Stage to Speak
  if (hologramStage) {
    hologramStage.addEventListener('click', (e) => {
      if (!dadusOrb || !dadusOrb.isDragging) {
        startManualSpeech();
      }
    });
  }

  // Interrupt Speech Button
  if (interruptBtn) {
    interruptBtn.addEventListener('click', () => {
      if (ttsAudioPlayer) {
        ttsAudioPlayer.pause();
        ttsAudioPlayer.currentTime = 0;
      }
      setSystemState('idle', 'Speech interrupted, Boss.');
      interruptBtn.style.display = 'none';
    });
  }

  // ==========================================================================
  // 7. Command Execution & API Gateway (/api/chat)
  // ==========================================================================
  async function dispatchUserCommand(command) {
    if (!command || !command.trim()) return;

    command = command.trim();
    appendDialogue('user', command);
    setSystemState('thinking', `Processing request: <em>"${command}"</em>`);

    // Clear previous disambiguation options
    if (optionsContainer) {
      optionsContainer.innerHTML = '';
      optionsContainer.style.display = 'none';
    }

    try {
      const response = await apiFetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message: command,
          session_id: sessionId,
          speak_response: audioEnabled,
          device_id: dadusDeviceId || 'host_owner'
        })
      });

      if (!response.ok) {
        throw new Error(`Server returned HTTP ${response.status}`);
      }

      const data = await response.json();

      // Check if Confirmation is required for sensitive operation
      if (data.needs_confirmation) {
        activeConfirmationId = data.confirmation_id;
        showConfirmationModal(data.text);
        setSystemState('idle', data.text);
        appendDialogue('assistant', data.text, data.tool_called);
        return;
      }

      // Check if Clarification / Disambiguation Options returned
      if (data.needs_clarification && data.options && data.options.length > 0) {
        renderClarificationOptions(data.options);
      }

      // Handle assistant response (reflect error/failure states accurately)
      appendDialogue('assistant', data.text, data.tool_called, data.tool_result);
      const isFailure = data.status === 'ERROR' || data.execution_status === 'FAILED' || data.execution_status === 'UNSUPPORTED';
      setSystemState(isFailure ? 'error' : 'speaking', data.text);

      // Automatically launch web link in user browser tab (e.g. YouTube, Spotify, Web apps)
      if (data.tool_result && data.tool_result.data) {
        const resData = data.tool_result.data;
        const targetUrl = resData.url || (resData.mode === 'browser_fallback' ? resData.target : null);
        if (targetUrl && (targetUrl.startsWith('http://') || targetUrl.startsWith('https://'))) {
          try {
            window.open(targetUrl, '_blank');
          } catch (e) {
            console.warn('[DADUS] Window open blocked by browser popup manager:', e);
          }
        }
      }

      // Play synthesized audio through authenticated fetch (browser <audio src> omits Bearer header)
      if (data.audio_url && audioEnabled && ttsAudioPlayer) {
        (async () => {
          try {
            const audioRes = await apiFetch(data.audio_url);
            if (!audioRes.ok) return;
            const blob = await audioRes.blob();
            if (ttsAudioPlayer._blobUrl) URL.revokeObjectURL(ttsAudioPlayer._blobUrl);
            const objUrl = URL.createObjectURL(blob);
            ttsAudioPlayer._blobUrl = objUrl;
            ttsAudioPlayer.src = objUrl;
            ttsAudioPlayer.play().catch(() => {});
            if (dadusOrb) {
              dadusOrb.attachAudioElement(ttsAudioPlayer);
            }
          } catch (e) {}
        })();

        ttsAudioPlayer.onended = () => {
          if (ttsAudioPlayer._blobUrl) {
            URL.revokeObjectURL(ttsAudioPlayer._blobUrl);
            ttsAudioPlayer._blobUrl = null;
          }
          setSystemState('idle');
          if (interruptBtn) interruptBtn.style.display = 'none';
        };
      } else {
        const timeoutDuration = Math.min(8000, Math.max(3500, (data.text || '').length * 60));
        setTimeout(() => setSystemState('idle'), timeoutDuration);
      }

    } catch (err) {
      console.error('[DADUS] Command execution failed:', err);
      const errMsg = "Boss, I encountered a temporary connection error. Please try again.";
      appendDialogue('assistant', errMsg);
      setSystemState('error', errMsg);
      setTimeout(() => setSystemState('idle'), 4000);
    }
  }

  // Render Disambiguation / Clarification Options Chips
  function renderClarificationOptions(options) {
    if (!optionsContainer) return;
    optionsContainer.innerHTML = '';
    optionsContainer.style.display = 'flex';

    options.forEach(opt => {
      const btn = document.createElement('button');
      btn.className = 'clarification-btn';
      btn.textContent = opt;
      btn.addEventListener('click', () => {
        optionsContainer.style.display = 'none';
        dispatchUserCommand(opt);
      });
      optionsContainer.appendChild(btn);
    });
  }

  // Append Message to Dialogue View
  function appendDialogue(role, text, toolCalled = null, toolResult = null) {
    if (!dialogueStream) return;

    const card = document.createElement('div');
    card.className = `dialogue-card ${role}`;

    let toolMarkup = '';
    if (toolCalled) {
      toolMarkup = `
        <div class="tool-badge-pill">
          <span>⚡ Tool: <strong>${toolCalled}</strong></span>
        </div>
      `;
    }

    card.innerHTML = `
      <div class="card-meta">
        <span class="badge ${role}-badge">${role.toUpperCase()}</span>
        <span class="timestamp">${new Date().toLocaleTimeString()}</span>
      </div>
      <div class="card-content">${text}</div>
      ${toolMarkup}
    `;

    dialogueStream.appendChild(card);
    dialogueStream.scrollTop = dialogueStream.scrollHeight;
  }

  // Command Input Form Submit
  if (commandForm && commandInput) {
    commandForm.addEventListener('submit', (e) => {
      e.preventDefault();
      const val = commandInput.value.trim();
      if (val) {
        commandInput.value = '';
        dispatchUserCommand(val);
      }
    });
  }

  // Suggestion Chips Click (both hero .action-chip and any .chip-item pills)
  document.querySelectorAll('.action-chip, .chip-item').forEach(chip => {
    chip.addEventListener('click', (ev) => {
      ev.preventDefault();
      const cmd = chip.getAttribute('data-command');
      if (cmd) {
        dispatchUserCommand(cmd);
      }
    });
  });

  // Clear Chat View
  if (clearChatBtn && dialogueStream) {
    clearChatBtn.addEventListener('click', () => {
      dialogueStream.innerHTML = `
        <div class="dialogue-card system">
          <div class="card-meta">
            <span class="badge system-badge">SYSTEM</span>
            <span class="timestamp">FEED CLEARED</span>
          </div>
          <div class="card-content">Dialogue feed cleared. Background memory preserved.</div>
        </div>
      `;
    });
  }

  // ==========================================================================
  // 8. Navigation & Panel View Switching
  // ==========================================================================
  const viewTitles = {
    home: { title: 'Core Assistant', sub: 'Autonomous Executive Intelligence' },
    history: { title: 'Dialogue Feed', sub: 'Real-Time Message Trace & Execution History' },
    gmail: { title: 'Recruiter Communications', sub: 'Verified Recruiter Responses & Interview Pipeline' },
    tasks: { title: 'Agenda & Tasks', sub: 'Scheduled Events, Productivity & Reminders' },
    memory: { title: 'Neural Memory Store', sub: 'Stored Facts, Personal Preferences & Knowledge' },
    activity: { title: 'Activity & Audit Logs', sub: 'Cryptographic Operations & Safety Logs' },
    tools: { title: 'MCP Tool Matrix', sub: 'Registered System Tools & External Integrations' },
    devices: { title: 'Device Network & Apps', sub: 'Zero-Friction Companion Ecosystem, ADB Bridges & 450+ Host Apps' },
    settings: { title: 'System Configuration', sub: 'Holographic Parameters & Security Guardrails' }
  };

  function switchPanel(panelId) {
    navItems.forEach(item => {
      item.classList.toggle('active', item.getAttribute('data-panel') === panelId);
    });

    panelViews.forEach(panel => {
      const match = panel.id.toLowerCase() === `panel${panelId.toLowerCase()}`;
      panel.classList.toggle('active', match);
    });

    if (currentViewTitle && currentViewSubtitle && viewTitles[panelId]) {
      currentViewTitle.textContent = viewTitles[panelId].title;
      currentViewSubtitle.textContent = viewTitles[panelId].sub;
    }

    // Lazy load data for selected panel
    if (panelId === 'tasks') loadAgendaData();
    if (panelId === 'gmail') {
      syncGmailOauthStatus();
      loadRecruiterEmails();
    }
    if (panelId === 'memory') loadMemoryData();
    if (panelId === 'activity') loadAuditLogs();
    if (panelId === 'tools') loadToolsMatrix();
    if (panelId === 'devices') loadDevicesData();
    if (panelId === 'settings') {
      loadLlmSettings();
      loadRuntimeDiagnostics();
    }
    if (panelId === 'home' && dadusOrb) {
      setTimeout(() => dadusOrb._handleResize(), 50);
    }
  }

  navItems.forEach(item => {
    item.addEventListener('click', () => {
      const panel = item.getAttribute('data-panel');
      switchPanel(panel);
    });
  });

  if (navHome) {
    navHome.addEventListener('click', () => {
      switchPanel('home');
    });
  }

  // ==========================================================================
  // 9. Agenda, Tasks & Reminders Synchronization
  // ==========================================================================
  async function loadAgendaData() {
    try {
      const [scheduleRes, tasksRes] = await Promise.all([
        apiFetch('/api/schedule'),
        apiFetch('/api/tasks')
      ]);
      if (!scheduleRes.ok || !tasksRes.ok) return;

      const scheduleData = await scheduleRes.json();
      const tasksData = await tasksRes.json();

      // Render Schedule Items
      if (scheduleItemsList) {
        const items = scheduleData.schedule_items || [];
        scheduleItemsList.innerHTML = items.length ? items.map(item => `
          <div class="agenda-item-card">
            <div class="agenda-item-info">
              <span class="agenda-item-title">${item.title}</span>
              <span class="agenda-item-sub">${item.start_time || 'Scheduled Today'}</span>
            </div>
          </div>
        `).join('') : '<div class="empty-state">No scheduled events for today.</div>';
      }

      // Render Reminders
      if (activeRemindersList) {
        const rems = scheduleData.reminders || [];
        activeRemindersList.innerHTML = rems.length ? rems.map(rem => `
          <div class="agenda-item-card">
            <div class="agenda-item-info">
              <span class="agenda-item-title">${rem.title}</span>
              <span class="agenda-item-sub">${rem.target_time}</span>
            </div>
          </div>
        `).join('') : '<div class="empty-state">No active reminders.</div>';
      }

      // Render Pending Tasks
      if (pendingTasksList) {
        const tasks = tasksData.tasks || [];
        pendingTasksList.innerHTML = tasks.length ? tasks.map(task => `
          <div class="agenda-item-card" data-task-id="${task.id}">
            <div class="agenda-item-info">
              <span class="agenda-item-title">${task.title}</span>
              <span class="agenda-item-sub">Priority: ${task.priority || 'Normal'}</span>
            </div>
            <div class="agenda-item-actions">
              <button class="task-complete-btn" title="Mark as Done" onclick="completeTask(${task.id})">✓</button>
              <button class="task-delete-btn" title="Delete Task" onclick="deleteTask(${task.id})">🗑</button>
            </div>
          </div>
        `).join('') : '<div class="empty-state">No pending tasks. You are all caught up, Boss!</div>';
      }

    } catch (e) {
      console.warn('[DADUS] Could not sync agenda:', e);
    }
  }

  // Complete Task Action
  window.completeTask = async function(taskId) {
    try {
      const res = await apiFetch(`/api/tasks/${taskId}/complete`, { method: 'POST' });
      if (res.ok) loadAgendaData();
    } catch (e) {}
  };

  // Delete Task Action
  window.deleteTask = async function(taskId) {
    try {
      const res = await apiFetch(`/api/tasks/${taskId}`, { method: 'DELETE' });
      if (res.ok) loadAgendaData();
    } catch (e) {
      console.error('[DADUS] Failed to delete task:', e);
    }
  };

  // Add Task Form
  if (createTaskForm && newTaskTitle) {
    createTaskForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const title = newTaskTitle.value.trim();
      if (!title) return;

      try {
        const res = await apiFetch('/api/tasks', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title, priority: 'medium' })
        });
        if (res.ok) {
          newTaskTitle.value = '';
          loadAgendaData();
        }
      } catch (e) {}
    });
  }

  if (refreshTasksBtn) refreshTasksBtn.addEventListener('click', loadAgendaData);

  // ==========================================================================
  // 10. Neural Memory Store Synchronization
  // ==========================================================================
  async function loadMemoryData() {
    try {
      const res = await apiFetch('/api/memory');
      if (!res.ok) return;
      const data = await res.json();
      memoryCache = data.memories || [];
      renderMemoryCards(memoryCache);
    } catch (e) {
      console.warn('[DADUS] Could not load memories:', e);
    }
  }

  function renderMemoryCards(memories) {
    if (!memoryCardsList) return;
    if (!memories.length) {
      memoryCardsList.innerHTML = '<div class="empty-state">No stored facts in neural memory yet.</div>';
      return;
    }

    memoryCardsList.innerHTML = memories.map(m => `
      <div class="memory-item-tile">
        <button class="mem-tile-delete" title="Forget Fact" onclick="forgetMemory('${m.key}')">✕</button>
        <span class="mem-tile-cat">${m.category || 'Preference'}</span>
        <span class="mem-tile-key">${m.key}</span>
        <span class="mem-tile-val">${m.value}</span>
      </div>
    `).join('');
  }

  window.forgetMemory = async function(key) {
    try {
      const res = await apiFetch(`/api/memory/${encodeURIComponent(key)}`, { method: 'DELETE' });
      if (res.ok) loadMemoryData();
    } catch (e) {}
  };

  // Add Memory Form
  if (memoryStoreForm && memoryKeyInput && memoryValueInput) {
    memoryStoreForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const key = memoryKeyInput.value.trim();
      const value = memoryValueInput.value.trim();
      const category = memoryCategorySelect ? memoryCategorySelect.value : 'preference';

      if (!key || !value) return;

      try {
        const res = await apiFetch('/api/memory', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key, value, category })
        });
        if (res.ok) {
          memoryKeyInput.value = '';
          memoryValueInput.value = '';
          loadMemoryData();
        }
      } catch (e) {}
    });
  }

  // Search Memory
  if (searchMemoryInput) {
    searchMemoryInput.addEventListener('input', (e) => {
      const query = e.target.value.toLowerCase();
      const filtered = memoryCache.filter(m => 
        (m.key && m.key.toLowerCase().includes(query)) ||
        (m.value && m.value.toLowerCase().includes(query)) ||
        (m.category && m.category.toLowerCase().includes(query))
      );
      renderMemoryCards(filtered);
    });
  }

  if (refreshMemoryBtn) refreshMemoryBtn.addEventListener('click', loadMemoryData);

  // ==========================================================================
  // 11. Activity & Execution Audit Logs
  // ==========================================================================
  async function loadAuditLogs() {
    try {
      const res = await apiFetch('/api/logs?limit=40');
      if (!res.ok) return;
      const data = await res.json();
      const logs = data.logs || [];

      if (auditLogsBody) {
        if (!logs.length) {
          auditLogsBody.innerHTML = '<tr><td colspan="4" class="table-loading">No activity logs recorded yet.</td></tr>';
          return;
        }

        auditLogsBody.innerHTML = logs.map(l => `
          <tr>
            <td>${l.timestamp ? new Date(l.timestamp).toLocaleTimeString() : 'Recent'}</td>
            <td><strong>${l.action || 'Tool Trigger'}</strong></td>
            <td><span class="status-badge-ok">${l.status || 'SUCCESS'}</span></td>
            <td>${l.details ? JSON.stringify(l.details).substring(0, 80) : 'Standard system operation'}</td>
          </tr>
        `).join('');
      }
    } catch (e) {
      console.warn('[DADUS] Could not load logs:', e);
    }
  }

  if (refreshLogsBtn) refreshLogsBtn.addEventListener('click', loadAuditLogs);

  // ==========================================================================
  // 12. MCP Tools Registry Matrix
  // ==========================================================================
  async function loadToolsMatrix() {
    try {
      const res = await apiFetch('/api/mcp/tools');
      if (!res.ok) return;
      const data = await res.json();
      const tools = data.tools || [];

      if (toolStatsBadge) {
        toolStatsBadge.textContent = `${tools.length} Tools Loaded`;
      }

      if (toolsGrid) {
        if (!tools.length) {
          toolsGrid.innerHTML = '<div class="empty-state">No registered MCP tools found.</div>';
          return;
        }

        toolsGrid.innerHTML = tools.map(t => `
          <div class="tool-entry-card">
            <span class="tool-entry-name">${t.name}</span>
            <span class="tool-entry-desc">${t.description || 'Native system tool integration'}</span>
          </div>
        `).join('');
      }
    } catch (e) {
      console.warn('[DADUS] Could not load MCP tools:', e);
    }
  }

  // ==========================================================================
  // 13. Confirmation Modal Dialog
  // ==========================================================================
  function showConfirmationModal(promptText) {
    if (confirmPrompt) confirmPrompt.textContent = promptText;
    if (confirmModal) confirmModal.classList.add('active');
  }

  function hideConfirmationModal() {
    if (confirmModal) confirmModal.classList.remove('active');
    activeConfirmationId = null;
  }

  if (modalApproveBtn) {
    modalApproveBtn.addEventListener('click', async () => {
      if (!activeConfirmationId) return;
      const confId = activeConfirmationId;
      const origLabel = modalApproveBtn.textContent;
      modalApproveBtn.disabled = true;
      modalApproveBtn.textContent = 'Authorizing...';
      try {
        await resolveConfirmation(confId, true);
      } finally {
        modalApproveBtn.disabled = false;
        modalApproveBtn.textContent = origLabel;
        hideConfirmationModal();
      }
    });
  }

  if (modalRejectBtn) {
    modalRejectBtn.addEventListener('click', async () => {
      if (!activeConfirmationId) return;
      const confId = activeConfirmationId;
      await resolveConfirmation(confId, false);
      hideConfirmationModal();
    });
  }

  async function resolveConfirmation(confId, confirmed) {
    try {
      const res = await apiFetch('/api/confirm', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          confirmation_id: confId,
          confirmed: confirmed,
          session_id: sessionId
        })
      });
      const data = await res.json();
      if (!res.ok) {
        appendDialogue('assistant', data.detail || `Confirmation failed (HTTP ${res.status}).`);
        setSystemState('error', data.detail || 'Confirmation failed');
        return;
      }
      appendDialogue('assistant', data.message);
      setSystemState('idle', data.message);
    } catch (e) {
      const msg = (e && e.message) ? `Confirmation request failed: ${e.message}` : 'Confirmation request failed.';
      appendDialogue('assistant', msg);
      setSystemState('error', msg);
    }
  }

  // ==========================================================================
  // 14. Top Header Switches (Hands-Free & Audio Speech)
  // ==========================================================================
  if (handsFreeBtn && handsFreeLabel) {
    handsFreeBtn.addEventListener('click', () => {
      handsFreeEnabled = !handsFreeEnabled;
      handsFreeBtn.classList.toggle('active', handsFreeEnabled);
      handsFreeLabel.innerHTML = handsFreeEnabled ? 'Hey Dadus: <strong>ON</strong>' : 'Hey Dadus: <strong>OFF</strong>';
      setSystemState('idle');

      if (handsFreeEnabled && recognition && !isRecognitionRunning) {
        try { recognition.start(); } catch (e) {}
      } else if (!handsFreeEnabled && recognition && isRecognitionRunning) {
        try { recognition.stop(); } catch (e) {}
      }
    });
  }

  if (ttsToggleBtn && ttsToggleLabel) {
    ttsToggleBtn.addEventListener('click', () => {
      audioEnabled = !audioEnabled;
      ttsToggleBtn.classList.toggle('active', audioEnabled);
      ttsToggleLabel.textContent = audioEnabled ? 'Audio' : 'Muted';
      if (ttsIcon) ttsIcon.textContent = audioEnabled ? '🔊' : '🔇';
    });
  }

  // ==========================================================================
  // 15. Intelligent Gmail, OAuth 2.0 & Recruiter Insights Controller
  // ==========================================================================
  const recruiterEmailsList = document.getElementById('recruiterEmailsList');
  const refreshGmailBtn = document.getElementById('refreshGmailBtn');
  const openWebGmailBtn = document.getElementById('openWebGmailBtn');
  const gmailOauthBadge = document.getElementById('gmailOauthBadge');
  const gmailOauthMeta = document.getElementById('gmailOauthMeta');
  const gmailOauthStatusMsg = document.getElementById('gmailOauthStatusMsg');
  const gmailOauthSetupBox = document.getElementById('gmailOauthSetupBox');
  const toggleGmailSetupBtn = document.getElementById('toggleGmailSetupBtn');
  const connectGmailBtn = document.getElementById('connectGmailBtn');
  const disconnectGmailBtn = document.getElementById('disconnectGmailBtn');
  const saveGmailClientCfgBtn = document.getElementById('saveGmailClientCfgBtn');
  const gmailClientIdInput = document.getElementById('gmailClientIdInput');
  const gmailClientSecretInput = document.getElementById('gmailClientSecretInput');
  const gmailRawJsonInput = document.getElementById('gmailRawJsonInput');
  const gmailRedirectHint = document.getElementById('gmailRedirectHint');
  let currentGmailFilter = 'all';

  if (gmailRedirectHint) {
    gmailRedirectHint.textContent = `${window.location.origin}/api/gmail/oauth/callback`;
  }

  function showGmailStatusMsg(text, isError = false) {
    if (!gmailOauthStatusMsg) return;
    if (!text) {
      gmailOauthStatusMsg.style.display = 'none';
      gmailOauthStatusMsg.textContent = '';
      return;
    }
    gmailOauthStatusMsg.style.display = 'block';
    gmailOauthStatusMsg.style.color = isError ? '#fca5a5' : '#86efac';
    gmailOauthStatusMsg.textContent = text;
  }

  async function syncGmailOauthStatus() {
    if (!gmailOauthBadge || !gmailOauthMeta) return;
    try {
      const res = await apiFetch('/api/gmail/oauth/status');
      if (!res.ok) {
        gmailOauthBadge.textContent = 'AUTH NEEDED';
        gmailOauthMeta.textContent = 'Authenticate as Owner to manage Gmail OAuth.';
        return;
      }
      const data = await res.json();
      if (data.connected) {
        gmailOauthBadge.textContent = 'CONNECTED';
        gmailOauthBadge.style.background = 'rgba(16, 185, 129, 0.2)';
        gmailOauthBadge.style.color = '#34d399';
        const acct = data.account_email ? `Signed in as ${data.account_email}. ` : 'OAuth token active. ';
        gmailOauthMeta.textContent = `${acct}Scopes: ${(data.scopes || []).length || 3} granted (read, compose, send gated by approval).`;
        if (connectGmailBtn) connectGmailBtn.textContent = 'Reconnect Gmail';
        if (disconnectGmailBtn) disconnectGmailBtn.style.display = 'inline-flex';
      } else if (data.client_configured) {
        gmailOauthBadge.textContent = 'READY TO SIGN IN';
        gmailOauthBadge.style.background = 'rgba(56, 189, 248, 0.18)';
        gmailOauthBadge.style.color = '#38bdf8';
        gmailOauthMeta.textContent = 'Google OAuth client configured. Click Connect Gmail to sign in with Google.';
        if (connectGmailBtn) connectGmailBtn.textContent = 'Connect Gmail';
        if (disconnectGmailBtn) disconnectGmailBtn.style.display = 'none';
      } else {
        gmailOauthBadge.textContent = 'SETUP NEEDED';
        gmailOauthBadge.style.background = 'rgba(245, 158, 11, 0.18)';
        gmailOauthBadge.style.color = '#fbbf24';
        gmailOauthMeta.textContent = 'Add your Google Cloud OAuth Client ID & Secret once, then sign in with Google.';
        if (connectGmailBtn) connectGmailBtn.textContent = 'Connect Gmail';
        if (disconnectGmailBtn) disconnectGmailBtn.style.display = 'none';
      }
    } catch (e) {
      gmailOauthBadge.textContent = 'UNAVAILABLE';
      gmailOauthMeta.textContent = 'Could not check Gmail OAuth status.';
    }
  }

  async function beginGmailOauthFlow() {
    showGmailStatusMsg('Preparing Google OAuth consent screen...');
    try {
      const res = await apiFetch('/api/gmail/oauth/start', { method: 'POST' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (data.error === 'GMAIL_CLIENT_CONFIG_MISSING') {
          if (gmailOauthSetupBox) gmailOauthSetupBox.style.display = 'block';
          showGmailStatusMsg(data.detail || 'Please add your Google OAuth Client ID & Secret below first.', true);
          return;
        }
        showGmailStatusMsg(data.detail || `Failed to start Gmail OAuth (HTTP ${res.status}).`, true);
        return;
      }
      if (data.auth_url) {
        const popup = window.open(data.auth_url, 'dadus_gmail_oauth', 'width=540,height=680');
        if (!popup) {
          showGmailStatusMsg('Pop-up blocked. Allow pop-ups for DADUS or retry Connect Gmail.', true);
        } else {
          showGmailStatusMsg('Complete Google sign-in in the opened window to finish connecting Gmail.');
        }
      }
    } catch (e) {
      showGmailStatusMsg('Network error starting Gmail OAuth.', true);
    }
  }

  if (toggleGmailSetupBtn && gmailOauthSetupBox) {
    toggleGmailSetupBtn.addEventListener('click', () => {
      const isHidden = gmailOauthSetupBox.style.display === 'none' || !gmailOauthSetupBox.style.display;
      gmailOauthSetupBox.style.display = isHidden ? 'block' : 'none';
    });
  }

  if (connectGmailBtn) {
    connectGmailBtn.addEventListener('click', beginGmailOauthFlow);
  }

  if (disconnectGmailBtn) {
    disconnectGmailBtn.addEventListener('click', async () => {
      try {
        const res = await apiFetch('/api/gmail/oauth/disconnect', { method: 'POST' });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.success) {
          showGmailStatusMsg('Gmail OAuth token removed from this host.');
          await syncGmailOauthStatus();
        } else {
          showGmailStatusMsg(data.detail || 'Could not disconnect Gmail.', true);
        }
      } catch (e) {
        showGmailStatusMsg('Error disconnecting Gmail.', true);
      }
    });
  }

  if (saveGmailClientCfgBtn) {
    saveGmailClientCfgBtn.addEventListener('click', async () => {
      const rawJson = gmailRawJsonInput ? gmailRawJsonInput.value.trim() : '';
      const clientId = gmailClientIdInput ? gmailClientIdInput.value.trim() : '';
      const clientSecret = gmailClientSecretInput ? gmailClientSecretInput.value.trim() : '';
      if (!rawJson && (!clientId || !clientSecret)) {
        showGmailStatusMsg('Enter Client ID + Client Secret OR paste credentials.json.', true);
        return;
      }
      try {
        const res = await apiFetch('/api/gmail/oauth/client-config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(rawJson ? { raw_json: rawJson } : { client_id: clientId, client_secret: clientSecret })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showGmailStatusMsg(data.detail || 'Failed to save Google OAuth credentials.', true);
          return;
        }
        if (gmailClientSecretInput) gmailClientSecretInput.value = '';
        if (gmailRawJsonInput) gmailRawJsonInput.value = '';
        if (gmailOauthSetupBox) gmailOauthSetupBox.style.display = 'none';
        showGmailStatusMsg('OAuth client saved locally. Opening Google sign-in...');
        await syncGmailOauthStatus();
        await beginGmailOauthFlow();
      } catch (e) {
        showGmailStatusMsg('Error saving Google OAuth credentials.', true);
      }
    });
  }

  window.addEventListener('message', async (event) => {
    if (event.origin !== window.location.origin) return;
    const msg = event.data;
    if (msg && msg.type === 'dadus-gmail-oauth') {
      showGmailStatusMsg(msg.message || (msg.success ? 'Gmail connected.' : 'Gmail authorization failed.'), !msg.success);
      await syncGmailOauthStatus();
      if (msg.success) {
        await loadRecruiterEmails(currentGmailFilter);
      }
    }
  });

  async function loadRecruiterEmails(categoryFilter = null) {
    if (!recruiterEmailsList) return;
    recruiterEmailsList.innerHTML = '<div class="empty-state">Scanning recruiter communications & threads...</div>';
    try {
      const url = categoryFilter && categoryFilter !== 'all' ? `/api/gmail/insights?category=${encodeURIComponent(categoryFilter)}` : '/api/gmail/insights';
      const res = await apiFetch(url);
      if (!res.ok) return;
      const data = await res.json();
      const results = (data.data && data.data.results) ? data.data.results : [];

      if (!results.length) {
        const emptyEl = document.createElement('div');
        emptyEl.className = 'empty-state';
        emptyEl.textContent = (!data.success && data.message) ? data.message : 'No matching recruiter responses found.';
        recruiterEmailsList.innerHTML = '';
        recruiterEmailsList.appendChild(emptyEl);
        return;
      }

      recruiterEmailsList.innerHTML = '';
      results.forEach(item => {
        const card = document.createElement('div');
        card.className = 'email-card';

        let pillClass = 'status-other';
        if (item.status.includes('Interview')) pillClass = 'status-interview';
        else if (item.status.includes('replied') || item.status.includes('contacted')) pillClass = 'status-reply';
        else if (item.status.includes('Shortlisted')) pillClass = 'status-shortlist';

        card.innerHTML = `
          <div class="email-card-header">
            <div>
              <div class="email-company">${item.company_name || 'Organization'}</div>
              <div class="email-recruiter">${item.recruiter_name} • ${item.date}</div>
            </div>
            <span class="email-status-pill ${pillClass}">${item.status}</span>
          </div>
          <div class="email-subject">${item.subject}</div>
          <div class="email-snippet">"${item.relevant_recruiter_response || item.latest_message_summary}"</div>
          <div class="email-action-box">
            <span class="email-next-action">Next Action: ${item.suggested_next_action}</span>
            <a href="${item.gmail_link}" target="_blank" class="email-open-btn">Open Thread ↗</a>
          </div>
        `;
        recruiterEmailsList.appendChild(card);
      });
    } catch (e) {
      recruiterEmailsList.innerHTML = '<div class="empty-state">Unable to load recruiter emails.</div>';
    }
  }

  if (refreshGmailBtn) {
    refreshGmailBtn.addEventListener('click', () => loadRecruiterEmails(currentGmailFilter));
  }

  if (openWebGmailBtn) {
    openWebGmailBtn.addEventListener('click', () => window.open('https://mail.google.com', '_blank'));
  }

  document.querySelectorAll('.filter-btn').forEach(btn => {
    btn.addEventListener('click', (e) => {
      document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      currentGmailFilter = btn.dataset.filter;
      loadRecruiterEmails(currentGmailFilter);
    });
  });

  // Windows Autostart Toggle Controller
  const autostartToggle = document.getElementById('autostartToggle');
  async function syncAutostart() {
    if (!autostartToggle) return;
    try {
      const res = await apiFetch('/api/system/autostart');
      if (!res.ok) return;
      const data = await res.json();
      autostartToggle.checked = !!data.enabled;
    } catch (e) {}
  }

  if (autostartToggle) {
    autostartToggle.addEventListener('change', async () => {
      try {
        const res = await apiFetch('/api/system/autostart', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled: autostartToggle.checked })
        });
        if (!res.ok) {
          autostartToggle.checked = !autostartToggle.checked;
          return;
        }
        const startupBootToggle = document.getElementById('perm_startup_boot');
        if (startupBootToggle) startupBootToggle.checked = autostartToggle.checked;
      } catch (e) {}
    });
  }

  // System Capability Permissions Controller
  async function syncPermissions() {
    try {
      const res = await apiFetch('/api/system/permissions');
      if (!res.ok) return;
      const data = await res.json();
      document.querySelectorAll('.perm-toggle').forEach(input => {
        const permKey = input.dataset.perm;
        if (data[permKey] && typeof data[permKey].enabled === 'boolean') {
          input.checked = data[permKey].enabled;
        }
      });
      if (autostartToggle && data['startup_boot']) {
        autostartToggle.checked = !!data['startup_boot'].enabled;
      }
    } catch (e) {
      console.error('Failed to sync permissions:', e);
    }
  }

  document.querySelectorAll('.perm-toggle').forEach(input => {
    input.addEventListener('change', async () => {
      const permKey = input.dataset.perm;
      const isEnabled = input.checked;
      const statusEl = document.getElementById('permSaveStatus');
      try {
        if (statusEl) statusEl.textContent = 'Saving...';
        const res = await apiFetch('/api/system/permissions', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ permission: permKey, enabled: isEnabled })
        });
        if (!res.ok) {
          input.checked = !isEnabled;
          if (statusEl) statusEl.textContent = `Denied (HTTP ${res.status})`;
          return;
        }
        if (statusEl) {
          statusEl.textContent = 'Saved';
          setTimeout(() => { if (statusEl.textContent === 'Saved') statusEl.textContent = ''; }, 2000);
        }
        if (permKey === 'startup_boot' && autostartToggle) {
          autostartToggle.checked = isEnabled;
        }
      } catch (err) {
        input.checked = !isEnabled;
        if (statusEl) statusEl.textContent = 'Error saving';
        console.error('Failed to update permission:', err);
      }
    });
  });

  syncPermissions();

  // ==========================================================================
  // 14. Device Network & Application Matrix
  // ==========================================================================
  let cachedAppsList = [];

  async function loadDevicesData() {
    // 1. Current Device Identity Banner
    const isMobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
    const isAndroid = /Android/i.test(navigator.userAgent);
    const platformName = isAndroid ? "Android Companion" : (isMobile ? "Mobile Companion" : "Web Workstation");
    const currentTitle = document.getElementById('currentDeviceTitle');
    if (currentTitle) {
      currentTitle.textContent = `${platformName} (${navigator.platform || 'Client'})`;
    }
    updateAuthBadgeUI();

    if (!dadusDeviceToken) {
      const container = document.getElementById('devicesListContainer');
      const badge = document.getElementById('deviceCountBadge');
      if (badge) badge.textContent = 'Locked';
      if (container) {
        container.innerHTML = '<div class="empty-state">Authenticate above with a Pairing Code or Owner Hub Secret to manage connected devices.</div>';
      }
      return;
    }

    // 2. Fetch Enrolled Devices from Server
    try {
      const devRes = await apiFetch('/api/devices');
      if (devRes.ok) {
        const dData = await devRes.json();
        const container = document.getElementById('devicesListContainer');
        const badge = document.getElementById('deviceCountBadge');
        if (badge) badge.textContent = `${dData.count || 0} Connected`;

        if (container) {
          if (!dData.devices || dData.devices.length === 0) {
            container.innerHTML = '<div class="empty-state">No external devices paired yet. Generate a Pairing Code or attach USB/ADB phones.</div>';
          } else {
            container.innerHTML = dData.devices.map(d => {
              const icon = d.device_type === 'android_mobile' ? '📱' : (d.device_type === 'desktop' || d.device_type === 'windows_desktop' ? '🖥️' : '💻');
              const caps = (d.capabilities || []).map(c => `<span style="font-size: 0.68rem; background: rgba(255,255,255,0.06); padding: 1px 6px; border-radius: 4px; color: #94a3b8;">${c.replace(/_/g, ' ')}</span>`).join(' ');
              const canRevoke = (dadusDeviceRole === 'owner' || d.device_id === dadusDeviceId);
              return `
                <div class="device-item-card">
                  <div class="device-card-left">
                    <div class="device-icon-box">${icon}</div>
                    <div>
                      <div style="font-size: 0.88rem; font-weight: 600; color: #f1f5f9;">${d.name || d.device_name || 'Companion Device'} <span style="font-size: 0.68rem; color: #38bdf8; text-transform: uppercase;">[${d.role || 'companion'}]</span></div>
                      <div style="font-size: 0.75rem; color: #64748b; margin-top: 1px;">Type: ${d.device_type} • ID: ${d.device_id.substring(0, 16)}...</div>
                      <div style="margin-top: 4px; display: flex; gap: 4px; flex-wrap: wrap;">${caps}</div>
                    </div>
                  </div>
                  <div style="display: flex; align-items: center; gap: 6px;">
                    <div class="badge" style="background: rgba(16, 185, 129, 0.15); color: #10b981; font-size: 0.72rem; padding: 2px 8px; border-radius: 6px;">
                      ACTIVE
                    </div>
                    ${canRevoke ? `<button class="btn-revoke-device" data-revoke-id="${d.device_id}" style="padding: 3px 8px; background: rgba(239, 68, 68, 0.15); border: 1px solid rgba(239, 68, 68, 0.4); border-radius: 6px; color: #f87171; font-size: 0.72rem; cursor: pointer;">Revoke</button>` : ''}
                  </div>
                </div>
              `;
            }).join('');

            container.querySelectorAll('.btn-revoke-device').forEach(btn => {
              btn.addEventListener('click', async () => {
                const targetId = btn.getAttribute('data-revoke-id');
                btn.textContent = 'Revoking...';
                const rRes = await apiFetch(`/api/devices/${encodeURIComponent(targetId)}/revoke`, { method: 'POST' });
                if (rRes.ok) {
                  if (targetId === dadusDeviceId) clearAuthCredentials();
                  loadDevicesData();
                } else {
                  btn.textContent = 'Denied';
                }
              });
            });
          }
        }
      }
    } catch (e) {
      console.warn('Could not load devices:', e);
    }

    // 3. Load Indexed Applications
    loadIndexedApps();
  }

  // Pairing & Owner Auth UI Controls
  const btnSubmitPairingSecret = document.getElementById('btnSubmitPairingSecret');
  const pairingSecretInput = document.getElementById('pairingSecretInput');
  const pairingCodeResult = document.getElementById('pairingCodeResult');
  if (btnSubmitPairingSecret && pairingSecretInput) {
    btnSubmitPairingSecret.addEventListener('click', async () => {
      try {
        btnSubmitPairingSecret.textContent = 'Connecting...';
        const data = await submitPairingSecret(pairingSecretInput.value);
        pairingSecretInput.value = '';
        if (pairingCodeResult) {
          pairingCodeResult.style.display = 'block';
          pairingCodeResult.textContent = `Connected as ${data.role || 'companion'} (${data.device_id || 'host_owner'}).`;
        }
        loadDevicesData();
      } catch (err) {
        if (pairingCodeResult) {
          pairingCodeResult.style.display = 'block';
          pairingCodeResult.textContent = `Authentication failed: ${err.message}`;
        }
      } finally {
        btnSubmitPairingSecret.textContent = 'Pair / Connect';
      }
    });
  }

  const btnSignOutDevice = document.getElementById('btnSignOutDevice');
  if (btnSignOutDevice) {
    btnSignOutDevice.addEventListener('click', () => {
      clearAuthCredentials();
      loadDevicesData();
    });
  }

  const btnGeneratePairingCode = document.getElementById('btnGeneratePairingCode');
  if (btnGeneratePairingCode) {
    btnGeneratePairingCode.addEventListener('click', async () => {
      try {
        const res = await apiFetch('/api/devices/pairing-code', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ttl_seconds: 300, role: 'companion' })
        });
        const data = await res.json();
        if (pairingCodeResult) {
          pairingCodeResult.style.display = 'block';
          pairingCodeResult.textContent = res.ok
            ? `Single-use Pairing Code: ${data.pairing_code} (expires in ${data.expires_in_seconds}s)`
            : (data.detail || 'Owner role required to generate pairing codes.');
        }
      } catch (e) {}
    });
  }

  const authModalSubmitBtn = document.getElementById('authModalSubmitBtn');
  const authModalCancelBtn = document.getElementById('authModalCancelBtn');
  const authModalInput = document.getElementById('authModalInput');
  if (authModalCancelBtn) {
    authModalCancelBtn.addEventListener('click', hideAuthModal);
  }
  if (authModalSubmitBtn && authModalInput) {
    authModalSubmitBtn.addEventListener('click', async () => {
      const errEl = document.getElementById('authModalError');
      try {
        await submitPairingSecret(authModalInput.value);
        authModalInput.value = '';
        if (errEl) errEl.style.display = 'none';
      } catch (err) {
        if (errEl) {
          errEl.textContent = err.message;
          errEl.style.display = 'block';
        }
      }
    });
  }

  async function loadIndexedApps(query = '') {
    const grid = document.getElementById('appsGridContainer');
    const subheading = document.getElementById('appsSubheading');
    if (!grid) return;

    try {
      const url = query ? `/api/apps?q=${encodeURIComponent(query)}` : '/api/apps';
      const res = await apiFetch(url);
      if (res.ok) {
        const data = await res.json();
        cachedAppsList = data.apps || [];
        if (subheading && data.total_indexed) {
          subheading.textContent = `${data.total_indexed} Win32, App Paths, UWP Store apps, and URI protocols executable directly by voice or click.`;
        }

        if (cachedAppsList.length === 0) {
          grid.innerHTML = '<div class="empty-state" style="grid-column: 1 / -1;">No matching applications found.</div>';
          return;
        }

        grid.innerHTML = cachedAppsList.map(app => {
          const srcClass = `source-${app.source || 'special'}`;
          return `
            <div class="app-card">
              <div style="min-width: 0; flex: 1; margin-right: 10px;">
                <div style="display: flex; align-items: center; gap: 6px; margin-bottom: 2px;">
                  <span style="font-size: 0.88rem; font-weight: 600; color: #f8fafc; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">${app.name}</span>
                  <span class="app-source-pill ${srcClass}">${app.source}</span>
                </div>
                <div style="font-size: 0.72rem; color: #64748b; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;" title="${app.executable_or_path || ''}">
                  ${app.app_id || app.protocol_uri || app.package_name || app.executable_or_path || ''}
                </div>
              </div>
              <button class="app-launch-btn" data-app="${app.key || app.name}" style="padding: 4px 10px; background: rgba(99, 102, 241, 0.2); border: 1px solid rgba(99, 102, 241, 0.35); border-radius: 6px; color: #a5b4fc; font-size: 0.75rem; font-weight: 500; cursor: pointer; white-space: nowrap;">
                Launch
              </button>
            </div>
          `;
        }).join('');

        // Attach launch handlers
        grid.querySelectorAll('.app-launch-btn').forEach(btn => {
          btn.addEventListener('click', async (e) => {
            const appName = btn.getAttribute('data-app');
            btn.textContent = 'Opening...';
            btn.style.opacity = '0.6';
            try {
              const openRes = await apiFetch('/api/apps/open', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ app_name: appName })
              });
              const oData = await openRes.json();
              btn.textContent = (openRes.ok && oData.success) ? 'Launched ✓' : 'Failed ✕';
              setTimeout(() => {
                btn.textContent = 'Launch';
                btn.style.opacity = '1';
              }, 2000);
            } catch (err) {
              btn.textContent = 'Error';
              setTimeout(() => { btn.textContent = 'Launch'; btn.style.opacity = '1'; }, 2000);
            }
          });
        });
      }
    } catch (e) {
      grid.innerHTML = '<div class="empty-state" style="grid-column: 1 / -1;">Failed to inspect applications.</div>';
    }
  }

  // Filter input debouncing
  const appFilterInput = document.getElementById('appFilterInput');
  if (appFilterInput) {
    let debounceTimer = null;
    appFilterInput.addEventListener('input', (e) => {
      clearTimeout(debounceTimer);
      debounceTimer = setTimeout(() => {
        loadIndexedApps(e.target.value);
      }, 250);
    });
  }

  // Mobile ADB Hardware scan button
  const btnSyncHardware = document.getElementById('btnSyncHardware');
  if (btnSyncHardware) {
    btnSyncHardware.addEventListener('click', async () => {
      btnSyncHardware.textContent = 'Scanning ADB...';
      try {
        const res = await apiFetch('/api/devices/sync-attached', { method: 'POST' });
        const data = await res.json();
        btnSyncHardware.textContent = res.ok ? `Synced (${data.synced_count || 0}) ✓` : 'Denied ✕';
        setTimeout(() => { btnSyncHardware.textContent = '🔄 Scan Mobile Devices'; }, 2000);
        if (res.ok) loadDevicesData();
      } catch (e) {
        btnSyncHardware.textContent = 'Scan Failed ✕';
        setTimeout(() => { btnSyncHardware.textContent = '🔄 Scan Mobile Devices'; }, 2000);
      }
    });
  }

  // Workstation state capture and restore
  const btnSaveSnapshot = document.getElementById('btnSaveSnapshot');
  if (btnSaveSnapshot) {
    btnSaveSnapshot.addEventListener('click', async () => {
      btnSaveSnapshot.textContent = 'Capturing...';
      try {
        const res = await apiFetch('/api/workstation/save', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: 'manual_ui_snapshot' })
        });
        const data = await res.json();
        btnSaveSnapshot.textContent = (res.ok && data.success) ? 'Saved ✓' : 'Failed ✕';
        setTimeout(() => { btnSaveSnapshot.textContent = '💾 Capture Snapshot'; }, 2000);
      } catch (e) {
        btnSaveSnapshot.textContent = 'Error ✕';
        setTimeout(() => { btnSaveSnapshot.textContent = '💾 Capture Snapshot'; }, 2000);
      }
    });
  }

  const btnRestoreSnapshot = document.getElementById('btnRestoreSnapshot');
  if (btnRestoreSnapshot) {
    btnRestoreSnapshot.addEventListener('click', async () => {
      btnRestoreSnapshot.textContent = 'Restoring...';
      try {
        const res = await apiFetch('/api/workstation/restore', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: 'manual_ui_snapshot' })
        });
        const data = await res.json();
        btnRestoreSnapshot.textContent = (res.ok && data.success) ? 'Restored ✓' : 'Failed ✕';
        setTimeout(() => { btnRestoreSnapshot.textContent = '⚡ Restore Snapshot'; }, 2000);
      } catch (e) {
        btnRestoreSnapshot.textContent = 'Error ✕';
        setTimeout(() => { btnRestoreSnapshot.textContent = '⚡ Restore Snapshot'; }, 2000);
      }
    });
  }

  // ==========================================================================
  // 15. AI Brain & Multi-Provider LLM Configuration
  // ==========================================================================
  let llmPresets = {};

  function updateLlmFormVisibility(provider) {
    const preset = llmPresets[provider] || {};
    const apiKeyGroup = document.getElementById('llmApiKeyGroup');
    const baseUrlGroup = document.getElementById('llmBaseUrlGroup');
    const getKeyLink = document.getElementById('llmGetKeyLink');
    const hintEl = document.getElementById('llmProviderHint');

    if (apiKeyGroup) {
      apiKeyGroup.style.display = (provider === 'auto' || provider === 'ollama') ? 'none' : 'block';
    }
    if (baseUrlGroup) {
      baseUrlGroup.style.display = (provider === 'custom') ? 'block' : 'none';
    }
    if (getKeyLink) {
      if (preset.signup_url && preset.requires_key) {
        getKeyLink.href = preset.signup_url;
        getKeyLink.style.display = 'inline';
      } else {
        getKeyLink.style.display = 'none';
      }
    }
    if (hintEl && preset.description) {
      hintEl.textContent = preset.description;
    }
  }

  async function loadLlmSettings() {
    try {
      const res = await apiFetch('/api/settings/llm');
      if (!res.ok) return;
      const data = await res.json();
      llmPresets = data.presets || {};

      const providerSel = document.getElementById('llmProviderSelect');
      const modelInput = document.getElementById('llmModelInput');
      const keyInput = document.getElementById('llmApiKeyInput');
      const urlInput = document.getElementById('llmBaseUrlInput');
      const statusPill = document.getElementById('llmStatusPill');

      if (providerSel) providerSel.value = data.provider || 'auto';
      if (modelInput) modelInput.value = data.model || '';
      if (keyInput) keyInput.value = data.api_key || '';
      if (urlInput) urlInput.value = data.base_url || '';

      updateLlmFormVisibility(data.provider || 'auto');

      if (statusPill) {
        if (data.has_api_key) {
          statusPill.textContent = `CLOUD AI ACTIVE (${data.provider.toUpperCase()})`;
          statusPill.style.color = '#10b981';
        } else if (data.ollama_detected) {
          statusPill.textContent = `LOCAL OLLAMA (${data.ollama_models?.[0] || 'Ready'})`;
          statusPill.style.color = '#38bdf8';
        } else {
          statusPill.textContent = 'BUILT-IN ENGINE (OFFLINE)';
          statusPill.style.color = '#a5b4fc';
        }
      }
    } catch (e) {
      console.warn('Could not load LLM settings:', e);
    }
  }

  const llmProviderSelect = document.getElementById('llmProviderSelect');
  if (llmProviderSelect) {
    llmProviderSelect.addEventListener('change', (e) => {
      const prov = e.target.value;
      const preset = llmPresets[prov] || {};
      const modelInput = document.getElementById('llmModelInput');
      const urlInput = document.getElementById('llmBaseUrlInput');
      if (modelInput && preset.default_model) modelInput.value = preset.default_model;
      if (urlInput && preset.base_url) urlInput.value = preset.base_url;
      updateLlmFormVisibility(prov);
    });
  }

  const btnTestLlm = document.getElementById('btnTestLlm');
  if (btnTestLlm) {
    btnTestLlm.addEventListener('click', async () => {
      const statusEl = document.getElementById('llmActionStatus');
      if (statusEl) { statusEl.textContent = 'Testing connection...'; statusEl.style.color = '#94a3b8'; }
      try {
        const res = await apiFetch('/api/settings/llm/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            provider: document.getElementById('llmProviderSelect')?.value || 'auto',
            api_key: document.getElementById('llmApiKeyInput')?.value || null,
            base_url: document.getElementById('llmBaseUrlInput')?.value || null,
            model: document.getElementById('llmModelInput')?.value || null
          })
        });
        const data = await res.json();
        if (statusEl) {
          statusEl.textContent = res.ok ? (data.message || (data.success ? 'Connected!' : 'Failed.')) : (data.detail || 'Unauthorized');
          statusEl.style.color = (res.ok && data.success) ? '#10b981' : '#f87171';
        }
      } catch (err) {
        if (statusEl) { statusEl.textContent = 'Test request failed.'; statusEl.style.color = '#f87171'; }
      }
    });
  }

  const btnSaveLlm = document.getElementById('btnSaveLlm');
  if (btnSaveLlm) {
    btnSaveLlm.addEventListener('click', async () => {
      const statusEl = document.getElementById('llmActionStatus');
      if (statusEl) { statusEl.textContent = 'Saving configuration...'; statusEl.style.color = '#94a3b8'; }
      try {
        const res = await apiFetch('/api/settings/llm', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            provider: document.getElementById('llmProviderSelect')?.value || 'auto',
            api_key: document.getElementById('llmApiKeyInput')?.value || null,
            base_url: document.getElementById('llmBaseUrlInput')?.value || null,
            model: document.getElementById('llmModelInput')?.value || null
          })
        });
        if (res.ok) {
          if (statusEl) { statusEl.textContent = 'Saved and activated!'; statusEl.style.color = '#10b981'; }
          loadLlmSettings();
        } else {
          if (statusEl) { statusEl.textContent = 'Could not save settings.'; statusEl.style.color = '#f87171'; }
        }
      } catch (err) {
        if (statusEl) { statusEl.textContent = 'Save request failed.'; statusEl.style.color = '#f87171'; }
      }
    });
  }

  // Device Hardware and Profile Inspector
  async function loadDeviceInfo() {
    try {
      const res = await apiFetch('/api/device/info');
      if (!res.ok) return;
      const data = await res.json();
      if (!data.success || !data.device) return;
      const dev = data.device;

      // Update header device status text
      const statusText = document.getElementById('deviceStatusText');
      if (statusText) {
        statusText.textContent = `${dev.os_name} ${dev.platform_release} (${dev.architecture}) // ${dev.hostname}`;
      }

      // Update Settings Profile Card
      const osEl = document.getElementById('deviceInfoOs');
      if (osEl) osEl.textContent = `${dev.os_name} ${dev.platform_release} (Build ${dev.os_version})`;

      const cpuEl = document.getElementById('deviceInfoCpu');
      if (cpuEl) cpuEl.textContent = `${dev.cpu_count} Logical Cores (${dev.architecture})`;

      const memEl = document.getElementById('deviceInfoMemory');
      if (memEl) memEl.textContent = `${dev.memory_total_gb} GB Physical RAM`;

      const camEl = document.getElementById('deviceInfoCamera');
      if (camEl) camEl.textContent = dev.has_camera ? (dev.camera_name || 'Active Camera') : 'None Detected';

      const btEl = document.getElementById('deviceInfoBluetooth');
      if (btEl) btEl.textContent = dev.has_bluetooth ? (dev.bluetooth_device_name || 'Active Controller') : 'None Detected';

      const batEl = document.getElementById('deviceInfoBattery');
      if (batEl) {
        if (dev.has_battery) {
          const chargingStr = dev.is_charging ? ' (Plugged In / Charging)' : ' (On Battery)';
          batEl.textContent = `${dev.battery_percent}%${chargingStr}`;
        } else {
          batEl.textContent = 'AC Power (Desktop / No Battery)';
        }
      }
    } catch (e) {
      console.warn('Could not load device info:', e);
    }
  }

  async function loadRuntimeDiagnostics() {
    const routingEl = document.getElementById('diagRoutingVal');
    const latencyEl = document.getElementById('diagLatencyVal');
    const voiceEl = document.getElementById('diagVoiceVal');
    const mcpEl = document.getElementById('diagMcpVal');
    if (!routingEl) return;
    try {
      const [mRes, vRes, mcpRes] = await Promise.all([
        apiFetch('/api/metrics/routing').catch(() => null),
        apiFetch('/api/voice/health').catch(() => null),
        apiFetch('/api/mcp/info').catch(() => null),
      ]);
      if (mRes && mRes.ok) {
        const mData = await mRes.json();
        const m = mData.metrics || {};
        routingEl.textContent = `Total: ${m.total_requests || 0} | Deterministic: ${m.deterministic_count || 0} | LLM: ${m.llm_count || 0} | Blocked: ${m.blocked_count || 0}`;
        if (latencyEl) {
          latencyEl.textContent = `Path A Avg: ${Math.round(m.avg_deterministic_ms || 0)} ms | LLM Avg: ${Math.round(m.avg_llm_ms || 0)} ms`;
        }
      }
      if (vRes && vRes.ok && voiceEl) {
        const v = await vRes.json();
        const activeStr = v.running || v.is_running || v.wake_listening ? 'Running' : 'Idle';
        voiceEl.textContent = `${activeStr} (${v.state || v.stt_provider || 'ready'})`;
      }
      if (mcpRes && mcpRes.ok && mcpEl) {
        const mcp = await mcpRes.json();
        const info = mcp.serverInfo || {};
        mcpEl.textContent = `${info.name || 'DADUS MCP'} v${info.version || '1.0'} (Protocol ${mcp.protocolVersion || '2024-11-05'})`;
      }
    } catch (e) {
      routingEl.textContent = 'Unavailable';
    }
  }

  const btnRefreshDiagnostics = document.getElementById('btnRefreshDiagnostics');
  if (btnRefreshDiagnostics) {
    btnRefreshDiagnostics.addEventListener('click', loadRuntimeDiagnostics);
  }

  function initializeAuthenticatedViews() {
    if (!dadusDeviceToken) return;
    if (dadusDeviceRole === 'owner') {
      syncAutostart();
      loadToolsMatrix();
    }
    loadDeviceInfo();
  }

  verifyOrReconnectStoredDevice().then((verified) => {
    if (verified) {
      initWebSocket();
      initializeAuthenticatedViews();
    }
  });

});
